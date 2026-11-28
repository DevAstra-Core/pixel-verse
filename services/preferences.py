# services/preferences.py
from services.supabase_client import supabase


def get_adult_content_enabled(user_id):
    """True only when the user has explicitly allowed adult content.
    A missing row, a NULL column or any read error all mean False (filter ON)."""
    try:
        result = supabase.table("profiles").select("adult_content_enabled").eq("id", user_id).maybe_single().execute()
        if result and result.data:
            return bool(result.data.get("adult_content_enabled"))
    except Exception as e:
        print(f"SUPABASE READ ERROR FALLBACK: {e}")
    return False