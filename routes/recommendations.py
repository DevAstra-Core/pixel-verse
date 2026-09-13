# routes/recommendations.py
from flask import Blueprint, jsonify
from utils.auth import require_auth
from services.recommendation_engine import get_recommendations_for_user, get_user_genre_scores

recommendations_bp = Blueprint("recommendations", __name__)


@recommendations_bp.route("/for-you", methods=["GET"])
@require_auth
def for_you(user_id):
    try:
        results = get_recommendations_for_user(user_id)
        return jsonify({"results": results}), 200
    except Exception as e:
        print("RECOMMENDATION ENGINE ERROR:", e)
        return jsonify({"results": []}), 200


@recommendations_bp.route("/genre-scores", methods=["GET"])
@require_auth
def genre_scores(user_id):
    try:
        scores = get_user_genre_scores(user_id)
        return jsonify({"scores": scores}), 200
    except Exception as e:
        print("GENRE SCORES ERROR:", e)
        return jsonify({"scores": {}}), 200