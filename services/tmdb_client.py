# services/tmdb_client.py
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from config import TMDB_API_KEY, TMDB_BASE_URL
from services.homepage_cache import get_or_set_cache
import time
from datetime import datetime
import re


_cache = {}
CACHE_TTL = 300  # 5 minutes

# Build one reusable session with automatic retry on transient failures
_session = requests.Session()
_retry_strategy = Retry(
    total=3,                          # retry up to 3 times
    backoff_factor=0.5,               # wait 0.5s, then 1s, then 2s between retries
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"],
)
_adapter = HTTPAdapter(max_retries=_retry_strategy)
_session.mount("https://", _adapter)
_session.mount("http://", _adapter)




# Matches CJK (Chinese/Japanese/Korean) characters — used to filter out
# movies with no English title available, which display as untranslated
# native-script text and are unreadable/unusable in this app.
_CJK_PATTERN = re.compile(r'[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]')


def _has_untranslated_title(movie):
    title = movie.get("title", "") or ""
    return bool(_CJK_PATTERN.search(title))



def _get_cached(cache_key, fetch_fn):
    now = time.time()
    if cache_key in _cache:
        cached_time, cached_data = _cache[cache_key]
        if now - cached_time < CACHE_TTL:
            return cached_data

    data = fetch_fn()
    _cache[cache_key] = (now, data)
    return data


EXPLICIT_CONTENT_MARKERS = [
    "xxx", "hooker", "erotic", "softcore", "porn", "prostitut",
    "escort", "sex worker", "nude photography", "strip club",
    "stripper", "seduction game", "vmx", "adult film","ghost stories",
    "blue film", "desnudos", "365 days", "hotel desire", "provocazione","adultery","pussycat","virgin","aunt","seduction","seductive","affair","infidelity",
]


def _contains_explicit_markers(movie):
    text = " ".join([
        movie.get("title", "") or "",
        movie.get("original_title", "") or "",
        movie.get("overview", "") or "",
    ]).lower()
    return any(marker in text for marker in EXPLICIT_CONTENT_MARKERS)

def _get(endpoint, params=None):
    if params is None:
        params = {}
    params.setdefault("include_adult", "false")
    params["api_key"] = TMDB_API_KEY

    response = _session.get(f"{TMDB_BASE_URL}{endpoint}", params=params, timeout=8)
    response.raise_for_status()
    data = response.json()

    if isinstance(data.get("results"), list):
        # Always filter untranslated titles, regardless of adult-content setting
        data["results"] = [m for m in data["results"] if not _has_untranslated_title(m)]

        # Adult-content filtering only applies when the setting is off
        if params.get("include_adult") == "false":
            data["results"] = [
                m for m in data["results"]
                if not m.get("softcore") and not _contains_explicit_markers(m)
            ]

    return data


# Curated list of TMDB keyword terms that reliably indicate explicit
# content — resolved to their keyword IDs once, then excluded directly
# in every discover-based request (genre, year, company, recommendations).
EXPLICIT_KEYWORD_TERMS = [
    "softcore", "erotica", "erotic movie", "pornography",
    "sex work", "sexploitation", "female nudity", "male nudity",
]

_explicit_keyword_ids_cache = None


def get_explicit_keyword_ids():
    global _explicit_keyword_ids_cache
    if _explicit_keyword_ids_cache is not None:
        return _explicit_keyword_ids_cache

    ids = []
    for term in EXPLICIT_KEYWORD_TERMS:
        kid = get_keyword_id(term)
        if kid:
            ids.append(kid)

    _explicit_keyword_ids_cache = ids
    return ids



def get_trending(time_window="week", include_adult=False):
    return get_or_set_cache(
        f"trending_{time_window}_{include_adult}",
        lambda: _get(f"/trending/movie/{time_window}", params={"include_adult": str(include_adult).lower()})
    )


def get_movie_details(tmdb_movie_id):
    return _get(f"/movie/{tmdb_movie_id}", params={"append_to_response": "credits"})


# Genres that, when combined with certain "core" genres, tend to signal
# a darker/different tone than what a user searching that word expects
GENRE_TONE_EXCLUSIONS = {
    35: [27, 18, 53, 10752],   # Comedy: exclude Horror, Drama, Thriller, War
    27: [35],                  # Horror: exclude Comedy
    28: [16, 10751],           # Action: exclude Animation, Family
    12: [16, 10751],           # Adventure: exclude Animation, Family
    878: [16, 10751],          # Science Fiction: exclude Animation, Family
}

def get_movies_by_genre(genre_id, page=1, apply_tone_filter=False, include_adult=False):
    params = {"with_genres": genre_id, "page": page, "sort_by": "popularity.desc", "include_adult": str(include_adult).lower()}
    if apply_tone_filter and genre_id in GENRE_TONE_EXCLUSIONS:
        exclude = GENRE_TONE_EXCLUSIONS[genre_id]
        params["without_genres"] = "|".join(str(g) for g in exclude)

    cache_key = f"genre_{genre_id}_{page}_{apply_tone_filter}_{include_adult}"
    return get_or_set_cache(cache_key, lambda: _get("/discover/movie", params=params))


def search_movies(query, page=1, include_adult=False):
    return _get("/search/movie", params={"query": query, "page": page, "include_adult": str(include_adult).lower()})



def get_movies_by_director(person_id, page=1):
    data = _get(f"/person/{person_id}/movie_credits")
    directed = [
        credit for credit in data.get("crew", [])
        if credit.get("job") == "Director"
    ]
    return directed


def search_person(query):
    return _get_cached(f"person_{query}", lambda: _get("/search/person", params={"query": query}))


def get_genre_list():
    return _get("/genre/movie/list")


def get_movie_keywords(tmdb_movie_id):
    """TMDB's own keyword tags for a movie — e.g. 'superhero', 'based on comic'."""
    data = _get(f"/movie/{tmdb_movie_id}/keywords")
    return [k["id"] for k in data.get("keywords", [])]


def get_movies_by_keywords(keyword_ids, exclude_id=None):
    """Discover movies sharing any of the given TMDB keyword ids."""
    if not keyword_ids:
        return []
    keyword_str = "|".join(str(k) for k in keyword_ids[:5])  # limit to top 5 keywords
    data = _get("/discover/movie", params={"with_keywords": keyword_str, "sort_by": "popularity.desc"})
    results = data.get("results", [])
    if exclude_id:
        results = [m for m in results if m["id"] != exclude_id]
    return results


def search_keyword(query):
    return _get("/search/keyword", params={"query": query})


def get_movies_by_keyword_search(query):
    """Looks up a keyword by name, then finds movies tagged with it."""
    data = search_keyword(query)
    results = data.get("results", [])
    if not results:
        return []
    keyword_id = results[0]["id"]
    return get_movies_by_keywords([keyword_id])


def get_similar_movies(tmdb_movie_id):
    def fetch():
        native_similar = _get(f"/movie/{tmdb_movie_id}/similar").get("results", [])

        try:
            keyword_ids = get_movie_keywords(tmdb_movie_id)
            keyword_matches = get_movies_by_keywords(keyword_ids, exclude_id=tmdb_movie_id)
        except Exception:
            keyword_matches = []

        # Merge, dedupe by id, keyword matches first (more relevant for franchises)
        seen_ids = set()
        combined = []
        for movie in keyword_matches + native_similar:
            if movie["id"] not in seen_ids:
                seen_ids.add(movie["id"])
                combined.append(movie)

        return {"results": combined}

    return _get_cached(f"similar_{tmdb_movie_id}", fetch)




def get_movies_by_company(company_id, page=1, include_adult=False):
    return get_or_set_cache(
        f"company_{company_id}_{page}_{include_adult}",
        lambda: _get("/discover/movie", params={"with_companies": company_id, "page": page, "include_adult": str(include_adult).lower()})
    )


def get_movies_by_year(year, page=1, include_adult=False):
    return get_or_set_cache(
        f"year_{year}_{page}_{include_adult}",
        lambda: _get("/discover/movie", params={
            "primary_release_year": year, "sort_by": "vote_average.desc",
            "vote_count.gte": 100, "page": page, "include_adult": str(include_adult).lower()
        })
    )


def get_director_profile(name):
    """Returns a director's TMDB profile photo + id for the homepage directors row."""
    data = search_person(name)
    results = data.get("results", [])
    return results[0] if results else None


def get_now_playing(page=1, include_adult=False):
    return get_or_set_cache(
        f"now_playing_{page}_{include_adult}",
        lambda: _get("/movie/now_playing", params={"page": page, "include_adult": str(include_adult).lower()})
    )

SEARCH_STOPWORDS = {"movie", "movies", "film", "films", "cinema"}

def smart_search(query, page=1, include_adult=False):
    genres = get_genre_list().get("genres", [])
    query_lower = query.strip().lower()
    words = query_lower.split()

    matched_language = None
    matched_country = None
    remaining_words = []

    for word in words:
        if word in LANGUAGE_MAP and not matched_language:
            entry = LANGUAGE_MAP[word]
            if isinstance(entry, dict):
                matched_language = entry["language"]
                matched_country = entry.get("country")
            else:
                matched_language = entry
        elif word not in SEARCH_STOPWORDS:
            remaining_words.append(word)

    remaining_query = " ".join(remaining_words).strip()
    matched_genre = None
    if remaining_query:
        matched_genre = next((g for g in genres if g["name"].lower() == remaining_query), None)
        if not matched_genre and len(remaining_query) >= 3:
            matched_genre = next((g for g in genres if remaining_query in g["name"].lower()), None)

    if matched_language:
        genre_id = matched_genre["id"] if matched_genre else None
        return get_movies_by_language(matched_language, genre_id, page, apply_tone_filter=True, origin_country=matched_country)

    if matched_genre:
        return get_movies_by_genre(matched_genre["id"], page, apply_tone_filter=True, include_adult=include_adult)

    return search_movies(query, page, include_adult=include_adult)


def get_movies_by_genre_filtered(genre_id, page=1, certification_lte=None, certification_gte=None, apply_tone_filter=False, include_adult=False, exclude_genre_ids=None):
    params = {"with_genres": genre_id, "page": page, "sort_by": "popularity.desc", "include_adult": str(include_adult).lower()}

    exclusions = set()
    if apply_tone_filter and genre_id in GENRE_TONE_EXCLUSIONS:
        exclusions.update(GENRE_TONE_EXCLUSIONS[genre_id])
    if exclude_genre_ids:
        exclusions.update(exclude_genre_ids)
    exclusions.discard(genre_id)

    if exclusions:
        params["without_genres"] = "|".join(str(g) for g in exclusions)

    if not include_adult:
        keyword_ids = get_explicit_keyword_ids()
        if keyword_ids:
            params["without_keywords"] = "|".join(str(k) for k in keyword_ids)

    if certification_lte or certification_gte:
        params["certification_country"] = "US"
        if certification_lte:
            params["certification.lte"] = certification_lte
        if certification_gte:
            params["certification.gte"] = certification_gte

    return _get("/discover/movie", params=params)





LANGUAGE_MAP = {
    "hindi": "hi",
    "bollywood": "hi",
    "bangla": {"language": "bn", "country": "IN"},
    "bengali": {"language": "bn", "country": "IN"},
    "tamil": "ta",
    "telugu": "te",
    "malayalam": "ml",
    "kannada": "kn",
    "punjabi": "pa",
    "marathi": "mr",
    "korean": "ko",
    "japanese": "ja",
    "spanish": "es",
    "french": "fr",
    "hollywood": "en",
    "english": "en",
}
def get_movies_by_language(language_code, genre_id=None, page=1, apply_tone_filter=False, origin_country=None):
    current_year = datetime.now().year

    def build_params(years_back, min_votes):
        params = {
            "with_original_language": language_code,
            "sort_by": "popularity.desc",
            "page": page,
            "primary_release_date.gte": f"{current_year - years_back}-01-01",
            "vote_count.gte": min_votes,
        }
        if origin_country:
            params["with_origin_country"] = origin_country
        if genre_id:
            params["with_genres"] = genre_id
            if apply_tone_filter and genre_id in GENRE_TONE_EXCLUSIONS:
                exclude = GENRE_TONE_EXCLUSIONS[genre_id]
                params["without_genres"] = "|".join(str(g) for g in exclude)
        return params

    data = _get("/discover/movie", params=build_params(20, 15))   # was 10, 20

    if len(data.get("results", [])) < 8:
        data = _get("/discover/movie", params=build_params(30, 5))   # was 20, 5

    if len(data.get("results", [])) < 8:
        data = _get("/discover/movie", params=build_params(50, 0))

    return data


SOUTH_INDIAN_LANGUAGES = ["ta", "te", "ml", "kn"]  # Tamil, Telugu, Malayalam, Kannada


def get_south_indian_movies(apply_tone_filter=False):
    """
    Merges popular movies across Tamil, Telugu, Malayalam and Kannada into
    one row, interleaved round-robin so no single language dominates the
    front of the list.
    """
    per_language_lists = []
    for lang in SOUTH_INDIAN_LANGUAGES:
        try:
            data = get_movies_by_language(lang, apply_tone_filter=apply_tone_filter)
            per_language_lists.append(data.get("results", []))
        except Exception:
            per_language_lists.append([])

    seen_ids = set()
    combined = []
    max_len = max((len(lst) for lst in per_language_lists), default=0)

    for i in range(max_len):
        for lst in per_language_lists:
            if i < len(lst):
                movie = lst[i]
                if movie["id"] not in seen_ids:
                    seen_ids.add(movie["id"])
                    combined.append(movie)

    return {"results": combined}


def get_movie_credits_light(tmdb_movie_id):
    """Just the genre list for a movie, without pulling full details every time."""
    return _get(f"/movie/{tmdb_movie_id}").get("genres", [])


def get_keyword_id(name):
    """Resolves a keyword name to its TMDB id, cached indefinitely
    since keyword-name-to-id mappings never change."""
    return _get_cached(f"keyword_id_{name}", lambda: (
        search_keyword(name).get("results", [{}])[0].get("id")
        if search_keyword(name).get("results") else None
    ))





#movie trailer addition

def _pick_best_trailer(results):
    # Prefer an official trailer, then any trailer, then any YouTube video at all
    trailer = next(
        (v for v in results if v.get("site") == "YouTube" and v.get("type") == "Trailer" and v.get("official")),
        None
    )
    if not trailer:
        trailer = next(
            (v for v in results if v.get("site") == "YouTube" and v.get("type") == "Trailer"),
            None
        )
    if not trailer:
        trailer = next((v for v in results if v.get("site") == "YouTube"), None)
    return trailer


def get_movie_videos(tmdb_movie_id):
    """Fetches trailers/videos for a movie, returns the best YouTube trailer key if found."""
    # include_video_language broadens TMDB's default (English-only) video
    # results to also include untagged videos — without this, movies whose
    # trailer is tagged under a non-English language (very common for the
    # Hindi/South Indian rows this app has) return an empty results list.
    data = _get(f"/movie/{tmdb_movie_id}/videos", params={"include_video_language": "en,null"})
    trailer = _pick_best_trailer(data.get("results", []))

    if not trailer:
        # Still nothing — the trailer is tagged under the movie's own
        # original language (e.g. hi, ta). Look that up and retry once
        # more, explicitly including it this time.
        try:
            original_language = get_movie_details(tmdb_movie_id).get("original_language")
        except Exception:
            original_language = None

        if original_language:
            data = _get(f"/movie/{tmdb_movie_id}/videos", params={
                "include_video_language": f"en,{original_language},null"
            })
            trailer = _pick_best_trailer(data.get("results", []))

    return trailer["key"] if trailer else None