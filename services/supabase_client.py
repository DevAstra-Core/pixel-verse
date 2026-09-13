# services/supabase_client.py
from supabase import create_client
from config import SUPABASE_URL, SUPABASE_SERVICE_KEY

# Server-side client uses the SERVICE ROLE key — bypasses RLS.
# Flask routes must manually filter by user_id since RLS won't
# protect this connection the way it protects the frontend's client.
supabase = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)