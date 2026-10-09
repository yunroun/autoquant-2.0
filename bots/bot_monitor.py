import time
from datetime import datetime
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from infra import db_client
from market import crypto_market
from market import stock_market
from infra import telegram_ui
# [뉴스 비활성화] 자동 손절/트레일링이 리스크 관리를 대체하므로 뉴스 크롤링 중단
# from ai.ai_engine import evaluate_breaking_news
# from ai.news_fetcher import get_latest_news
import config
import threading
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait

# last_seen_headlines = {}  # [뉴스 비활성화]

# 하트비트 파일: health_checker.py 와 동일한 프로젝트 루트 절대경로
HEARTBEAT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".monitor_heartbeat")

ACTIVE_CHECK_INTERVAL = 15      # 익절/손절 감시 주기(초) - 기존 60초에서 단축
PRICE_FETCH_TIMEOUT = 15        # 한 사이클 내 주식 시세 병렬 조회 최대 대기(초)
HEARTBEAT_INTERVAL = 5          # 하트비트 스레드 갱신 주기(초)
LOOP_STALL_LIMIT = 300          # 메인 루프가 이 시간 이상 진행 없으면 하트비트 중단(진짜 행 감지)

_last_progress = time.time()    # 메인 감시 루프의 마지막 진행 시각


def _touch_progress():
    global _last_progress
    _last_progress = time.time()


def _write_heartbeat():
    try:
        with open(HEARTBEAT_FILE, "w") as f:
            f.write(str(time.time()))
    except Exception:
        pass


def _heartbeat_thread():
    """경량 하트비트 스레드. 메인 루프가 LOOP_STALL_LIMIT 이상 멈추면 갱신을 중단해
    헬스체커가 실제 감시 정지를 감지할 수 있게 한다(일시적 지연 오탐만 방지)."""
    while True:
        if time.time() - _last_progress < LOOP_STALL_LIMIT:
            _write_heartbeat()
        time.sleep(HEARTBEAT_INTERVAL)


def _prefetch_prices(active_trades):
    """활성 포지션 시세를 한 번에 조회: 코인은 일괄 호출, 주식은 병렬+타임아웃."""
    prices = {}
    crypto_tickers = [t['ticker'] for t in active_trades if t['market'] == "CRYPTO"]
    if crypto_tickers:
        try:
            prices.update(crypto_market.get_current_crypto_prices(crypto_tickers))
        except Exception as e:
            print(f"[Prefetch] 코인 일괄 시세 실패: {e}")

    stock_tickers = list({t['ticker'] for t in active_trades if t['market'] != "CRYPTO"})
    if stock_tickers:
        ex = ThreadPoolExecutor(max_workers=min(8, len(stock_tickers)))
        futs = {ex.submit(stock_market.get_current_stock_price, tk): tk for tk in stock_tickers}
        done, not_done = futures_wait(futs, timeout=PRICE_FETCH_TIMEOUT)
        for f in done:
            try:
                prices[futs[f]] = f.result()
            except Exception:
                prices[futs[f]] = 0.0
        for f in not_done:
            print(f"[Prefetch] {futs[f]} 시세 조회 시간 초과 - 이번 사이클 건너뜀")
        ex.shutdown(wait=False)  # 지연 스레드를 기다리지 않음
    return prices

def check_active_trades():
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 실시간 익절/손절 감시 중...")
    active_trades = db_client.get_active_trades()
    
    if not active_trades:
        print("감시할 액티브 포지션이 없습니다.")
        return
        
    settings = db_client.get_bot_settings()
    paused_tickers = settings.get("paused_tickers", [])
    
    # 원격 긴급 매도(pending_sell)는 start_monitor에서 5초마다 별도로 감시합니다.

    prefetched = _prefetch_prices(active_trades)
    _touch_progress()

    for trade in active_trades:
        _touch_progress()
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
        
        current_price = prefetched.get(ticker, 0) or 0
                
        if current_price == 0:
            continue
            
        # 대시보드 실시간 반영을 위해 DB에 현재가 기록
        db_client.update_active_trade_current_price(trade_id, current_price)
            
        pnl = ((current_price - buy_price) / buy_price) * 100
        currency = "원" if market == "KR" or market == "CRYPTO" else "$"
        
        # === 본전 스탑 (Breakeven Stop) ===
        # 수익률이 7% 이상 도달했을 때 손절가가 매수가 미만이라면 매수가로 상향
        if pnl >= 7.0 and stop_loss < buy_price:
            db_client.update_trade_stop_loss(trade_id, buy_price)
            stop_loss = buy_price
            print(f"[Breakeven Stop] {name} 수익률 {pnl:.2f}% 도달 → 손절가를 본전({buy_price:,.0f})으로 상향하여 무손실 보장")

        # 1차 익절(30%) 조건: 현재가가 타겟가 도달 + 아직 분할매도를 안 한 상태
        already_partial_sold = trade.get('partial_sold', False)
        is_first_profit = (current_price >= target_price) and not already_partial_sold
        
        # 2차(전량) 익절 조건: 이미 1차 익절을 해서 분할매도 완료된 상태에서 타겟가 재도달
        is_final_profit = (current_price >= target_price) and already_partial_sold
        
        is_loss = current_price <= stop_loss
        
        inv_amt = float(trade.get('investment_amount', 1000000))
        qty = float(trade.get('quantity', inv_amt / buy_price))
        
        # === 조기 중간 익절 (Early Take-Profit) ===
        # +9% 도달 시 보유 수량의 25% 선제 익절. 잔여 75% 의 손절선은 본전(진입가) 이상으로 고정하고,
        # 기존 ATR 목표가는 '2차 목표가'로 유지(partial_sold=True 이므로 재도달 시 전량 익절, 트레일링 -10% 적용).
        # 단, 이미 목표가에 도달했거나(1차 익절 로직 우선) 손절 조건이면 건너뜀.
        early_tp_pct = getattr(config, 'EARLY_TP_PCT', 9.0)
        early_tp_ratio = getattr(config, 'EARLY_TP_RATIO', 0.25)
        if (pnl >= early_tp_pct and not already_partial_sold
                and current_price < target_price and not is_loss):
            reason = f"조기 중간 익절 (+{early_tp_pct:.0f}% 도달, {int(early_tp_ratio*100)}% 분할 익절)"
            print(f"[{reason}] {name} (수익률: {pnl:.2f}%)")

            # [실전 매도 처리]
            if market == "CRYPTO" and getattr(config, 'LIVE_CRYPTO', False):
                import market.upbit_api as upbit_api
                success, actual_price, msg_api = upbit_api.sell_market_order(ticker, qty * early_tp_ratio)
                if not success:
                    print(f"[Crypto] 실전 매도(조기 익절) 실패: {msg_api}")
                    continue
                if actual_price > 0:
                    current_price = actual_price
            elif market != "CRYPTO" and getattr(config, 'LIVE_STOCK', False):
                # 향후 주식 증권사 API 연동 지점
                pass

            # 25% 매도 기록 + 잔여 수량 갱신 + partial_sold 플래그
            db_client.update_trade_partial_sell(trade, current_price, reason, sold_ratio=early_tp_ratio)

            # 잔여 물량 손절선을 최소 본전(진입가) 이상으로 강제 고정 (기존 손절선이 더 높으면 유지)
            locked_stop = max(stop_loss, buy_price)
            db_client.update_trade_stop_loss(trade_id, locked_stop)
            # 트레일링 기준 최고가 초기화
            db_client.update_peak_price(trade_id, current_price)

            msg = telegram_ui.format_partial_sell_notification(
                market_type="코인" if market == "CRYPTO" else "주식",
                symbol=name,
                buy_price=buy_price,
                sell_price=current_price,
                partial_investment=inv_amt * early_tp_ratio,
                partial_quantity=qty * early_tp_ratio,
                remaining_investment=inv_amt * (1 - early_tp_ratio),
                remaining_quantity=qty * (1 - early_tp_ratio),
                reason=reason + "\n➡️ 남은 물량은 손절가를 본전 이상으로 고정하고 2차 목표가까지 추세를 추종합니다.",
                is_profit=True,
                currency=currency
            )
            telegram_ui.send_telegram_message(msg, bot_type="crypto" if market == "CRYPTO" else "stock")
            continue

        if is_first_profit:
            reason = "1차 목표가 도달 (30% 분할 익절)"
            print(f"[{reason}] {name} (수익률: {pnl:.2f}%)")
            
            # [실전 매도 처리]
            if market == "CRYPTO" and getattr(config, 'LIVE_CRYPTO', False):
                import market.upbit_api as upbit_api
                success, actual_price, msg_api = upbit_api.sell_market_order(ticker, qty * 0.3)
                if not success:
                    print(f"[Crypto] 실전 매도(1차 익절) 실패: {msg_api}")
                    continue
                if actual_price > 0:
                    current_price = actual_price
            elif market != "CRYPTO" and getattr(config, 'LIVE_STOCK', False):
                # 향후 한국투자증권 등 주식 증권사 API 연동 지점
                # import market.stock_broker_api as broker_api
                # success, actual_price, msg_api = broker_api.sell_market_order(ticker, qty * 0.3)
                # if actual_price > 0: current_price = actual_price
                pass
            
            # 30% 매도 처리
            db_client.update_trade_partial_sell(trade, current_price, reason, sold_ratio=0.3)
            
            # 남은 70% 물량에 대해 목표가(Target) 상향, 손절가(Stop)를 본전(Buy Price)으로 올려 트레일링 스탑 적용
            new_target = current_price + (current_price - buy_price) * 1.5  # 목표가를 더 높임
            new_stop_loss = buy_price  # 손절가를 본전으로 올려서 최소 무손실 보장
            db_client.update_trade_add_position(trade_id, qty * 0.7, inv_amt * 0.7, buy_price, new_target, new_stop_loss)
            
            # 최고가 추적 시작: 현재 1차 익절 가격을 초기 최고가로 기록
            db_client.update_peak_price(trade_id, current_price)
            
            msg = telegram_ui.format_partial_sell_notification(
                market_type="코인" if market == "CRYPTO" else "주식",
                symbol=name, 
                buy_price=buy_price, 
                sell_price=current_price,
                partial_investment=inv_amt * 0.3, 
                partial_quantity=qty * 0.3,
                remaining_investment=inv_amt * 0.7,
                remaining_quantity=qty * 0.7,
                reason=reason + "\n➡️ 남은 70%는 손절가를 본전으로 올리고 추세를 끝까지 홀딩합니다!",
                is_profit=True, 
                currency=currency
            )
            telegram_ui.send_telegram_message(msg, bot_type="crypto" if market == "CRYPTO" else "stock")
        
        elif already_partial_sold and not is_final_profit and not is_loss:
            # === 동적 트레일링 스탑: 1차 익절 완료 후 남은 물량의 최고점 추적 ===
            peak_price = float(trade.get('peak_price', 0))
            if peak_price == 0:
                peak_price = current_price  # peak_price 없으면 현재가로 초기화
            
            if current_price > peak_price:
                # 신고가 갱신! 최고가와 손절가를 함께 끌어올림
                peak_price = current_price
                db_client.update_peak_price(trade_id, peak_price)
                
                # 최고점 대비 10% 하락 지점을 새 손절가로 (단, 최소 본전 이상 보장)
                trailing_stop = peak_price * 0.90
                if trailing_stop > stop_loss:
                    db_client.update_trade_stop_loss(trade_id, trailing_stop)
                    print(f"[Trailing] {name} 신고가 {peak_price:,.0f} → 손절가 {trailing_stop:,.0f}로 상향")
            
        elif is_final_profit or is_loss:
            reason = "최종 목표가 도달 (전량 익절)" if is_final_profit else "안전 손절가 도달 (전량 손절)"
            if already_partial_sold and is_loss:
                reason = "트레일링 스탑 (최고점 대비 -10% 도달)"
            print(f"[{reason}] {name} (수익률: {pnl:.2f}%)")
            
            # [실전 매도 처리]
            if market == "CRYPTO" and getattr(config, 'LIVE_CRYPTO', False):
                import market.upbit_api as upbit_api
                sell_qty = qty * 0.5 if already_partial_sold else qty
                success, actual_price, msg_api = upbit_api.sell_market_order(ticker, sell_qty)
                if not success:
                    print(f"[Crypto] 실전 매도 실패: {msg_api}")
                    continue
                if actual_price > 0:
                    current_price = actual_price
            elif market != "CRYPTO" and getattr(config, 'LIVE_STOCK', False):
                # 향후 한국투자증권 등 주식 증권사 API 연동 지점
                # import market.stock_broker_api as broker_api
                # sell_qty = qty * 0.5 if already_partial_sold else qty
                # success, actual_price, msg_api = broker_api.sell_market_order(ticker, sell_qty)
                # if actual_price > 0: current_price = actual_price
                pass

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
    import market.crypto_market as crypto_market
    import market.stock_market as stock_market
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

def check_news_for_holdings():
    # [뉴스 비활성화] 자동 손절/트레일링이 리스크 관리를 대체하므로 뉴스 크롤링 중단.
    # 재활성화 시 아래 주석을 해제하고, 상단의 import도 함께 해제해야 합니다.
    pass
    # active_trades = db_client.get_active_trades()
    # if not active_trades:
    #     return
    #     
    # for trade in active_trades:
    #     ticker = trade['ticker']
    #     market = trade['market']
    #     name = trade.get('name', ticker)
    #     
    #     raw_ticker = ticker.split("(")[-1].replace(")", "").strip() if "(" in ticker else ticker
    #     recent_news = get_latest_news(raw_ticker, "코인" if market == "CRYPTO" else "주식")
    #     
    #     if not recent_news or recent_news[0] == "최근 관련 뉴스가 없습니다.":
    #         continue
    #         
    #     current_titles = "\n".join(recent_news)
    #     last_titles = last_seen_headlines.get(ticker, "")
    #     
    #     if current_titles != last_titles:
    #         print(f"[{ticker}] 새로운 뉴스 발견, AI 판별 중...")
    #         is_urgent, reason = evaluate_breaking_news(raw_ticker, recent_news)
    #         
    #         if is_urgent:
    #             print(f"[{ticker}] 🚨 긴급 속보 감지! 텔레그램 전송 중...")
    #             msg = f"🚨 **[긴급 속보] {name}** 🚨\n\n"
    #             msg += f"📰 **주요 뉴스:**\n"
    #             for n in recent_news:
    #                 msg += f"- {n}\n"
    #             msg += f"\n🤖 **AI 판단:** {reason}\n"
    #             msg += f"\n⚠️ 대형 호재이거나 치명적 악재일 수 있습니다. 대시보드에서 매도를 고려하세요!"
    #             
    #             telegram_ui.send_telegram_message(msg, bot_type="crypto" if market == "CRYPTO" else "stock")
    #         
    #         last_seen_headlines[ticker] = current_titles
    #         
    #     time.sleep(4)

def _capital_sync_loop():
    """자산 동기화 전용 스레드: 업비트/KIS 조회 지연이 손절 감시 루프를 막지 않도록 분리."""
    last_capital_check = 0
    last_reported_capital = None
    last_capital_sync = 0
    # KIS 자산 메모리 캐시 (조회 주기: 30초)
    kis_capital_cache = 0.0
    kis_last_sync = 0
    KIS_SYNC_INTERVAL = 30  # 30초
    while True:
        try:
            now = time.time()
            
            
            # 10초마다 통합 자산 조회 (DB 한도 방어: 1원 이상 변동 시 또는 5분 주기 동기화)
            if now - last_capital_check >= 10:
                try:
                    import market.upbit_api as upbit_api

                    # 업비트 자산 (10초마다 실시간 조회)
                    upbit_cap = upbit_api.get_total_krw_value()

                    # KIS 자산 (30초 주기, 토큰 캐시 재사용)
                    if now - kis_last_sync >= KIS_SYNC_INTERVAL:
                        try:
                            from market.kis_balance import get_balance as get_kis_balance
                            kis_result = get_kis_balance()
                            if kis_result is not None:
                                kis_capital_cache = kis_result.get("total_eval", 0.0)
                            else:
                                kis_capital_cache = 0.0
                        except Exception as kis_err:
                            print(f"KIS 잔고 조회 실패 (이전 캐시 유지): {kis_err}")
                        kis_last_sync = now
                        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] KIS 자산 동기화: {kis_capital_cache:,.0f}원")

                    total_cap = upbit_cap + kis_capital_cache

                    if total_cap > 0 or kis_capital_cache == 0:
                        capital_changed = (last_reported_capital is None) or (abs(total_cap - last_reported_capital) >= 1.0)
                        periodic_sync_due = (now - last_capital_sync >= 300)
                        if capital_changed or periodic_sync_due:
                            db_client.update_live_capital_breakdown(
                                total=total_cap,
                                upbit=upbit_cap,
                                kis=kis_capital_cache,
                            )
                            last_reported_capital = total_cap
                            last_capital_sync = now
                            print(
                                f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 통합 자산 동기화: "
                                f"업비트 {upbit_cap:,.0f}원 + KIS {kis_capital_cache:,.0f}원 "
                                f"= 합계 {total_cap:,.0f}원"
                            )
                except Exception as e:
                    print(f"자산 동기화 에러: {e}")
                last_capital_check = now

        except Exception as e:
            print(f"Error in capital sync: {e}")
        time.sleep(5)


def start_monitor():
    last_active_check = 0
    _touch_progress()
    _write_heartbeat()
    threading.Thread(target=_heartbeat_thread, daemon=True, name="heartbeat").start()
    threading.Thread(target=_capital_sync_loop, daemon=True, name="capital-sync").start()
    while True:
        try:
            # 5초마다 긴급 매도 명령 감시
            check_pending_sells()
            _touch_progress()

            now = time.time()

            # 15초마다 일반 익절/손절 감시 및 현재가 갱신
            if now - last_active_check >= ACTIVE_CHECK_INTERVAL:
                check_active_trades()
                last_active_check = now
            _touch_progress()
                
            # [뉴스 비활성화] 15분마다 보유 종목 긴급 속보 감시 — 자동 손절로 대체
            # if now - last_news_check >= 900:
            #     check_news_for_holdings()
            #     last_news_check = now
                
        except Exception as e:
            print(f"Error in monitor: {e}")
        time.sleep(5) # 5초마다 루프 실행

if __name__ == "__main__":
    print("====================================")
    print("AutoQuant 2.0 클라우드 매도 감시 봇 실행")
    print("====================================")
    start_monitor()

