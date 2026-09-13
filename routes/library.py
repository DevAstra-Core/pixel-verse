# routes/library.py
from flask import Blueprint, request, jsonify
from utils.auth import require_auth
from services.supabase_client import supabase
from services.recommendation_engine import invalidate_recommendations_cache

library_bp = Blueprint("library", __name__)


# ---------------- WISHLIST ----------------

@library_bp.route("/wishlist", methods=["GET"])
@require_auth
def get_wishlist(user_id):
    result = supabase.table("wishlist") \
        .select("*") \
        .eq("user_id", user_id) \
        .order("added_at", desc=True) \
        .execute()
    return jsonify(result.data), 200


@library_bp.route("/wishlist", methods=["POST"])
@require_auth
def add_to_wishlist(user_id):
    body = request.get_json(silent=True) or {}
    tmdb_movie_id = body.get("tmdb_movie_id")

    if not tmdb_movie_id:
        return jsonify({"error": "tmdb_movie_id is required"}), 400

    try:
        result = supabase.table("wishlist").insert({
            "user_id": user_id,
            "tmdb_movie_id": tmdb_movie_id,
        }).execute()
        invalidate_recommendations_cache(user_id)
        return jsonify(result.data), 201
    except Exception as e:
        return jsonify({"error": "Already in wishlist or invalid movie id"}), 409


@library_bp.route("/wishlist/<int:tmdb_movie_id>", methods=["DELETE"])
@require_auth
def remove_from_wishlist(user_id, tmdb_movie_id):
    supabase.table("wishlist") \
        .delete() \
        .eq("user_id", user_id) \
        .eq("tmdb_movie_id", tmdb_movie_id) \
        .execute()
    invalidate_recommendations_cache(user_id)
    return jsonify({"success": True}), 200


# ---------------- LIKED MOVIES ----------------

@library_bp.route("/liked", methods=["GET"])
@require_auth
def get_liked(user_id):
    result = supabase.table("liked_movies") \
        .select("*") \
        .eq("user_id", user_id) \
        .order("liked_at", desc=True) \
        .execute()
    return jsonify(result.data), 200


@library_bp.route("/liked", methods=["POST"])
@require_auth
def like_movie(user_id):
    body = request.get_json(silent=True) or {}
    tmdb_movie_id = body.get("tmdb_movie_id")

    if not tmdb_movie_id:
        return jsonify({"error": "tmdb_movie_id is required"}), 400

    try:
        result = supabase.table("liked_movies").insert({
            "user_id": user_id,
            "tmdb_movie_id": tmdb_movie_id,
        }).execute()
        invalidate_recommendations_cache(user_id)
        return jsonify(result.data), 201
    except Exception as e:
        return jsonify({"error": "Already liked or invalid movie id"}), 409


@library_bp.route("/liked/<int:tmdb_movie_id>", methods=["DELETE"])
@require_auth
def unlike_movie(user_id, tmdb_movie_id):
    supabase.table("liked_movies") \
        .delete() \
        .eq("user_id", user_id) \
        .eq("tmdb_movie_id", tmdb_movie_id) \
        .execute()
    invalidate_recommendations_cache(user_id)
    return jsonify({"success": True}), 200


# ---------------- WATCHED / HISTORY ----------------

@library_bp.route("/watched", methods=["GET"])
@require_auth
def get_watched(user_id):
    result = supabase.table("watched_movies") \
        .select("*") \
        .eq("user_id", user_id) \
        .order("watched_at", desc=True) \
        .execute()
    return jsonify(result.data), 200


@library_bp.route("/watched", methods=["POST"])
@require_auth
def log_watched(user_id):
    body = request.get_json(silent=True) or {}
    tmdb_movie_id = body.get("tmdb_movie_id")
    watch_progress = body.get("watch_progress", 0)

    if not tmdb_movie_id:
        return jsonify({"error": "tmdb_movie_id is required"}), 400

    result = supabase.table("watched_movies").upsert({
        "user_id": user_id,
        "tmdb_movie_id": tmdb_movie_id,
        "watch_progress": watch_progress,
    }, on_conflict="user_id,tmdb_movie_id").execute()

    invalidate_recommendations_cache(user_id)
    return jsonify(result.data), 200


@library_bp.route("/watched/<int:tmdb_movie_id>", methods=["DELETE"])
@require_auth
def remove_from_watched(user_id, tmdb_movie_id):
    supabase.table("watched_movies") \
        .delete() \
        .eq("user_id", user_id) \
        .eq("tmdb_movie_id", tmdb_movie_id) \
        .execute()
    invalidate_recommendations_cache(user_id)
    return jsonify({"success": True}), 200