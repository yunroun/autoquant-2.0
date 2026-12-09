import time
from datetime import datetime
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from infra import db_client
from infra import safety
from market import crypto_market
from market import stock_market
from infra import telegram_ui
# [뉴스 비활성화] 자동 손절/트레일링이 리스크 관리를 대체하므로 뉴스 크롤링 중단
# from ai.ai_engine import evaluate_breaking_news
# from ai.news_fetcher import get_latest_news
import config
import threading
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait
from strategy import exit_rules

# last_seen_headlines = {}  # [뉴스 비활성화]

# 하트비트 파일: health_checker.py 와 동일한 프로젝트 루트 절대경로
HEARTBEAT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".monitor_heartbeat")

ACTIVE_CHECK_INTERVAL = 15      # 익절/손절 감시 주기(초) - 기존 60초에서 단축
PRICE_FETCH_TIMEOUT = 15        # 한 사이클 내 주식 시세 병렬 조회 최대 대기(초)
HEARTBEAT_INTERVAL = 5          # 하트비트 스레드 갱신 주기(초)
LOOP_STALL_LIMIT = 300          # 메인 루프가 이 시간 이상 진행 없으면 하트비트 중단(진짜 행 감지)

PANIC_SELL_REASON = "긴급 사용자 원격 매도 (Panic Sell)"

_last_progress = time.time()    # 메인 감시 루프의 마지막 진행 시각
_pending_next_try = {}          # {trade_id: 다음 재시도 가능 시각} - 긴급 매도 실주문 실패 시 재시도 간격
_last_alert_at = {}             # {경고 키: 마지막 발송 시각} - 동일 경고 텔레그램 폭주 방지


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


# ==========================================
# 실주문 공통 헬퍼
# ==========================================
def _bot_type(trade):
    return "crypto" if trade.get('market') == "CRYPTO" else "stock"


def _alert_throttled(key, message, bot_type="crypto", now=None):
    """같은 key 의 경고는 PENDING_SELL_ALERT_INTERVAL_SEC 에 한 번만 텔레그램으로 보낸다."""
    now = time.time() if now is None else now
    interval = getattr(config, 'PENDING_SELL_ALERT_INTERVAL_SEC', 600)
    if now - _last_alert_at.get(key, 0) < interval:
        return False
    _last_alert_at[key] = now
    try:
        telegram_ui.send_telegram_message(message, bot_type=bot_type)
    except Exception as e:
        print(f"[Alert] 텔레그램 경고 발송 실패: {e}")
    return True


def _trade_mode(trade):
    """
    매도 처리 방식 결정.
      'live'         : 코인 실전 거래 (LIVE_CRYPTO=True 이고 기록도 is_live=True) → 업비트 실주문
      'live_blocked' : 실전으로 기록된 코인인데 현재 LIVE_CRYPTO=False → 실주문 불가. DB 만 sold 로 바꾸면
                       코인이 거래소에 방치되므로 매도 처리를 보류하고 경고한다.
      'virtual'      : 가상 거래(또는 주문 API 가 없는 주식) → 기존처럼 DB 만 갱신
    """
    if trade.get('market') != "CRYPTO":
        return "virtual"
    is_live_record = bool(trade.get('is_live'))
    if getattr(config, 'LIVE_CRYPTO', False):
        return "live" if is_live_record else "virtual"
    return "live_blocked" if is_live_record else "virtual"


def _live_crypto_sell(trade, desired_qty):
    """
    업비트 실제 보유 수량을 조회해 min(desired_qty, 보유 수량) 만큼 시장가 매도한다.
    반환: (success, fill_price, sold_qty, message)
    - 보유 수량 조회 실패(None) 또는 보유 0 이면 주문하지 않고 실패를 반환한다 (DB 를 sold 로 덮어쓰지 않도록).
    """
    import market.upbit_api as upbit_api
    ticker = trade['ticker']
    held = upbit_api.get_coin_balance(ticker)
    if held is None:
        return False, 0.0, 0.0, "업비트 보유 수량 조회 실패"
    try:
        desired = float(desired_qty)
    except (TypeError, ValueError):
        desired = 0.0
    sell_qty = min(desired, held)
    if sell_qty <= 0:
        return False, 0.0, 0.0, f"업비트 보유 수량 없음 (거래소 {held}, DB {desired})"
    success, fill_price, msg = upbit_api.sell_market_order(ticker, sell_qty)
    if not success:
        return False, 0.0, 0.0, msg
    if sell_qty < desired:
        msg = f"{msg} (DB 수량 {desired} > 거래소 보유 {held} → 보유 수량만 매도)"
    return True, fill_price, sell_qty, msg


def _warn_qty_mismatch(trade, desired_qty, sold_qty):
    if sold_qty + 1e-12 < float(desired_qty):
        _alert_throttled(
            f"qty-mismatch:{trade['id']}",
            f"⚠️ <b>[수량 불일치]</b> {trade.get('name', trade['ticker'])}\n"
            f"DB 수량 {float(desired_qty):.8f} 보다 업비트 보유 수량이 적어 {sold_qty:.8f} 만 매도했습니다.\n"
            "업비트 잔고와 DB 기록을 대조해 주세요.",
            bot_type=_bot_type(trade),
        )


def _sell_failed_alert(trade, label, msg_api):
    _alert_throttled(
        f"sell-fail:{trade['id']}",
        f"⚠️ <b>[실주문 매도 실패]</b> {trade.get('name', trade['ticker'])}\n"
        f"구분: {label}\n사유: {msg_api}\n"
        "봇이 다음 감시 주기에 다시 시도합니다. 반복되면 업비트에서 직접 확인해 주세요.",
        bot_type=_bot_type(trade),
    )


def _live_blocked_alert(trade, label):
    _alert_throttled(
        f"live-blocked:{trade['id']}",
        f"⚠️ <b>[실전 코인 매도 보류]</b> {trade.get('name', trade['ticker'])}\n"
        f"구분: {label}\n"
        "이 거래는 실전(is_live)으로 기록됐지만 현재 LIVE_CRYPTO=False 라 업비트 주문을 낼 수 없습니다.\n"
        "DB 만 매도 처리하면 코인이 거래소에 방치되므로 매도 처리를 보류했습니다. 업비트에서 직접 정리해 주세요.",
        bot_type="crypto",
    )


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
        buy_price = float(trade['buy_price'])
        target_price = float(trade['target_price'])
        stop_loss = float(trade['stop_loss'])
        name = trade['name']
        trade_id = trade['id']

        if safety.is_quarantined(trade_id):
            # 주문-DB 불일치가 발생한 건: 사람이 정리할 때까지 추가 실주문 금지
            continue

        current_price = prefetched.get(ticker, 0) or 0

        if current_price == 0:
            continue

        # 대시보드 실시간 반영을 위해 DB에 현재가 기록
        db_client.update_active_trade_current_price(trade_id, current_price)

        pnl = ((current_price - buy_price) / buy_price) * 100
        currency = "원" if market == "KR" or market == "CRYPTO" else "$"
        mode = _trade_mode(trade)
        bot_type = _bot_type(trade)

        # === 청산 판정: strategy/exit_rules.decide_exit (오프라인 live_sim 과 같은 함수) ===
        # 여기서는 결정된 동작의 부수효과(DB 반영·실주문·알림)만 기존 순서대로 실행한다.
        exit_params = exit_rules.params_from_config(config, market)
        already_partial_sold = bool(trade.get('partial_sold', False))
        state = exit_rules.ExitState(
            buy_price=buy_price, target=target_price, stop=stop_loss,
            peak=_float_or_zero(trade.get('peak_price')), partial_sold=already_partial_sold,
            atr=_entry_atr(trade),
        )
        decision = exit_rules.decide_exit(state, current_price, exit_params)

        # === 본전 스탑 (Breakeven Stop) ===
        # baseline: 수익률 +7% 도달 시 손절가가 매수가 미만이면 매수가로 상향 / d: 1차 분할 익절 이후에만
        if decision.be_raised:
            db_client.update_trade_stop_loss(trade_id, buy_price)
            stop_loss = buy_price
            print(f"[Breakeven Stop] {name} 수익률 {pnl:.2f}% 도달 → 손절가를 본전({buy_price:,.0f})으로 상향하여 무손실 보장")

        inv_amt = float(trade.get('investment_amount', 1000000))
        qty = float(trade.get('quantity', inv_amt / buy_price))

        # === 조기 중간 익절 (Early Take-Profit) — baseline 전용 ===
        # +9% 도달 시 보유 수량의 25% 선제 익절. 잔여 75% 의 손절선은 본전(진입가) 이상으로 고정하고,
        # 기존 ATR 목표가는 '2차 목표가'로 유지(partial_sold=True 이므로 재도달 시 전량 익절, 트레일링 적용).
        if decision.action == exit_rules.EARLY_TP:
            early_tp_ratio = decision.sell_ratio
            reason = f"조기 중간 익절 (+{exit_params.early_tp_pct:.0f}% 도달, {int(early_tp_ratio*100)}% 분할 익절)"
            print(f"[{reason}] {name} (수익률: {pnl:.2f}%)")

            sell_qty = qty * early_tp_ratio
            # [실전 매도 처리]
            if mode == "live_blocked":
                _live_blocked_alert(trade, reason)
                continue
            if mode == "live":
                success, actual_price, sold_qty, msg_api = _live_crypto_sell(trade, sell_qty)
                if not success:
                    print(f"[Crypto] 실전 매도(조기 익절) 실패: {msg_api}")
                    _sell_failed_alert(trade, reason, msg_api)
                    continue
                _warn_qty_mismatch(trade, sell_qty, sold_qty)
                sell_qty = sold_qty
                if actual_price > 0:
                    current_price = actual_price
            sold_ratio = (sell_qty / qty) if qty > 0 else early_tp_ratio

            # 매도분 기록 + 잔여 수량 갱신 + partial_sold 플래그
            if not db_client.update_trade_partial_sell(trade, current_price, reason, sold_ratio=sold_ratio):
                if mode == "live":
                    safety.emergency_halt(f"{name} 조기 익절 실주문 체결 후 DB 기록 실패", trade_id, bot_type)
                continue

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
                partial_investment=inv_amt * sold_ratio,
                partial_quantity=sell_qty,
                remaining_investment=inv_amt * (1 - sold_ratio),
                remaining_quantity=qty - sell_qty,
                reason=reason + "\n➡️ 남은 물량은 손절가를 본전 이상으로 고정하고 2차 목표가까지 추세를 추종합니다.",
                is_profit=True,
                currency=currency
            )
            telegram_ui.send_telegram_message(_mode_tagged(msg, trade), bot_type=bot_type)
            continue

        if decision.action == exit_rules.FIRST_TP:
            first_ratio = decision.sell_ratio
            reason = f"1차 목표가 도달 ({int(round(first_ratio*100))}% 분할 익절)"
            print(f"[{reason}] {name} (수익률: {pnl:.2f}%)")

            sell_qty = qty * first_ratio
            # [실전 매도 처리]
            if mode == "live_blocked":
                _live_blocked_alert(trade, reason)
                continue
            if mode == "live":
                success, actual_price, sold_qty, msg_api = _live_crypto_sell(trade, sell_qty)
                if not success:
                    print(f"[Crypto] 실전 매도(1차 익절) 실패: {msg_api}")
                    _sell_failed_alert(trade, reason, msg_api)
                    continue
                _warn_qty_mismatch(trade, sell_qty, sold_qty)
                sell_qty = sold_qty
                if actual_price > 0:
                    current_price = actual_price
            # 주식 실주문(KIS)은 미구현: config.LIVE_STOCK 은 KIS_ORDER_IMPLEMENTED=False 인 동안 항상 False(가상 처리)
            sold_ratio = (sell_qty / qty) if qty > 0 else first_ratio
            remaining_qty = qty - sell_qty

            # 매도분 기록 (잔여 수량/투자금 감소 + partial_sold)
            if not db_client.update_trade_partial_sell(trade, current_price, reason, sold_ratio=sold_ratio):
                if mode == "live":
                    safety.emergency_halt(f"{name} 1차 익절 실주문 체결 후 DB 기록 실패", trade_id, bot_type)
                continue

            # 남은 물량: 목표가 상향(체결가 기준), 손절가 = 본전 → 이후 트레일링 스탑
            new_target, new_stop_loss = exit_rules.first_tp_levels(current_price, buy_price, exit_params)
            if not db_client.update_trade_add_position(trade_id, remaining_qty, inv_amt * (1 - sold_ratio),
                                                       buy_price, new_target, new_stop_loss):
                if mode == "live":
                    # 목표가가 갱신되지 않으면 다음 주기에 잔여 물량이 곧바로 '최종 익절'로 매도될 수 있음
                    safety.emergency_halt(f"{name} 1차 익절 후 목표가/손절가 갱신 실패", trade_id, bot_type)
                continue

            # 최고가 추적 시작: 현재 1차 익절 가격을 초기 최고가로 기록
            db_client.update_peak_price(trade_id, current_price)

            remain_pct = int(round((1 - sold_ratio) * 100))
            msg = telegram_ui.format_partial_sell_notification(
                market_type="코인" if market == "CRYPTO" else "주식",
                symbol=name,
                buy_price=buy_price,
                sell_price=current_price,
                partial_investment=inv_amt * sold_ratio,
                partial_quantity=sell_qty,
                remaining_investment=inv_amt * (1 - sold_ratio),
                remaining_quantity=remaining_qty,
                reason=reason + f"\n➡️ 남은 {remain_pct}%는 손절가를 본전으로 올리고 추세를 끝까지 홀딩합니다!",
                is_profit=True,
                currency=currency
            )
            telegram_ui.send_telegram_message(_mode_tagged(msg, trade), bot_type=bot_type)

        elif decision.action == exit_rules.TRAIL:
            # === 동적 트레일링 스탑: 1차 익절 완료 후 남은 물량의 최고점 추적 ===
            if decision.peak_changed:
                db_client.update_peak_price(trade_id, decision.peak)
            if decision.stop_changed:
                # 최고점 대비 트레일 레벨을 새 손절가로 (단, 기존 손절가(최소 본전)보다 높을 때만)
                db_client.update_trade_stop_loss(trade_id, decision.stop)
                print(f"[Trailing] {name} 신고가 {decision.peak:,.0f} → 손절가 {decision.stop:,.0f}로 상향 "
                      f"({exit_rules.describe_trailing(exit_params)})")

        elif decision.action == exit_rules.SELL_ALL:
            reason = _sell_all_reason_text(decision.reason, exit_params)
            print(f"[{reason}] {name} (수익률: {pnl:.2f}%)")

            # [결함 A 수정] DB 의 quantity 는 분할 익절 후 이미 '잔여 수량'이다.
            # 과거 코드는 분할 익절 이력이 있으면 qty * 0.5 만 팔고 DB 는 전량 sold 로 처리해 잔여분이 거래소에 방치됐다.
            # 이제 잔여 수량 100% 를 매도하되, 업비트 실제 보유 수량을 넘지 않도록 클램핑한다.
            sell_qty = qty
            if mode == "live_blocked":
                _live_blocked_alert(trade, reason)
                continue
            if mode == "live":
                success, actual_price, sold_qty, msg_api = _live_crypto_sell(trade, sell_qty)
                if not success:
                    print(f"[Crypto] 실전 매도 실패: {msg_api}")
                    _sell_failed_alert(trade, reason, msg_api)
                    continue
                _warn_qty_mismatch(trade, sell_qty, sold_qty)
                sell_qty = sold_qty
                if actual_price > 0:
                    current_price = actual_price

            # 전량 매도
            if not db_client.update_trade_sold(trade_id, current_price, reason):
                if mode == "live":
                    safety.emergency_halt(f"{name} 전량 매도 실주문 체결 후 DB 기록 실패", trade_id, bot_type)
                continue

            msg = telegram_ui.format_sell_notification(
                market_type="코인" if market == "CRYPTO" else "주식",
                symbol=name, buy_price=buy_price, sell_price=current_price,
                investment_amount=inv_amt, quantity=sell_qty,
                reason=reason, is_profit=pnl>0, currency=currency
            )
            telegram_ui.send_telegram_message(_mode_tagged(msg, trade), bot_type=bot_type)


def _mode_tagged(msg, trade):
    """거래 기록의 is_live 기준으로 [실전]/[가상] 꼬리표를 단다.
    (send_telegram_message 는 config.LIVE_* 로 꼬리표를 붙이므로, 실전 모드에서 가상으로 강등 진입한 거래가
    '실전'으로 표시되지 않도록 기록 기준 꼬리표를 먼저 붙여 둔다.)"""
    if "<b>[실전 투자]</b>" in msg or "<b>[가상 투자]</b>" in msg:
        return msg
    return ("💰 <b>[실전 투자]</b>\n" if trade.get('is_live') else "🎮 <b>[가상 투자]</b>\n") + msg


def _float_or_zero(v):
    try:
        f = float(v or 0)
        return f if f == f else 0.0
    except (TypeError, ValueError):
        return 0.0


def _entry_atr(trade):
    """trades.entry_atr (sql/v8). 없거나 0 이하면 None → D 프로필도 고점 -10% 트레일링으로 폴백."""
    v = _float_or_zero(trade.get('entry_atr'))
    return v if v > 0 else None


def _sell_all_reason_text(reason_code, exit_params):
    if reason_code == exit_rules.R_FINAL:
        return "최종 목표가 도달 (전량 익절)"
    if reason_code == exit_rules.R_TRAIL:
        return f"트레일링 스탑 ({exit_rules.describe_trailing(exit_params)} 도달)"
    if reason_code == exit_rules.R_BE:
        return "본전 스탑 도달 (전량 청산)"
    return "안전 손절가 도달 (전량 손절)"

def check_pending_sells(now=None):
    """
    대시보드 긴급 매도 요청(status='pending_sell') 처리.
    - 실전 코인: 업비트 실제 보유 수량 조회 → 시장가 매도 → 체결 성공 시에만 sold 로 갱신.
      주문 실패 시 pending_sell 을 유지하고 텔레그램 경고 후 PENDING_SELL_RETRY_SEC 뒤 재시도.
      체결 후 DB 갱신 실패 시 emergency_halt (global_pause + 정지 파일 + 해당 건 격리).
    - 가상 거래/주식(KIS 주문 미구현): 기존처럼 현재가로 DB 만 sold 처리.
    """
    now = time.time() if now is None else now
    retry_sec = getattr(config, 'PENDING_SELL_RETRY_SEC', 60)
    pending_sells = db_client.get_pending_sells()
    for trade in pending_sells:
        trade_id = trade['id']
        key = str(trade_id)
        if safety.is_quarantined(trade_id):
            continue
        if _pending_next_try.get(key, 0) > now:
            continue

        ticker = trade['ticker']
        market = trade['market']
        name = trade.get('name', ticker)
        buy_price = float(trade.get('buy_price', 0) or 0)
        inv_amt = float(trade.get('investment_amount', 0) or 0)
        qty = float(trade.get('quantity', 0) or 0)
        bot_type = _bot_type(trade)
        mode = _trade_mode(trade)
        print(f"[{ticker}] 긴급 매도 명령 수신! (처리 방식: {mode})")

        sold_qty = qty
        if mode == "live_blocked":
            _live_blocked_alert(trade, PANIC_SELL_REASON)
            _pending_next_try[key] = now + retry_sec
            continue

        if mode == "live":
            success, fill_price, sold_qty, msg_api = _live_crypto_sell(trade, qty)
            if not success:
                print(f"[{ticker}] 긴급 매도 실주문 실패 → pending_sell 유지: {msg_api}")
                _pending_next_try[key] = now + retry_sec
                _alert_throttled(
                    f"pending:{key}",
                    f"🚨 <b>[긴급 매도 실패]</b> {name}\n사유: {msg_api}\n"
                    f"요청은 대기(pending_sell) 상태로 유지되며 {retry_sec}초 후 다시 시도합니다.",
                    bot_type=bot_type, now=now,
                )
                continue
            _warn_qty_mismatch(trade, qty, sold_qty)
            current_price = fill_price if fill_price > 0 else crypto_market.get_current_crypto_price(ticker)
            if not current_price:
                current_price = buy_price
            if not db_client.update_trade_sold(trade_id, current_price, PANIC_SELL_REASON):
                safety.emergency_halt(f"{name} 긴급 매도 실주문 체결 후 DB 기록 실패", trade_id, bot_type)
                continue
        else:
            current_price = (crypto_market.get_current_crypto_price(ticker) if market == "CRYPTO"
                             else stock_market.get_current_stock_price(ticker))
            if not current_price:
                current_price = buy_price
            if not db_client.update_trade_sold(trade_id, current_price, PANIC_SELL_REASON):
                _pending_next_try[key] = now + retry_sec
                continue

        _pending_next_try.pop(key, None)

        # 긴급 매도 결과 텔레그램 알림
        currency = "원" if market in ("KR", "CRYPTO") else "$"
        pnl = ((current_price - buy_price) / buy_price) * 100 if buy_price > 0 else 0
        sold_inv = inv_amt * (sold_qty / qty) if qty > 0 else inv_amt
        msg = telegram_ui.format_sell_notification(
            market_type="코인" if market == "CRYPTO" else "주식",
            symbol=name, buy_price=buy_price, sell_price=current_price,
            investment_amount=sold_inv, quantity=sold_qty,
            reason=PANIC_SELL_REASON,
            is_profit=pnl > 0, currency=currency
        )
        telegram_ui.send_telegram_message(_mode_tagged(msg, trade), bot_type=bot_type)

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
    """자산 동기화 전용 스레드: 업비트/KIS 조회 지연이 손절 감시 루프를 막지 않도록 분리.
    update_live_capital_breakdown 이 bot_settings.updated_at 을 함께 갱신하므로 최소 5분 주기 DB 하트비트 역할도 한다."""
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


def _warn_live_stock_guard():
    if getattr(config, 'LIVE_STOCK_REQUESTED', False) and not getattr(config, 'LIVE_STOCK', False):
        msg = ("⚠️ <b>[LIVE_STOCK 가드]</b>\n.env 에 LIVE_STOCK=True 가 설정돼 있지만 KIS 주문 API 가 구현되지 않아 "
               "주식은 계속 가상 투자(is_live=False)로 처리됩니다. 실제 증권사 주문은 나가지 않습니다.")
        print(msg)
        try:
            telegram_ui.send_telegram_message(msg, bot_type="stock")
        except Exception:
            pass


def start_monitor():
    last_active_check = 0
    _touch_progress()
    _write_heartbeat()
    _warn_live_stock_guard()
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
