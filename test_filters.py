import sys, os
sys.path.append(r"c:\Project\AutoQuant")
from infra.db_client import get_recent_sold_tickers
from market.crypto_market import get_crypto_candidates

print("Testing get_recent_sold_tickers...")
recent = get_recent_sold_tickers(24)
print(f"Recent sold in 24h: {recent}")

print("\nTesting 7d gain calculation in get_crypto_candidates...")
candidates = get_crypto_candidates()
print(f"Found {len(candidates)} candidates.")
if candidates:
    print("Top 5 candidates:")
    for c in candidates[:5]:
        print(f"  {c['name']} - Score: {c['score']}, 7d gain: {c.get('gain_7d_pct', 0)*100:.2f}%")
