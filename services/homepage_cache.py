import time
from services.supabase_client import supabase

HOMEPAGE_CACHE_TTL = 3 * 60 * 60
MIN_RESULTS_TO_CACHE = 5

_memory_cache = {}


def _result_count(data):
    if isinstance(data, dict):
        return len(data.get("results") or [])
    if isinstance(data, list):
        return len(data)
    return MIN_RESULTS_TO_CACHE


def get_or_set_cache(cache_key, fetch_fn, ttl=HOMEPAGE_CACHE_TTL, min_results=MIN_RESULTS_TO_CACHE):
    now = time.time()

    mem = _memory_cache.get(cache_key)
    if mem and (now - mem[0]) < ttl and _result_count(mem[1]) >= min_results:
        return mem[1]

    cached = None
    for attempt in range(2):
        try:
            cached = (
                supabase.table("homepage_cache")
                .select("payload, updated_at")
                .eq("cache_key", cache_key)
                .maybe_single()
                .execute()
            )
            break
        except Exception as e:
            if attempt == 0:
                time.sleep(0.2)
                continue
            print("HOMEPAGE CACHE READ ERROR:", e)

    if cached and cached.data:
        age = now - cached.data["updated_at"]
        if age < ttl and _result_count(cached.data["payload"]) >= min_results:
            _memory_cache[cache_key] = (cached.data["updated_at"], cached.data["payload"])
            return cached.data["payload"]

    data = fetch_fn()

    if _result_count(data) < min_results:
        print(f"HOMEPAGE CACHE SKIP-WRITE ({_result_count(data)} results, need {min_results}) for '{cache_key}'")
        return data

    _memory_cache[cache_key] = (now, data)

    try:
        supabase.table("homepage_cache").upsert(
            {
                "cache_key": cache_key,
                "payload": data,
                "updated_at": now,
            },
            on_conflict="cache_key",
        ).execute()
    except Exception as e:
        print("HOMEPAGE CACHE WRITE ERROR:", e)

    return data


def delete_cache(cache_key):
    _memory_cache.pop(cache_key, None)
    try:
        supabase.table("homepage_cache").delete().eq("cache_key", cache_key).execute()
    except Exception as e:
        print("HOMEPAGE CACHE DELETE ERROR:", e)


def clear_all_homepage_cache():
    _memory_cache.clear()
    try:
        supabase.table("homepage_cache").delete().neq("cache_key", "").execute()
    except Exception as e:
        print("HOMEPAGE CACHE CLEAR ALL ERROR:", e)