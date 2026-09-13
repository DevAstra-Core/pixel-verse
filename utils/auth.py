# utils/auth.py
from functools import wraps
from flask import request, jsonify
from services.supabase_client import supabase

def get_user_id_from_token():
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None

    token = auth_header.split(" ", 1)[1]

    try:
        response = supabase.auth.get_user(token)
        if response and response.user:
            return response.user.id
        return None
    except Exception:
        return None


def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        user_id = get_user_id_from_token()
        if not user_id:
            return jsonify({"error": "Unauthorized"}), 401
        return f(user_id, *args, **kwargs)
    return decorated