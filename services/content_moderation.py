# services/content_moderation.py
import json
import re
import time
import threading
from services.groq_client import client
from services.supabase_client import supabase

_groq_semaphore = threading.Semaphore(2)

MODERATION_CACHE_TTL = 30 * 24 * 60 * 60  # 30 days — a movie's classification essentially never changes

# In-process layer — skips the Supabase round trip for movies already seen
# during this server's uptime.
_memory_cache = {}

# Per-movie cooldown after a failed classification
_failure_cooldown = {}
FAILURE_COOLDOWN_SECONDS = 120

# Global circuit breaker: once Groq is rate limited / down, stop calling it
# for a while instead of making every page request wait and retry.
_ai_paused_until = 0.0
AI_PAUSE_SECONDS = 120

# What to do with movies that have NO verdict because the AI is unavailable:
#   False -> let them through (the keyword layer already filtered them), and
#            DON'T cache anything, so they get classified once Groq is back.
#   True  -> hide them until they are classified (strictest, but pages can
#            come back empty while Groq is down).
FAIL_CLOSED = False

AI_MODEL = "openai/gpt-oss-120b"
CHUNK_SIZE = 20


def _ai_available():
    return time.time() >= _ai_paused_until


def _pause_ai(reason):
    global _ai_paused_until
    _ai_paused_until = time.time() + AI_PAUSE_SECONDS
    print(f"[Moderation] Groq paused for {AI_PAUSE_SECONDS}s: {reason}")


def _get_cached_verdicts(movie_ids):
    """Returns {tmdb_id: is_explicit} for every id that already has a verdict.
    Ids on failure cooldown are reported separately by the caller."""
    now = time.time()
    found = {}
    missing_from_memory = []

    for mid in movie_ids:
        mem = _memory_cache.get(mid)
        if mem and (now - mem[0]) < MODERATION_CACHE_TTL:
            found[mid] = mem[1]
        else:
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
            checked_at = float(row.get("checked_at") or 0)
            if (now - checked_at) < MODERATION_CACHE_TTL:
                found[row["tmdb_id"]] = bool(row["is_explicit"])
                _memory_cache[row["tmdb_id"]] = (checked_at, bool(row["is_explicit"]))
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


def record_explicit(movies):
    """Remembers movies already flagged by the cheap checks (TMDB adult flag
    or word list) as explicit in movie_moderation_cache. Runs whether or not
    the user's adult-content filter is on, costs no AI tokens, and the
    database write happens in a background thread so pages are not slowed."""
    new = {m["id"]: m.get("title", "Unknown") for m in movies
           if m.get("id") is not None and m["id"] not in _memory_cache}
    if not new:
        return

    now = time.time()
    rows = []
    for mid, title in new.items():
        _memory_cache[mid] = (now, True)
        rows.append({"tmdb_id": mid, "is_explicit": True, "title": title, "checked_at": now})

    def _write():
        try:
            supabase.table("movie_moderation_cache").upsert(rows, on_conflict="tmdb_id").execute()
        except Exception as e:
            print("MODERATION RECORD ERROR:", e)

    threading.Thread(target=_write, daemon=True).start()


def _parse_id_list(raw_text):
    """Pull a JSON array of ints out of the model reply, tolerating code
    fences and extra text around it. Raises ValueError if none is found."""
    if not raw_text:
        raise ValueError("empty response")
    match = re.search(r"\[[^\[\]]*\]", raw_text, re.DOTALL)
    if not match:
        raise ValueError("no JSON array in response")
    items = json.loads(match.group(0))
    return {int(i) for i in items if str(i).strip().lstrip("-").isdigit()}


def _classify_single_batch(movies):
    """Returns {id: is_explicit} for the whole batch, or {} if the AI call
    failed (caller treats {} as 'no verdict')."""
    if not movies:
        return {}

    movie_list = "\n".join(
        f"id={m['id']} | title=\"{m.get('title', '')}\" | year={(m.get('release_date') or '')[:4]} "
        f"| overview=\"{(m.get('overview') or '')[:300]}\""
        for m in movies
    )

    prompt = f"""You are a content-safety classifier for a family-friendly movie app.
Flag a movie ONLY if it is primarily pornography, softcore/erotic cinema, or has graphic sexual content as a core part of the film.
Do NOT flag ordinary romance, drama, horror or action films.

Movies:
{movie_list}

Respond with ONLY a JSON array of the flagged numeric IDs, e.g. [123, 456]. If none, respond with []."""

    max_retries = 2
    base_delay = 2

    for attempt in range(max_retries):
        try:
            with _groq_semaphore:
                response = client.chat.completions.create(
                    model=AI_MODEL,
                    # gpt-oss spends part of this budget on hidden reasoning;
                    # 150 left nothing for the actual answer.
                    max_tokens=1500,
                    temperature=0.0,
                    messages=[{"role": "user", "content": prompt}],
                )
            raw_text = (response.choices[0].message.content or "").strip()
            excluded_ids = _parse_id_list(raw_text)
            return {m["id"]: (m["id"] in excluded_ids) for m in movies}

        except (ValueError, json.JSONDecodeError) as e:
            print(f"[Moderation] Bad AI response ({e}), attempt {attempt + 1}/{max_retries}")
            time.sleep(base_delay)

        except Exception as e:
            err_str = str(e)
            lowered = err_str.lower()
            if "429" in err_str or "rate_limit" in lowered:
                wait_time = base_delay * (2 ** attempt)
                match = re.search(r"try again in (\d+\.?\d*)s", err_str, re.IGNORECASE)
                if match:
                    wait_time = float(match.group(1)) + 0.5
                if wait_time > 10 or attempt == max_retries - 1:
                    _pause_ai("rate limit (429)")
                    return {}
                print(f"[Moderation] Rate limited, waiting {wait_time:.1f}s")
                time.sleep(wait_time)
            elif "401" in err_str or "invalid_api_key" in lowered or "unauthorized" in lowered:
                _pause_ai("auth error (401) — check GROQ_API_KEY")
                return {}
            else:
                print("CONTENT MODERATION ERROR:", e)
                _pause_ai("unexpected error")
                return {}

    return {}


def _classify_batch(movies):
    all_verdicts = {}
    for i in range(0, len(movies), CHUNK_SIZE):
        if not _ai_available():
            break
        all_verdicts.update(_classify_single_batch(movies[i:i + CHUNK_SIZE]))
    return all_verdicts


def filter_explicit_movies(movies):
    """Drops movies the AI (or its cached verdict) marks as explicit.
    Safe to call often: each movie is classified at most once, ever."""
    if not movies:
        return movies

    ids = [m["id"] for m in movies if "id" in m]
    verdicts = _get_cached_verdicts(ids)

    now = time.time()
    to_classify = [
        m for m in movies
        if m.get("id") in ids and m["id"] not in verdicts
        and (now - _failure_cooldown.get(m["id"], 0)) >= FAILURE_COOLDOWN_SECONDS
    ]

    if to_classify and _ai_available():
        new_verdicts = _classify_batch(to_classify)
        if new_verdicts:
            titles = {m["id"]: m.get("title", "Unknown") for m in to_classify}
            _save_verdicts(new_verdicts, titles)
            verdicts.update(new_verdicts)
        for m in to_classify:
            if m["id"] not in new_verdicts:
                _failure_cooldown[m["id"]] = now

    def keep(m):
        mid = m.get("id")
        if mid in verdicts:
            return not verdicts[mid]
        # No verdict (AI unavailable / failed)
        return not FAIL_CLOSED

    return [m for m in movies if keep(m)]