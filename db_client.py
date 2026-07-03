import config
from supabase import create_client, Client
import json
import os
from datetime import datetime

# 로컬 임시 폴더 (키가 없을 때 모의 테스트용)
MOCK_FILE = "history_mock.json"

def get_supabase() -> Client:
    if config.SUPABASE_URL and config.SUPABASE_KEY:
        return create_client(config.SUPABASE_URL, config.SUPABASE_KEY)
    return None

def _load_mock():
    if not os.path.exists(MOCK_FILE):
        return []
    with open(MOCK_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)

def _save_mock(data):
    with open(MOCK_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

def insert_trade(market, ticker, name, buy_price, target_price, stop_loss, investment_amount, quantity):
    supabase = get_supabase()
    trade_data = {
        "market": market,
        "ticker": ticker,
        "name": name,
        "buy_price": buy_price,
        "target_price": target_price,
        "stop_loss": stop_loss,
        "investment_amount": investment_amount,
        "quantity": quantity,
        "status": "active",
        "buy_time": datetime.now().isoformat()
    }
    
    if supabase:
        supabase.table("trades").insert(trade_data).execute()
    else:
        # 모의 동작 (키가 없을 때)
        mock = _load_mock()
        trade_data["id"] = len(mock) + 1
        mock.append(trade_data)
        _save_mock(mock)

def get_active_trades():
    supabase = get_supabase()
    if supabase:
        response = supabase.table("trades").select("*").eq("status", "active").execute()
        return response.data
    else:
        mock = _load_mock()
        return [t for t in mock if t["status"] == "active"]

def update_trade_sold(trade_id, sell_price, reason):
    supabase = get_supabase()
    now = datetime.now().isoformat()
    
    if supabase:
        supabase.table("trades").update({
            "status": "sold",
            "sell_price": sell_price,
            "sell_time": now,
            "sell_reason": reason
        }).eq("id", trade_id).execute()
    else:
        mock = _load_mock()
        for t in mock:
            if t["id"] == trade_id:
                t["status"] = "sold"
                t["sell_price"] = sell_price
                t["sell_time"] = now
                t["sell_reason"] = reason
        _save_mock(mock)
