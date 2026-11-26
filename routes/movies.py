from flask import Blueprint, request, jsonify
from services.tmdb_client import (
    get_trending,
    get_movie_details,
    get_movies_by_genre,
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
    get_movie_videos,
)
from utils.auth import get_user_id_from_token, require_auth
from services.preferences import get_adult_content_enabled
from services.homepage_cache import get_or_set_cache, clear_all_homepage_cache
from services.content_moderation import filter_explicit_movies, is_explicit_search_query
from services.recommendation_engine import invalidate_recommendations_cache

movies_bp = Blueprint("movies", __name__)


def _get_adult_pref():
    user_id = get_user_id_from_token()
    return get_adult_content_enabled(user_id)


def _apply_universal_filters(data, adult_pref=None):
    if adult_pref is None:
        adult_pref = _get_adult_pref()

    if isinstance(data.get("results"), list) and not adult_pref:
        data["results"] = filter_explicit_movies(data["results"])

    return data


@movies_bp.route("/filter-cache/reset", methods=["POST"])
@require_auth
def reset_filter_caches(user_id):
    clear_all_homepage_cache()
    invalidate_recommendations_cache(user_id)
    return jsonify({"status": "cleared"}), 200


@movies_bp.route("/trending", methods=["GET"])
def trending():
    time_window = request.args.get("time_window", "week")
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_trending(time_window, include_adult=adult_pref)
        return _apply_universal_filters(data, adult_pref=adult_pref)

    data = get_or_set_cache(f"trending_filtered_{time_window}_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/<int:tmdb_movie_id>", methods=["GET"])
def movie_details(tmdb_movie_id):
    try:
        data = get_movie_details(tmdb_movie_id)
        return jsonify(data), 200
    except Exception:
        return jsonify({"error": "Movie not found"}), 404


@movies_bp.route("/genre/<int:genre_id>", methods=["GET"])
def by_genre(genre_id):
    page = request.args.get("page", 1, type=int)
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_movies_by_genre(genre_id, page, include_adult=adult_pref)
        return _apply_universal_filters(data, adult_pref=adult_pref)

    data = get_or_set_cache(f"genre_filtered_{genre_id}_{page}_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/search", methods=["GET"])
def search():
    query = request.args.get("q", "").strip()
    page = request.args.get("page", 1, type=int)
    if not query:
        return jsonify({"error": "Search query 'q' is required"}), 400

    adult_pref = _get_adult_pref()

    if not adult_pref and is_explicit_search_query(query):
        return jsonify({"results": []}), 200

    data = smart_search(query, page, include_adult=adult_pref)
    return jsonify(_apply_universal_filters(data, adult_pref=adult_pref)), 200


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
        directed_movies = filter_explicit_movies(directed_movies)

    return jsonify({
        "director": person_name,
        "person_id": person_id,
        "movies": directed_movies,
    }), 200


@movies_bp.route("/genres", methods=["GET"])
def genres():
    return jsonify(get_genre_list()), 200


@movies_bp.route("/<int:tmdb_movie_id>/similar", methods=["GET"])
def similar(tmdb_movie_id):
    try:
        adult_pref = _get_adult_pref()
        data = get_similar_movies(tmdb_movie_id)
        return jsonify(_apply_universal_filters(data, adult_pref=adult_pref)), 200
    except Exception as e:
        print("SIMILAR MOVIES ERROR:", e)
        return jsonify({"results": []}), 200


@movies_bp.route("/keyword/<string:keyword_query>", methods=["GET"])
def by_keyword(keyword_query):
    try:
        adult_pref = _get_adult_pref()
        if not adult_pref and is_explicit_search_query(keyword_query):
            return jsonify({"results": []}), 200

        movies = get_movies_by_keyword_search(keyword_query)
        if not adult_pref:
            movies = filter_explicit_movies(movies)

        return jsonify({"results": movies}), 200
    except Exception as e:
        print("KEYWORD SEARCH ERROR:", e)
        return jsonify({"results": []}), 200


@movies_bp.route("/marvel", methods=["GET"])
def marvel_movies():
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_movies_by_company(420, include_adult=adult_pref)
        return _apply_universal_filters(data, adult_pref=adult_pref)

    data = get_or_set_cache(f"company_filtered_420_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/company/<int:company_id>", methods=["GET"])
def by_company(company_id):
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_movies_by_company(company_id, include_adult=adult_pref)
        return _apply_universal_filters(data, adult_pref=adult_pref)

    data = get_or_set_cache(f"company_filtered_{company_id}_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/year/<int:year>", methods=["GET"])
def by_year(year):
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_movies_by_year(year, include_adult=adult_pref)
        return _apply_universal_filters(data, adult_pref=adult_pref)

    data = get_or_set_cache(f"year_filtered_{year}_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/people/director-profile", methods=["GET"])
def director_profile():
    name = request.args.get("name")
    if not name:
        return jsonify({"error": "name is required"}), 400
    return jsonify(get_director_profile(name) or {}), 200


@movies_bp.route("/now-playing", methods=["GET"])
def now_playing():
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_now_playing(include_adult=adult_pref)
        return _apply_universal_filters(data, adult_pref=adult_pref)

    data = get_or_set_cache(f"now_playing_filtered_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/hindi-popular", methods=["GET"])
def hindi_popular_movies():
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_movies_by_language("hi", apply_tone_filter=False)
        return _apply_universal_filters(data, adult_pref=adult_pref)

    data = get_or_set_cache(f"hindi_popular_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/hindi-thriller", methods=["GET"])
def hindi_thriller_movies():
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_movies_by_language("hi", genre_id=53, apply_tone_filter=False)
        return _apply_universal_filters(data, adult_pref=adult_pref)

    data = get_or_set_cache(f"hindi_thriller_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/south-indian", methods=["GET"])
def south_indian_movies():
    adult_pref = _get_adult_pref()

    def fetch_and_filter():
        data = get_south_indian_movies(apply_tone_filter=False)
        return _apply_universal_filters(data, adult_pref=adult_pref)

    data = get_or_set_cache(f"south_indian_movies_{adult_pref}", fetch_and_filter)
    return jsonify(data), 200


@movies_bp.route("/<int:tmdb_movie_id>/trailer", methods=["GET"])
def movie_trailer(tmdb_movie_id):
    try:
        youtube_key = get_movie_videos(tmdb_movie_id)
        return jsonify({"youtube_key": youtube_key}), 200
    except Exception as e:
        print("TRAILER FETCH ERROR:", e)
        return jsonify({"youtube_key": None}), 200