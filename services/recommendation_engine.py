# services/recommendation_engine.py
import time
from services.supabase_client import supabase
from services.preferences import get_adult_content_enabled
from services.tmdb_client import get_movie_details, get_movies_by_genre_filtered, _contains_explicit_markers
from services.content_moderation import filter_explicit_movies

_rec_cache = {}
REC_CACHE_TTL = 600  # 10 minutes — fast in-process cache, resets on restart

# Persistent layer in the `user_recommendations_cache` Supabase table —
# survives restarts/redeploys and is shared across all server instances.
PERSISTENT_REC_CACHE_TTL = 3 * 60 * 60  # 3 hours


def _get_persistent_recs(user_id, adult_pref):
    try:
        result = supabase.table("user_recommendations_cache") \
            .select("recommendations, updated_at") \
            .eq("user_id", user_id) \
            .maybe_single() \
            .execute()
        if result and result.data:
            age = time.time() - result.data["updated_at"]
            stored = result.data["recommendations"]
            # New format: {"adult_pref": bool, "results": [...]}. Old rows
            # (a bare list) have no setting recorded, so they are ignored.
            if age < PERSISTENT_REC_CACHE_TTL and isinstance(stored, dict) \
                    and stored.get("adult_pref") == adult_pref:
                return stored.get("results")
    except Exception as e:
        print("PERSISTENT REC CACHE READ ERROR:", e)
    return None


def _set_persistent_recs(user_id, results, adult_pref):
    try:
        supabase.table("user_recommendations_cache").upsert({
            "user_id": user_id,
            "recommendations": {"adult_pref": adult_pref, "results": results},
            "updated_at": time.time(),
        }, on_conflict="user_id").execute()
    except Exception as e:
        print("PERSISTENT REC CACHE WRITE ERROR:", e)


def _delete_persistent_recs(user_id):
    try:
        supabase.table("user_recommendations_cache") \
            .delete() \
            .eq("user_id", user_id) \
            .execute()
    except Exception as e:
        print("PERSISTENT REC CACHE DELETE ERROR:", e)

MIN_HISTORY_FOR_RECS = 3
MAX_SOURCE_MOVIES = 15
MAX_RESULTS = 20

# Weight per action type — reflects how strongly each signals real taste
ACTION_WEIGHTS = {"watched": 3, "liked": 2, "wishlist": 1}

# The full standard genre set, tightly bound — every candidate genre
# must be one of these, nothing looser or more niche
CORE_GENRES = {
    "Action": 28, "Adventure": 12, "Animation": 16, "Comedy": 35,
    "Crime": 80, "Documentary": 99, "Drama": 18, "Family": 10751,
    "Fantasy": 14, "History": 36, "Horror": 27, "Music": 10402,
    "Mystery": 9648, "Romance": 10749, "Science Fiction": 878,
    "Thriller": 53, "War": 10752, "Western": 37,
}
CORE_GENRE_IDS = set(CORE_GENRES.values())


def invalidate_recommendations_cache(user_id):
    """Call this whenever a user's wishlist/liked/watched changes,
    so their next recommendation request (and genre score lookup)
    recomputes fresh instead of serving a stale cached result."""
    _rec_cache.pop(user_id, None)
    _score_cache.pop(user_id, None)
    _delete_persistent_recs(user_id)


def _get_weighted_user_movies(user_id):
    """
    Merge wishlist + liked + watched into one true chronological timeline,
    with each movie assigned its HIGHEST applicable weight (watched > liked
    > wishlist) if it appears in more than one list. Returns the most
    recent MAX_SOURCE_MOVIES as (movie_id, weight) pairs.
    """
    watched = supabase.table("watched_movies").select("tmdb_movie_id, watched_at").eq("user_id", user_id).execute()
    liked = supabase.table("liked_movies").select("tmdb_movie_id, liked_at").eq("user_id", user_id).execute()
    wishlist = supabase.table("wishlist").select("tmdb_movie_id, added_at").eq("user_id", user_id).execute()

    weight_map = {}
    timeline = []

    for row in (watched.data or []):
        mid = row["tmdb_movie_id"]
        timeline.append((mid, row["watched_at"]))
        weight_map[mid] = max(weight_map.get(mid, 0), ACTION_WEIGHTS["watched"])

    for row in (liked.data or []):
        mid = row["tmdb_movie_id"]
        timeline.append((mid, row["liked_at"]))
        weight_map[mid] = max(weight_map.get(mid, 0), ACTION_WEIGHTS["liked"])

    for row in (wishlist.data or []):
        mid = row["tmdb_movie_id"]
        timeline.append((mid, row["added_at"]))
        weight_map[mid] = max(weight_map.get(mid, 0), ACTION_WEIGHTS["wishlist"])

    timeline.sort(key=lambda x: x[1], reverse=True)

    ordered_ids = []
    seen = set()
    for mid, _ in timeline:
        if mid not in seen:
            seen.add(mid)
            ordered_ids.append(mid)

    sample_ids = ordered_ids[:MAX_SOURCE_MOVIES]
    return [(mid, weight_map[mid]) for mid in sample_ids], ordered_ids


def _get_child_lock_status(user_id):
    result = supabase.table("profiles").select("child_lock_enabled").eq("id", user_id).maybe_single().execute()
    if result and result.data:
        return bool(result.data.get("child_lock_enabled"))
    return False


def _get_audience_skew(movie_ids):
    if not movie_ids:
        return "unknown"

    result = supabase.table("movies_cache").select("audience_type").in_("tmdb_movie_id", movie_ids[:MAX_SOURCE_MOVIES]).execute()
    rows = result.data or []

    adult_count = sum(1 for r in rows if r.get("audience_type", "").endswith("-adult"))
    family_count = sum(1 for r in rows if r.get("audience_type", "").endswith(("-family", "-kids")))

    if adult_count == 0 and family_count == 0:
        return "unknown"
    return "adult" if adult_count >= family_count else "family"


def _build_top_weighted_genres(weighted_movies):
    """Tally genre WEIGHT (not raw count) across the user's sample,
    restricted to CORE_GENRE_IDS. Returns the top 2 as (genre_id, weight)."""
    genre_weight = {}

    for movie_id, weight in weighted_movies:
        try:
            details = get_movie_details(movie_id)
            for genre in details.get("genres", []):
                if genre["id"] in CORE_GENRE_IDS:
                    genre_weight[genre["id"]] = genre_weight.get(genre["id"], 0) + weight
        except Exception:
            pass

    return sorted(genre_weight.items(), key=lambda x: x[1], reverse=True)[:2]


def _compute_recommendations(user_id):
    weighted_movies, all_movie_ids = _get_weighted_user_movies(user_id)

    if len(all_movie_ids) < MIN_HISTORY_FOR_RECS:
        return []

    top_genres = _build_top_weighted_genres(weighted_movies)
    if not top_genres:
        return []

    child_lock = _get_child_lock_status(user_id)
    skew = _get_audience_skew(all_movie_ids)
    adult_pref = get_adult_content_enabled(user_id)

    cert_lte, cert_gte = None, None
    if child_lock:
        cert_lte = "PG"
    elif skew == "adult":
        cert_gte = None
    elif skew == "family":
        cert_lte = "PG-13"

    seen_ids = set(all_movie_ids)
    candidates = []

    total_weight = sum(w for _, w in top_genres)
    top_genre_ids_only = {gid for gid, _ in top_genres}
    non_top_core_genres = CORE_GENRE_IDS - top_genre_ids_only

    for genre_id, weight in top_genres:
        quota = max(3, round(MAX_RESULTS * (weight / total_weight)))
        try:
            # Fetch candidates for this genre WITHOUT restricting adult
            # content at the TMDB query level — we filter that separately,
            # after we already have the top-genre matches, so the person's
            # actual taste (genre) always drives selection first.
            movies = get_movies_by_genre_filtered(
                genre_id,
                certification_lte=cert_lte,
                certification_gte=cert_gte,
                apply_tone_filter=True,
                exclude_genre_ids=non_top_core_genres,
                include_adult=adult_pref,
            ).get("results", [])

            added = 0
            for m in movies:
                if m["id"] not in seen_ids:
                    candidates.append(m)
                    seen_ids.add(m["id"])
                    added += 1
                    if added >= quota:
                        break
        except Exception:
            pass

    if child_lock:
        excluded = {27, 53, 80, 10752}
        candidates = [m for m in candidates if not set(m.get("genre_ids", [])) & excluded]

    # Explicit-content check runs LAST, as its own pass over the genre-
    # matched candidates — respects the user's toggle instead of always
    # blocking regardless of preference.
    if not adult_pref:
        candidates = [
            m for m in candidates
            if not m.get("adult") and not _contains_explicit_markers(m)
        ]
        try:
            candidates = filter_explicit_movies(candidates)
        except Exception as e:
            print("MODERATION ERROR IN RECOMMENDATIONS:", e)

    return candidates[:MAX_RESULTS]


def get_recommendations_for_user(user_id):
    now = time.time()
    adult_pref = get_adult_content_enabled(user_id)

    # L1: fast in-process cache (10 min, per server instance) — only valid
    # for the toggle value it was built with, so flipping the toggle can
    # never serve stale results.
    cached = _rec_cache.get(user_id)
    if cached and (now - cached[0]) < REC_CACHE_TTL and cached[2] == adult_pref:
        return cached[1]

    # L2: persistent Supabase cache (3 hrs, survives restarts, shared
    # across instances) — avoids recomputing/re-hitting TMDB on every
    # cold start or across horizontally-scaled server processes.
    persistent = _get_persistent_recs(user_id, adult_pref)
    if persistent is not None:
        _rec_cache[user_id] = (now, persistent, adult_pref)
        return persistent

    results = _compute_recommendations(user_id)

    _rec_cache[user_id] = (now, results, adult_pref)
    _set_persistent_recs(user_id, results, adult_pref)
    return results















_score_cache = {}


def get_user_genre_scores(user_id):
    """
    Returns a weighted score per core genre across the user's ENTIRE
    history (not sample-limited like recommendations). Used for the
    profile page's taste breakdown.
    """
    now = time.time()
    cached = _score_cache.get(user_id)
    if cached and (now - cached[0]) < REC_CACHE_TTL:
        return cached[1]

    watched = supabase.table("watched_movies").select("tmdb_movie_id").eq("user_id", user_id).execute()
    liked = supabase.table("liked_movies").select("tmdb_movie_id").eq("user_id", user_id).execute()
    wishlist = supabase.table("wishlist").select("tmdb_movie_id").eq("user_id", user_id).execute()

    weight_map = {}
    for row in (watched.data or []):
        mid = row["tmdb_movie_id"]
        weight_map[mid] = max(weight_map.get(mid, 0), ACTION_WEIGHTS["watched"])
    for row in (liked.data or []):
        mid = row["tmdb_movie_id"]
        weight_map[mid] = max(weight_map.get(mid, 0), ACTION_WEIGHTS["liked"])
    for row in (wishlist.data or []):
        mid = row["tmdb_movie_id"]
        weight_map[mid] = max(weight_map.get(mid, 0), ACTION_WEIGHTS["wishlist"])

    genre_id_to_name = {v: k for k, v in CORE_GENRES.items()}
    genre_scores = {name: 0 for name in CORE_GENRES}

    for movie_id, weight in weight_map.items():
        try:
            details = get_movie_details(movie_id)
            for genre in details.get("genres", []):
                name = genre_id_to_name.get(genre["id"])
                if name:
                    genre_scores[name] += weight
        except Exception:
            pass

    _score_cache[user_id] = (now, genre_scores)
    return genre_scores