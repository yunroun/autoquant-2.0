import time
from datetime import datetime
import db_client
import crypto_market
import stock_market
import telegram_ui
import config

def check_active_trades():
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 실시간 익절/손절 감시 중...")
    active_trades = db_client.get_active_trades()
    
    if not active_trades:
        print("감시할 액티브 포지션이 없습니다.")
        return
        
    import json
    import os
    paused_tickers = []
    if os.path.exists("bot_settings.json"):
        try:
            with open("bot_settings.json", "r", encoding="utf-8") as f:
                settings = json.load(f)
                paused_tickers = settings.get("paused_tickers", [])
        except:
            pass

    for trade in active_trades:
        ticker = trade['ticker']
        if ticker in paused_tickers:
            print(f"[{ticker}] 일시정지 상태이므로 감시를 건너뜁니다.")
            continue
            
        market = trade['market']
        ticker = trade['ticker']
        buy_price = float(trade['buy_price'])
        target_price = float(trade['target_price'])
        stop_loss = float(trade['stop_loss'])
        name = trade['name']
        trade_id = trade['id']
        
        current_price = 0
        if market == "CRYPTO":
            current_price = crypto_market.get_current_crypto_price(ticker)
        else:
            current_price = stock_market.get_current_stock_price(ticker)
                
        if current_price == 0:
            continue
            
        # 대시보드 실시간 반영을 위해 DB에 현재가 기록
        db_client.update_active_trade_current_price(trade_id, current_price)
            
        pnl = ((current_price - buy_price) / buy_price) * 100
        currency = "원" if market == "KR" or market == "CRYPTO" else "$"
        
        # 1차 익절(50%) 조건: 현재가가 타겟가 도달 + 아직 분할매도를 안 한 상태
        # (간단한 구분을 위해 타겟가가 매수가 대비 10% 미만 차이일 때 1차 익절로 간주)
        is_first_profit = (current_price >= target_price) and (target_price < buy_price * 1.1)
        
        # 2차(전량) 익절 조건: 이미 1차 익절을 해서 타겟가가 많이 높아진 상태에서 도달
        is_final_profit = (current_price >= target_price) and not is_first_profit
        
        is_loss = current_price <= stop_loss
        
        inv_amt = float(trade.get('investment_amount', 1000000))
        qty = float(trade.get('quantity', inv_amt / buy_price))
        
        if is_first_profit:
            reason = "1차 목표가 도달 (50% 분할 익절)"
            print(f"[{reason}] {name} (수익률: {pnl:.2f}%)")
            
            # 50% 매도 처리
            db_client.update_trade_partial_sell(trade, current_price, reason, sold_ratio=0.5)
            
            # 남은 50% 물량에 대해 목표가(Target) 상향, 손절가(Stop)를 본전(Buy Price)으로 올려 트레일링 스탑 적용
            new_target = current_price + (current_price - buy_price) * 1.5  # 목표가를 더 높임
            new_stop_loss = buy_price  # 손절가를 본전으로 올려서 최소 무손실 보장
            db_client.update_trade_add_position(trade_id, qty * 0.5, inv_amt * 0.5, buy_price, new_target, new_stop_loss)
            
            msg = telegram_ui.format_sell_notification(
                market_type="코인" if market == "CRYPTO" else "주식",
                symbol=name, buy_price=buy_price, sell_price=current_price,
                investment_amount=inv_amt * 0.5, quantity=qty * 0.5,
                reason=reason + f"\n➡️ 남은 절반은 손절가를 본전({buy_price:,.0f})으로 올리고 홀딩합니다!",
                is_profit=True, currency=currency
            )
            telegram_ui.send_telegram_message(msg, bot_type="crypto" if market == "CRYPTO" else "stock")
            
        elif is_final_profit or is_loss:
            reason = "최종 목표가 도달 (전량 익절)" if is_final_profit else "안전 손절가 도달 (전량 손절)"
            print(f"[{reason}] {name} (수익률: {pnl:.2f}%)")
            
            # 전량 매도
            db_client.update_trade_sold(trade_id, current_price, reason)
            
            msg = telegram_ui.format_sell_notification(
                market_type="코인" if market == "CRYPTO" else "주식",
                symbol=name, buy_price=buy_price, sell_price=current_price,
                investment_amount=inv_amt, quantity=qty,
                reason=reason, is_profit=pnl>0, currency=currency
            )
            telegram_ui.send_telegram_message(msg, bot_type="crypto" if market == "CRYPTO" else "stock")

def start_monitor():
    import time
    while True:
        try:
            check_active_trades()
        except Exception as e:
            print(f"Error in monitor: {e}")
        time.sleep(300) # 5분마다 실행

if __name__ == "__main__":
    print("====================================")
    print("AutoQuant 2.0 클라우드 매도 감시 봇 실행")
    print("====================================")
    check_active_trades()

