import time
import schedule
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
        return
        
    for trade in active_trades:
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
            
        # 익절/손절 조건 검사
        is_profit = current_price >= target_price
        is_loss = current_price <= stop_loss
        
        if is_profit or is_loss:
            pnl = ((current_price - buy_price) / buy_price) * 100
            reason = "익절 목표가 도달" if is_profit else "안전 손절가 도달"
            
            print(f"[{reason}] {name} (수익률: {pnl:.2f}%)")
            db_client.update_trade_sold(trade_id, current_price, reason)
            
            # DB에 investment_amount와 quantity가 없을 구버전 대비 예외처리
            inv_amt = float(trade.get('investment_amount', 1000000))
            qty = float(trade.get('quantity', inv_amt / buy_price))
            currency = "원" if market == "KR" or market == "CRYPTO" else "$"
            
            msg = telegram_ui.format_sell_notification(
                market_type="코인" if market == "CRYPTO" else "주식",
                symbol=name,
                buy_price=buy_price,
                sell_price=current_price,
                investment_amount=inv_amt,
                quantity=qty,
                reason=reason,
                is_profit=is_profit,
                currency=currency
            )
            
            telegram_ui.send_telegram_message(msg, bot_type="crypto" if market == "CRYPTO" else "stock")

def start_monitor():
    print("====================================")
    print("AutoQuant 2.0 24/7 실시간 엔진 가동 시작")
    print("====================================")
    
    # 시작하자마자 1회 검사
    check_active_trades()
    
    # 1분마다 감시
    schedule.every(1).minutes.do(check_active_trades)
    
    while True:
        schedule.run_pending()
        time.sleep(1)

if __name__ == "__main__":
    start_monitor()
