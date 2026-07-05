import time
from datetime import datetime
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from infra import db_client
from market import crypto_market
from market import stock_market
from infra import telegram_ui
import config

def check_active_trades():
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 실시간 익절/손절 감시 중...")
    active_trades = db_client.get_active_trades()
    
    if not active_trades:
        print("감시할 액티브 포지션이 없습니다.")
        return
        
    settings = db_client.get_bot_settings()
    paused_tickers = settings.get("paused_tickers", [])
    
    # 원격 긴급 매도(pending_sell)는 start_monitor에서 5초마다 별도로 감시합니다.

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
        already_partial_sold = trade.get('partial_sold', False)
        is_first_profit = (current_price >= target_price) and not already_partial_sold
        
        # 2차(전량) 익절 조건: 이미 1차 익절을 해서 분할매도 완료된 상태에서 타겟가 재도달
        is_final_profit = (current_price >= target_price) and already_partial_sold
        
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

def check_pending_sells():
    pending_sells = db_client.get_pending_sells()
    for trade in pending_sells:
        ticker = trade['ticker']
        market = trade['market']
        name = trade.get('name', ticker)
        buy_price = float(trade.get('buy_price', 0))
        inv_amt = float(trade.get('investment_amount', 0))
        qty = float(trade.get('quantity', 0))
        print(f"[{ticker}] 긴급 매도 명령 수신! 즉시 시장가 매도 진행...")
        current_price = crypto_market.get_current_crypto_price(ticker) if market == "CRYPTO" else stock_market.get_current_stock_price(ticker)
        if current_price == 0:
            current_price = buy_price
        db_client.update_trade_sold(trade['id'], current_price, "긴급 사용자 원격 매도 (Panic Sell)")
        
        # 긴급 매도 결과 텔레그램 알림
        currency = "원" if market in ("KR", "CRYPTO") else "$"
        pnl = ((current_price - buy_price) / buy_price) * 100 if buy_price > 0 else 0
        msg = telegram_ui.format_sell_notification(
            market_type="코인" if market == "CRYPTO" else "주식",
            symbol=name, buy_price=buy_price, sell_price=current_price,
            investment_amount=inv_amt, quantity=qty,
            reason="긴급 사용자 원격 매도 (Panic Sell)",
            is_profit=pnl > 0, currency=currency
        )
        telegram_ui.send_telegram_message(msg, bot_type="crypto" if market == "CRYPTO" else "stock")

def start_monitor():
    last_active_check = 0
    while True:
        try:
            # 5초마다 긴급 매도 명령 감시
            check_pending_sells()
            
            # 1분(60초)마다 일반 익절/손절 감시 및 현재가 갱신
            now = time.time()
            if now - last_active_check >= 60:
                check_active_trades()
                last_active_check = now
        except Exception as e:
            print(f"Error in monitor: {e}")
        time.sleep(5) # 5초마다 루프 실행

if __name__ == "__main__":
    print("====================================")
    print("AutoQuant 2.0 클라우드 매도 감시 봇 실행")
    print("====================================")
    start_monitor()

