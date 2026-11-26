import json
import re
import threading
import time
from services.groq_client import client
from services.supabase_client import supabase

_groq_semaphore = threading.Semaphore(2)
_cache_lock = threading.Lock()

MODERATION_CACHE_TTL = 30 * 24 * 60 * 60  # 30 days
FAILURE_COOLDOWN_SECONDS = 120
CHUNK_SIZE = 20

_memory_cache = {}
_failure_cooldown = {}

OBVIOUS_ADULT_RE = re.compile(
    r"\b("
    r"porn|porno|pornography|erotic|erotica|xxx|nudity|nude|lust|softcore|hardcore|"
    r"hentai|nsfw|sex|sexual|sexploitation|prostitut\w*|escort|stripper|strip club|"
    r"blue film|adult film|seduction|seductive|365 days|hotel desire|desnudos"
    r")\b",
    re.IGNORECASE,
)

EXPLICIT_SEARCH_QUERY_RE = re.compile(
    r"\b("
    r"nude|nudity|sex|sexual|erotic|erotica|lust|porn|porno|pornography|xxx|"
    r"softcore|hardcore|hentai|nsfw|escort|stripper|blue film|adult film|hot movie\w*"
    r")\b",
    re.IGNORECASE,
)


def is_explicit_search_query(query: str) -> bool:
    if not query:
        return False
    return bool(EXPLICIT_SEARCH_QUERY_RE.search(query.strip()))


def is_obviously_explicit(movie: dict) -> bool:
    if movie.get("adult") is True or movie.get("softcore") is True:
        return True
    blob = " ".join([
        str(movie.get("title") or ""),
        str(movie.get("original_title") or ""),
        str(movie.get("overview") or "")[:240],
    ])
    return bool(OBVIOUS_ADULT_RE.search(blob))


def _get_cached_verdicts(movie_ids):
    now = time.time()
    found = {}
    missing_from_memory = []

    with _cache_lock:
        for mid in movie_ids:
            mem = _memory_cache.get(mid)
            if mem and (now - mem[0]) < MODERATION_CACHE_TTL:
                found[mid] = mem[1]
                continue

            cooldown = _failure_cooldown.get(mid)
            if cooldown and (now - cooldown) < FAILURE_COOLDOWN_SECONDS:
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
        with _cache_lock:
            for row in (response.data or []):
                checked_at = float(row["checked_at"])
                if (now - checked_at) < MODERATION_CACHE_TTL:
                    mid = int(row["tmdb_id"])
                    is_exp = bool(row["is_explicit"])
                    found[mid] = is_exp
                    _memory_cache[mid] = (checked_at, is_exp)
    except Exception as e:
        print("MODERATION CACHE READ ERROR:", e)

    return found


def _save_verdicts(verdicts, titles):
    if not verdicts:
        return

    now = time.time()
    rows = [
        {
            "tmdb_id": mid,
            "is_explicit": is_explicit,
            "title": (titles.get(mid) or "Unknown")[:200],
            "checked_at": now,
        }
        for mid, is_explicit in verdicts.items()
    ]

    with _cache_lock:
        for mid, is_explicit in verdicts.items():
            _memory_cache[mid] = (now, is_explicit)

    try:
        supabase.table("movie_moderation_cache").upsert(rows, on_conflict="tmdb_id").execute()
    except Exception as e:
        print("MODERATION CACHE WRITE ERROR:", e)


def _extract_excluded_ids(raw_text):
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()

    parsed = json.loads(text)
    if isinstance(parsed, dict):
        items = parsed.get("excluded_ids") or parsed.get("ids") or []
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise ValueError("Unexpected JSON root type")

    return {int(i) for i in items if isinstance(i, (int, str)) and str(i).strip().isdigit()}


def _classify_single_batch(movies):
    if not movies:
        return {}

    movie_list = "\n".join(
        f'id={m["id"]} | title="{(m.get("title") or "")[:80]}" | orig="{(m.get("original_title") or "")[:80]}" | overview="{(m.get("overview") or "")[:120]}"'
        for m in movies
    )

    prompt = f"""Identify ANY movie with explicit adult content, softcore erotica, nudity-focused themes, lust/erotic thrillers, graphic sex, or pornography.

Movies:
{movie_list}

Respond with ONLY a JSON array of excluded numeric IDs, e.g. [123, 456]. If none, respond with []."""

    max_retries = 2
    for attempt in range(max_retries):
        try:
            with _groq_semaphore:
                response = client.chat.completions.create(
                    model="openai/gpt-oss-120b",
                    max_tokens=200,
                    temperature=0.0,
                    messages=[{"role": "user", "content": prompt}],
                )
            raw_text = (response.choices[0].message.content or "").strip()
            excluded_ids = _extract_excluded_ids(raw_text)
            return {int(m["id"]): (int(m["id"]) in excluded_ids) for m in movies}

        except (json.JSONDecodeError, ValueError) as e:
            wait_time = min(1.0 * (2 ** attempt), 2.0)
            print(f"[Malformed Moderation JSON] Pausing {wait_time:.1f}s (attempt {attempt + 1}/{max_retries}): {e}")
            time.sleep(wait_time)

        except Exception as e:
            err_str = str(e)
            if "429" in err_str or "rate_limit_exceeded" in err_str:
                wait_time = 2.0
                match = re.search(r"try again in (\d+\.?\d*)s", err_str, re.IGNORECASE)
                if match:
                    wait_time = min(float(match.group(1)) + 0.25, 3.0)
                print(f"[Moderation Rate Limit] Pausing {wait_time:.1f}s (attempt {attempt + 1}/{max_retries})")
                time.sleep(wait_time)
            else:
                print("CONTENT MODERATION ERROR:", e)
                break

    return {}


def _classify_batch(movies):
    if not movies:
        return {}

    all_verdicts = {}
    for i in range(0, len(movies), CHUNK_SIZE):
        chunk = movies[i:i + CHUNK_SIZE]
        all_verdicts.update(_classify_single_batch(chunk))
    return all_verdicts


def filter_explicit_movies(movies):
    if not movies:
        return movies

    hard_flagged = {}
    titles = {}
    remaining = []

    for m in movies:
        mid = m.get("id")
        if mid is None:
            continue
        mid = int(mid)
        titles[mid] = m.get("title", "Unknown")
        if is_obviously_explicit(m):
            hard_flagged[mid] = True
        else:
            remaining.append(m)

    if hard_flagged:
        _save_verdicts(hard_flagged, titles)

    if not remaining:
        return []

    all_ids = [int(m["id"]) for m in remaining]
    cached_verdicts = _get_cached_verdicts(all_ids)
    cached_verdicts.update(hard_flagged)

    to_classify = [m for m in remaining if int(m["id"]) not in cached_verdicts]

    if to_classify:
        new_verdicts = _classify_batch(to_classify)

        if new_verdicts:
            _save_verdicts(new_verdicts, titles)
            cached_verdicts.update(new_verdicts)

        now = time.time()
        with _cache_lock:
            for m in to_classify:
                mid = int(m["id"])
                if mid not in new_verdicts:
                    _failure_cooldown[mid] = now
                    cached_verdicts[mid] = True

    return [
        m for m in remaining
        if not cached_verdicts.get(int(m["id"]), True)
    ]