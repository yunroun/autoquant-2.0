import sys
import os
import itertools
import json
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from infra import db_client
from backtesting.data_loader import fetch_crypto_history, fetch_stock_history
from backtesting.backtest_engine import BacktestEngine

def run_grid_search(market_type, ticker):
    print(f"[{market_type}] Starting Grid Search for {ticker}...")
    
    if market_type == "CRYPTO":
        df = fetch_crypto_history(ticker, count=200)
    elif market_type == "KR":
        df = fetch_stock_history(ticker, is_korea=True, period="1y")
    elif market_type == "US":
        df = fetch_stock_history(ticker, is_korea=False, period="1y")
    else:
        return None
        
    if df is None or len(df) < 100:
        print("Not enough data for backtesting.")
        return None
        
    engine = BacktestEngine(df)
    
    # 파라미터 그리드 정의 (테스트 속도를 위해 범위를 작게)
    param_grid = {
        'ema_fast': [10, 20],
        'ema_mid': [50, 60],
        'ema_slow': [120],
        'rsi_period': [14],
        'rsi_oversold': [30, 35],
        'rsi_overbought': [65, 70],
        'buy_score_threshold': [6, 8],
        'sl_atr_mult': [1.5, 2.0],
        'tp_atr_mult': [2.0, 3.0]
    }
    
    keys = param_grid.keys()
    combinations = itertools.product(*param_grid.values())
    
    best_summary = None
    best_return = -999
    
    for combo in combinations:
        params = dict(zip(keys, combo))
        summary = engine.run(params)
        
        if summary['total_trades'] > 0 and summary['total_return'] > best_return:
            best_return = summary['total_return']
            best_summary = summary
            
    if best_summary:
        print(f"[{market_type}] Best Return: {best_summary['total_return']:.2f}%, Win Rate: {best_summary['win_rate']:.2f}%")
        # Supabase에 저장
        try:
            supabase = db_client.get_supabase()
            if supabase:
                supabase.table("backtest_results").insert({
                    "market_type": market_type,
                    "strategy_name": "GridSearch_Technical",
                    "params": best_summary['params'],
                    "total_return": best_summary['total_return'],
                    "win_rate": best_summary['win_rate'],
                    "max_drawdown": best_summary['max_drawdown'],
                    "sharpe_ratio": 0,
                    "total_trades": best_summary['total_trades'],
                    "is_best": True
                }).execute()
        except Exception as e:
            print(f"Failed to save to Supabase: {e}")
            
    return best_summary

if __name__ == "__main__":
    run_grid_search("CRYPTO", "BTC")
