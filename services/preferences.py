# services/preferences.py
from services.supabase_client import supabase


def get_adult_content_enabled(user_id):
    try:
        result = supabase.table("profiles").select("adult_content_enabled").eq("id", user_id).maybe_single().execute()
        if result and result.data:
            return result.data.get("adult_content_enabled", False)
    except Exception as e:
        print(f"SUPABASE READ ERROR FALLBACK: {e}")
        return False  # Default fallback so the API endpoint doesn't crash with 500
    return False

