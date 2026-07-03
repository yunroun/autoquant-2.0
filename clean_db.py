import db_client

def clean_duplicates():
    print("Fetching active trades...")
    trades = db_client.get_active_trades()
    
    seen_tickers = {}
    duplicates = []
    
    # Sort by buy_time so we keep the oldest or newest? 
    # We will keep the oldest (first one) and delete subsequent ones.
    trades.sort(key=lambda x: x['buy_time'])
    
    for t in trades:
        ticker = t['ticker']
        if ticker in seen_tickers:
            duplicates.append(t)
        else:
            seen_tickers[ticker] = t
            
    print(f"Found {len(duplicates)} duplicate trades.")
    
    supabase = db_client.get_supabase()
    if not supabase:
        print("No Supabase connection.")
        return
        
    for d in duplicates:
        print(f"Deleting duplicate trade ID {d['id']} for {d['ticker']}...")
        supabase.table("trades").delete().eq("id", d['id']).execute()
        
    print("Database cleaning complete!")

if __name__ == "__main__":
    clean_duplicates()
