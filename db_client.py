import config
from supabase import create_client, Client
import json
import os
from datetime import datetime, timezone, timedelta

KST = timezone(timedelta(hours=9))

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
        "buy_time": datetime.now(timezone.utc).isoformat()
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

def get_sold_trades(limit=10):
    supabase = get_supabase()
    if supabase:
        response = supabase.table("trades").select("*").eq("status", "sold").order("sell_time", desc=True).limit(limit).execute()
        return response.data
    else:
        mock = _load_mock()
        sold = [t for t in mock if t["status"] == "sold"]
        sold.sort(key=lambda x: x.get("sell_time", ""), reverse=True)
        return sold[:limit]

def update_trade_sold(trade_id, sell_price, reason):
    supabase = get_supabase()
    now = datetime.now(timezone.utc).isoformat()
    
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

def update_trade_add_position(trade_id, new_quantity, new_investment, new_buy_price, new_target, new_stop_loss):
    """
    물타기(추가 매수) 후 평단가 및 목표가/손절가를 재계산하여 기존 액티브 데이터 덮어쓰기
    """
    supabase = get_supabase()
    update_data = {
        "quantity": new_quantity,
        "investment_amount": new_investment,
        "buy_price": new_buy_price,
        "target_price": new_target,
        "stop_loss": new_stop_loss
    }
    if supabase:
        supabase.table("trades").update(update_data).eq("id", trade_id).execute()
    else:
        mock = _load_mock()
        for t in mock:
            if t["id"] == trade_id:
                t.update(update_data)
        _save_mock(mock)

def update_trade_partial_sell(active_trade, sell_price, reason, sold_ratio=0.5):
    """
    분할 매도: 기존 액티브 데이터의 수량과 금액을 깎고,
    팔린 만큼의 수량/금액을 가진 새로운 'sold' 데이터를 생성하여 기록함.
    """
    supabase = get_supabase()
    now = datetime.now(timezone.utc).isoformat()
    
    old_qty = float(active_trade.get('quantity', 0))
    old_inv = float(active_trade.get('investment_amount', 0))
    
    sold_qty = old_qty * sold_ratio
    sold_inv = old_inv * sold_ratio
    
    remain_qty = old_qty - sold_qty
    remain_inv = old_inv - sold_inv
    
    if supabase:
        # 1. 기존 액티브 데이터 수량 감소
        supabase.table("trades").update({
            "quantity": remain_qty,
            "investment_amount": remain_inv,
        }).eq("id", active_trade['id']).execute()
        
        # 2. 매도 완료된 데이터 새로 삽입 (기록용)
        sold_data = {
            "market": active_trade["market"],
            "ticker": active_trade["ticker"],
            "name": active_trade["name"],
            "buy_price": active_trade["buy_price"],
            "target_price": active_trade["target_price"],
            "stop_loss": active_trade["stop_loss"],
            "investment_amount": sold_inv,
            "quantity": sold_qty,
            "status": "sold",
            "buy_time": active_trade["buy_time"],
            "sell_price": sell_price,
            "sell_time": now,
            "sell_reason": reason
        }
        supabase.table("trades").insert(sold_data).execute()
    else:
        pass # mock logic omitted

def get_pending_sells():
    supabase = get_supabase()
    if supabase:
        response = supabase.table("trades").select("*").eq("status", "pending_sell").execute()
        return response.data
    return []

def get_bot_settings():
    supabase = get_supabase()
    if supabase:
        response = supabase.table("bot_settings").select("*").eq("id", 1).execute()
        if response.data:
            return response.data[0]
    return {"global_pause": False, "paused_tickers": []}

def insert_ai_log(ticker, reasoning, score=None, decision="AI_ANALYSIS"):
    supabase = get_supabase()
    if supabase:
        supabase.table("ai_logs").insert({
            "ticker": ticker,
            "message": reasoning,
            "reasoning": reasoning,
            "decision": decision,
            "score": score,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }).execute()

def update_active_trade_current_price(trade_id, current_price):
    supabase = get_supabase()
    if supabase:
        supabase.table("trades").update({
            "current_price": current_price
        }).eq("id", trade_id).execute()

