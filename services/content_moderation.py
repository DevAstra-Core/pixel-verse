# services/content_moderation.py
import json
import re
import time
from services.groq_client import client
from services.supabase_client import supabase
import threading

_groq_semaphore = threading.Semaphore(2)

MODERATION_CACHE_TTL = 30 * 24 * 60 * 60  # 30 days — a movie's classification essentially never changes

# In-process layer, same pattern as homepage_cache — skips the Supabase
# round trip entirely for movies already seen during this server's uptime.
_memory_cache = {}

_failure_cooldown = {}
FAILURE_COOLDOWN_SECONDS = 120

def _get_cached_verdicts(movie_ids):
    now = time.time()
    found = {}
    missing_from_memory = []

    for mid in movie_ids:
        mem = _memory_cache.get(mid)
        if mem and (now - mem[0]) < MODERATION_CACHE_TTL:
            found[mid] = mem[1]
            continue

        cooldown = _failure_cooldown.get(mid)
        if cooldown and (now - cooldown) < FAILURE_COOLDOWN_SECONDS:
            # Recently failed classification — don't retry yet, exclude
            # conservatively in the meantime rather than hammering the API
            found[mid] = True
            continue

        missing_from_memory.append(mid)

    if not missing_from_memory:
        return found

    try:
        response = (
            supabase.table("movie_moderation_cache")
            .select("tmdb_id, is_explicit, checked_at")
            .in_("tmdb_id", missing_from_memory)
            .execute()
        )
        for row in (response.data or []):
            age = now - row["checked_at"]
            if age < MODERATION_CACHE_TTL:
                found[row["tmdb_id"]] = row["is_explicit"]
                _memory_cache[row["tmdb_id"]] = (row["checked_at"], row["is_explicit"])
    except Exception as e:
        print("MODERATION CACHE READ ERROR:", e)

    return found


def _save_verdicts(verdicts, titles):
    """verdicts: {tmdb_id: is_explicit}. Saves BOTH safe and flagged results,
    so neither ever gets re-classified again."""
    if not verdicts:
        return

    now = time.time()
    rows = [
        {
            "tmdb_id": mid,
            "is_explicit": is_explicit,
            "title": titles.get(mid, "Unknown"),
            "checked_at": now,
        }
        for mid, is_explicit in verdicts.items()
    ]

    for mid, is_explicit in verdicts.items():
        _memory_cache[mid] = (now, is_explicit)

    try:
        supabase.table("movie_moderation_cache").upsert(rows, on_conflict="tmdb_id").execute()
    except Exception as e:
        print("MODERATION CACHE WRITE ERROR:", e)


def _classify_single_batch(movies):
    if not movies:
        return {}

    movie_list = "\n".join(
        f"id={m['id']} | title=\"{m.get('title', '')}\" | overview=\"{(m.get('overview') or '')[:100]}\""
        for m in movies
    )

    prompt = f"""Identify ANY movie with explicit adult content, softcore erotica, graphic sex, or pornography.

Movies:
{movie_list}

Respond with ONLY a JSON array of excluded numeric IDs, e.g. [123, 456]. If none, respond with []."""

    max_retries = 3
    base_delay = 4

    for attempt in range(max_retries):
        try:
            with _groq_semaphore:  # wait here if 2 other calls are already in flight
                response = client.chat.completions.create(
                    model="openai/gpt-oss-120b",
                    max_tokens=150,
                    temperature=0.0,
                    messages=[{"role": "user", "content": prompt}],
                )
            raw_text = response.choices[0].message.content.strip()

            if raw_text.startswith("```"):
                raw_text = raw_text.strip("`")
                if raw_text.startswith("json"):
                    raw_text = raw_text[4:]
                raw_text = raw_text.strip()

            excluded_ids = set(int(i) for i in json.loads(raw_text) if str(i).isdigit())
            return {m["id"]: (m["id"] in excluded_ids) for m in movies}

        except json.JSONDecodeError as e:
            wait_time = base_delay * (2 ** attempt)
            print(f"[Empty/Malformed Response] Pausing {wait_time:.1f}s before retry {attempt + 1}/{max_retries}...")
            time.sleep(wait_time)

        except Exception as e:
            err_str = str(e)
            if "429" in err_str or "rate_limit_exceeded" in err_str:
                wait_time = base_delay * (2 ** attempt)
                match = re.search(r"try again in (\d+\.?\d*)s", err_str, re.IGNORECASE)
                if match:
                    wait_time = float(match.group(1)) + 0.5
                print(f"[Rate Limit Hit] Pausing {wait_time:.1f}s before retry {attempt + 1}/{max_retries}...")
                time.sleep(wait_time)
            else:
                print("CONTENT MODERATION ERROR:", e)
                break

    return {}


def _classify_batch(movies):
    if not movies:
        return {}

    all_verdicts = {}
    chunk_size = 20  # fewer round trips than the old chunk_size=6

    for i in range(0, len(movies), chunk_size):
        chunk = movies[i:i + chunk_size]
        verdicts = _classify_single_batch(chunk)
        all_verdicts.update(verdicts)

    return all_verdicts


def filter_explicit_movies(movies):
    if not movies:
        return movies

    all_ids = [m["id"] for m in movies]
    cached_verdicts = _get_cached_verdicts(all_ids)

    to_classify = [m for m in movies if m["id"] not in cached_verdicts]

    if to_classify:
        new_verdicts = _classify_batch(to_classify)

        if new_verdicts:
            titles = {m["id"]: m.get("title", "Unknown") for m in to_classify}
            _save_verdicts(new_verdicts, titles)
            cached_verdicts.update(new_verdicts)

        # Anything still missing a verdict genuinely failed even after
        # retries — put it on cooldown instead of retrying immediately
        # on the next request, and exclude it conservatively for now
        now = time.time()
        for m in to_classify:
            if m["id"] not in new_verdicts:
                _failure_cooldown[m["id"]] = now
                cached_verdicts[m["id"]] = True

    return [m for m in movies if not cached_verdicts.get(m["id"], False)]