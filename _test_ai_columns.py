"""Check if ai_logs table exists and create if needed"""
import db_client

supabase = db_client.get_supabase()

# Try to query ai_logs
try:
    result = supabase.table("ai_logs").select("*").limit(1).execute()
    print(f"ai_logs table exists! Rows: {len(result.data)}")
    if result.data:
        print(f"Sample columns: {list(result.data[0].keys())}")
except Exception as e:
    print(f"ai_logs table error: {e}")
    print()
    print("Please run this SQL in Supabase SQL Editor (https://supabase.com/dashboard/project/pvoloirmemhmngzavvwf/sql/new):")
    print()
    print("""
CREATE TABLE IF NOT EXISTS ai_logs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    timestamp TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    ticker TEXT NOT NULL,
    message TEXT,
    reasoning TEXT,
    decision TEXT DEFAULT 'AI_ANALYSIS',
    score INTEGER
);

ALTER PUBLICATION supabase_realtime ADD TABLE ai_logs;
""")
