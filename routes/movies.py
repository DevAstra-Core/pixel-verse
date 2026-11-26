# routes/movies.py
from flask import Blueprint, request, jsonify
from services.tmdb_client import (
    get_trending,
    get_movie_details,
    get_movies_by_genre,
    search_movies,
    get_movies_by_director,
    search_person,
    get_genre_list,
    get_similar_movies,
    get_movies_by_keyword_search,
    get_movies_by_company,
    get_movies_by_year,
    get_director_profile,
    get_now_playing,
    get_movies_by_language,
    get_south_indian_movies,
    smart_search,
    _contains_explicit_markers,
    get_movie_videos, 
)
from utils.auth import get_user_id_from_token
from services.preferences import get_adult_content_enabled
from services.homepage_cache import get_or_set_cache


movies_bp = Blueprint("movies", __name__)


def _get_adult_pref():
    user_id = get_user_id_from_token()
    return get_adult_content_enabled(user_id)


def _apply_universal_filters(data):
    """
    If adult content is ENABLED (button ON):
        Do not filter out adult/explicit movies.
    If adult content is DISABLED (button OFF):
        Run the cheap keyword/marker heuristics only — no Groq call here.
        Groq's slower, rate-limited classifier is scoped to exactly ONE
        carousel (Top Picks / Trending-Now fallback, see recommendations.py)
        instead of running once per carousel on every homepage load.
    """
    if isinstance(data.get("results"), list):
        adult_pref = _get_adult_pref()

        # ONLY filter when adult content is OFF
        if not adult_pref:
            data["results"] = [
                m for m in data["results"]
                if not m.get("adult") and not _contains_explicit_markers(m)
            ]

    return data

    return data


@movies_bp.route("/trending", methods=["GET"])
def trending():
    time_window = request.args.get("time_window", "week")
    data = get_trending(time_window, include_adult=_get_adult_pref())
    return jsonify(_apply_universal_filters(data)), 200


@movies_bp.route("/<int:tmdb_movie_id>", methods=["GET"])
def movie_details(tmdb_movie_id):
    try:
        data = get_movie_details(tmdb_movie_id)
        return jsonify(data), 200
    except Exception as e:
        return jsonify({"error": "Movie not found"}), 404


@movies_bp.route("/genre/<int:genre_id>", methods=["GET"])
def by_genre(genre_id):
    page = request.args.get("page", 1, type=int)
    data = get_movies_by_genre(genre_id, page, include_adult=_get_adult_pref())
    return jsonify(_apply_universal_filters(data)), 200


@movies_bp.route("/search", methods=["GET"])
def search():
    query = request.args.get("q", "").strip()
    page = request.args.get("page", 1, type=int)
    if not query:
        return jsonify({"error": "Search query 'q' is required"}), 400
    data = smart_search(query, page, include_adult=_get_adult_pref())
    return jsonify(_apply_universal_filters(data)), 200


@movies_bp.route("/director/<string:director_name>", methods=["GET"])
def by_director(director_name):
    people_data = search_person(director_name)
    results = people_data.get("results", [])

    if not results:
        return jsonify({"error": "Director not found"}), 404

    person_id = results[0]["id"]
    person_name = results[0]["name"]

    directed_movies = get_movies_by_director(person_id)

    if not _get_adult_pref():
        directed_movies = [
            m for m in directed_movies
            if not m.get("adult") and not _contains_explicit_markers(m)
        ]

    return jsonify({
        "director": person_name,
        "person_id": person_id,
        "movies": directed_movies
    }), 200


@movies_bp.route("/genres", methods=["GET"])
def genres():
    data = get_genre_list()
    return jsonify(data), 200


@movies_bp.route("/<int:tmdb_movie_id>/similar", methods=["GET"])
def similar(tmdb_movie_id):
    try:
        data = get_similar_movies(tmdb_movie_id)
        return jsonify(_apply_universal_filters(data)), 200
    except Exception as e:
        print("SIMILAR MOVIES ERROR:", e)
        return jsonify({"results": []}), 200


@movies_bp.route("/keyword/<string:keyword_query>", methods=["GET"])
def by_keyword(keyword_query):
    try:
        movies = get_movies_by_keyword_search(keyword_query)

        if not _get_adult_pref():
            movies = [
                m for m in movies
                if not m.get("adult") and not _contains_explicit_markers(m)
            ]

        return jsonify({"results": movies}), 200
    except Exception as e:
        print("KEYWORD SEARCH ERROR:", e)
        return jsonify({"results": []}), 200


@movies_bp.route("/marvel", methods=["GET"])
def marvel_movies():
    data = get_movies_by_company(420, include_adult=_get_adult_pref())
    return jsonify(_apply_universal_filters(data)), 200


@movies_bp.route("/company/<int:company_id>", methods=["GET"])
def by_company(company_id):
    data = get_movies_by_company(company_id, include_adult=_get_adult_pref())
    return jsonify(_apply_universal_filters(data)), 200


@movies_bp.route("/year/<int:year>", methods=["GET"])
def by_year(year):
    data = get_movies_by_year(year, include_adult=_get_adult_pref())
    return jsonify(_apply_universal_filters(data)), 200


@movies_bp.route("/people/director-profile", methods=["GET"])
def director_profile():
    name = request.args.get("name")
    if not name:
        return jsonify({"error": "name is required"}), 400
    person = get_director_profile(name)
    return jsonify(person or {}), 200


@movies_bp.route("/now-playing", methods=["GET"])
def now_playing():
    data = get_now_playing(include_adult=_get_adult_pref())
    return jsonify(_apply_universal_filters(data)), 200


@movies_bp.route("/hindi-popular", methods=["GET"])
def hindi_popular_movies():
    adult_pref = _get_adult_pref()

    # Cache the FULLY FILTERED result (post content-moderation), not just
    # the raw TMDB response. The Groq adult-content check is the slow part
    # of this row — caching only the TMDB fetch would still re-run that
    # check on every request. This way it only runs once per 3hr window.
    def fetch_and_filter():
        data = get_movies_by_language("hi", apply_tone_filter=False)
        return _apply_universal_filters(data)

    data = get_or_set_cache(f"hindi_popular_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/hindi-thriller", methods=["GET"])
def hindi_thriller_movies():
    adult_pref = _get_adult_pref()

    # Hindi language + Thriller genre (id 53) combined via TMDB discover
    def fetch_and_filter():
        data = get_movies_by_language("hi", genre_id=53, apply_tone_filter=False)
        return _apply_universal_filters(data)

    data = get_or_set_cache(f"hindi_thriller_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/south-indian", methods=["GET"])
def south_indian_movies():
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_south_indian_movies(apply_tone_filter=False)
        return _apply_universal_filters(data)

    data = get_or_set_cache(f"south_indian_movies_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200






from services.tmdb_client import get_movie_videos  # add to your existing import line

@movies_bp.route("/<int:tmdb_movie_id>/trailer", methods=["GET"])
def movie_trailer(tmdb_movie_id):
    try:
        youtube_key = get_movie_videos(tmdb_movie_id)
        return jsonify({"youtube_key": youtube_key}), 200
    except Exception as e:
        print("TRAILER FETCH ERROR:", e)
        return jsonify({"youtube_key": None}), 200