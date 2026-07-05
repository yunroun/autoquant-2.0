import sys
import os
sys.path.append(os.path.abspath(os.path.dirname(__file__)))
from infra.db_client import get_supabase

supabase = get_supabase()
try:
    supabase.table("trades").delete().neq("id", -1).execute()
    try:
        supabase.table("training_logs").delete().neq("id", -1).execute()
    except: pass
    print("DB Cleared Successfully.")
except Exception as e:
    print(f"Error clearing DB: {e}")
