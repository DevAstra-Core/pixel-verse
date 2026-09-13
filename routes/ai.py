# routes/ai.py
from flask import Blueprint, jsonify
from services.tmdb_client import get_movie_details
from services.groq_client import enrich_movie
from services.supabase_client import supabase

ai_bp = Blueprint("ai", __name__)


@ai_bp.route("/movie/<int:tmdb_movie_id>", methods=["GET"])
def get_enriched_movie(tmdb_movie_id):
    cached = supabase.table("movies_cache") \
        .select("*") \
        .eq("tmdb_movie_id", tmdb_movie_id) \
        .maybe_single() \
        .execute()

    if cached and cached.data:
        return jsonify(cached.data), 200

    try:
        tmdb_data = get_movie_details(tmdb_movie_id)
    except Exception as e:
        print("TMDB FETCH ERROR:", e)
        return jsonify({"error": "Movie not found"}), 404

    title = tmdb_data.get("title", "")
    overview = tmdb_data.get("overview", "")
    genres = [g["name"] for g in tmdb_data.get("genres", [])]
    release_date = tmdb_data.get("release_date", "")
    is_adult = tmdb_data.get("adult", False)

    director = next(
        (c["name"] for c in tmdb_data.get("credits", {}).get("crew", [])
         if c.get("job") == "Director"),
        None
    )

    try:
        enrichment = enrich_movie(title, overview, genres, release_date, is_adult)
    except Exception as e:
        print("GROQ ENRICHMENT ERROR:", e)
        return jsonify({
            "tmdb_movie_id": tmdb_movie_id,
            "title": title,
            "release_year": release_date[:4] if release_date else None,
            "director": director,
            "poster_url": tmdb_data.get("poster_path"),
            "genres": genres,
            "ai_summary": overview,
            "ai_keywords": [],
            "audience_type": None,
            "enrichment_failed": True,
        }), 200

    cache_row = {
        "tmdb_movie_id": tmdb_movie_id,
        "title": title,
        "release_year": int(release_date[:4]) if release_date else None,
        "director": director,
        "poster_url": tmdb_data.get("poster_path"),
        "genres": genres,
        "ai_summary": enrichment.get("summary"),
        "ai_keywords": enrichment.get("keywords", []),
        "audience_type": enrichment.get("audience_type"),
    }

    supabase.table("movies_cache").insert(cache_row).execute()

    return jsonify(cache_row), 200