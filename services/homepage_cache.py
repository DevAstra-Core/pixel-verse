# services/homepage_cache.py
import time
from services.supabase_client import supabase

# 3 hours — matches how long the homepage should stay fixed before
# re-fetching from TMDB / recomputing.
HOMEPAGE_CACHE_TTL = 3 * 60 * 60

# A cached payload with fewer results than this is treated as BROKEN, not
# valid data — e.g. a carousel that returned 1 card or 0 cards because of
# a transient TMDB/Groq hiccup. Broken payloads are never written to cache
# and are ignored (treated as a miss, triggering a refetch) if found
# already sitting in the table from before this fix existed.
MIN_RESULTS_TO_CACHE = 5

# Fast in-process cache sitting in front of Supabase. A cache "hit" still
# meant a network round trip to Supabase on every single request — this
# dict skips that entirely for the rest of the server's uptime (until TTL
# expires), while Supabase still backs it up across restarts/instances.
_memory_cache = {}


def _result_count(data):
    """How many movies a cached/fetched payload actually contains, so we
    can tell a real result apart from a broken/partial one."""
    if isinstance(data, dict):
        return len(data.get("results") or [])
    if isinstance(data, list):
        return len(data)
    return MIN_RESULTS_TO_CACHE  # unknown shape -> don't block it, assume fine


def get_or_set_cache(cache_key, fetch_fn, ttl=HOMEPAGE_CACHE_TTL, min_results=MIN_RESULTS_TO_CACHE):
    """
    Two-layer cache: in-process dict (instant) -> Supabase table (survives
    restarts) -> fetch_fn() (TMDB / model, slowest, only on a real miss).

    Self-healing: a payload with fewer than `min_results` items is never
    written to either cache layer, and an existing row that already looks
    broken (from before this check existed, or from a previous bad fetch)
    is ignored rather than trusted — both cases fall through to a fresh
    fetch_fn() call instead of locking a bad result in for the next
    3 hours.
    """
    now = time.time()

    mem = _memory_cache.get(cache_key)
    if mem and (now - mem[0]) < ttl and _result_count(mem[1]) >= min_results:
        return mem[1]

    cached = None
    for attempt in range(2):  # one retry on transient connection errors
        try:
            cached = supabase.table("homepage_cache") \
                .select("payload, updated_at") \
                .eq("cache_key", cache_key) \
                .maybe_single() \
                .execute()
            break
        except Exception as e:
            if attempt == 0:
                time.sleep(0.2)  # brief pause, then retry once
                continue
            print("HOMEPAGE CACHE READ ERROR:", e)

    if cached and cached.data:
        age = now - cached.data["updated_at"]
        if age < ttl and _result_count(cached.data["payload"]) >= min_results:
            _memory_cache[cache_key] = (cached.data["updated_at"], cached.data["payload"])
            return cached.data["payload"]
        # Either stale, or the stored payload itself looks broken (too few
        # results) — don't trust it, fall through to a fresh fetch.

    data = fetch_fn()

    if _result_count(data) < min_results:
        # Don't lock a broken/partial result in for the next 3 hours.
        # Still return it so THIS request renders something rather than
        # erroring, but skip writing to memory/Supabase so the very next
        # request retries fetch_fn() fresh instead of being stuck.
        print(f"HOMEPAGE CACHE SKIP-WRITE ({_result_count(data)} results, need {min_results}) for '{cache_key}'")
        return data

    _memory_cache[cache_key] = (now, data)

    try:
        supabase.table("homepage_cache").upsert({
            "cache_key": cache_key,
            "payload": data,
            "updated_at": now,
        }, on_conflict="cache_key").execute()
    except Exception as e:
        print("HOMEPAGE CACHE WRITE ERROR:", e)

    return data


def delete_cache(cache_key):
    _memory_cache.pop(cache_key, None)
    try:
        supabase.table("homepage_cache").delete().eq("cache_key", cache_key).execute()
    except Exception as e:
        print("HOMEPAGE CACHE DELETE ERROR:", e)