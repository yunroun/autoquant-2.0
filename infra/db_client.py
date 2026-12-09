import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uuid

import config
from supabase import create_client, Client
from datetime import datetime, timezone, timedelta

_supabase_client = None

# sql/v8 로 추가되는 컬럼. DB 에 아직 없으면(PostgREST PGRST204) 이 키들을 빼고 한 번 재시도한다 (하위 호환).
V8_TRADE_COLUMNS = ("entry_atr", "initial_stop", "position_id")
V8_AI_LOG_COLUMNS = ("decision", "market", "tech_score", "final_score", "ai_ratio", "gate_result",
                     "trade_id", "exit_profile")


def _is_missing_column_error(e):
    """PostgREST 스키마 캐시에 없는 컬럼으로 쓰기를 시도했을 때의 오류인지 (요청이 실행되기 전 거절 → 재시도 안전)."""
    text = str(e)
    return "PGRST204" in text or ("schema cache" in text and "column" in text)


def _first_id(response):
    try:
        rows = response.data or []
        return rows[0].get("id") if rows else None
    except Exception:
        return None

def get_supabase() -> Client:
    global _supabase_client
    if _supabase_client is not None:
        return _supabase_client
    if config.SUPABASE_URL and config.SUPABASE_KEY:
        _supabase_client = create_client(config.SUPABASE_URL, config.SUPABASE_KEY)
        return _supabase_client
    raise Exception("SUPABASE_URL and SUPABASE_KEY are required in config.py")

def insert_trade(market, ticker, name, buy_price, target_price, stop_loss, investment_amount, quantity, is_live=None,
                 entry_atr=None, initial_stop=None, position_id=None):
    """
    신규 거래 기록. 성공 시 거래 id(응답에 id 가 없으면 True), 실패 시 False.
    (실주문 후 실패면 호출부가 emergency_halt 처리. 기존 호출부의 `if not db_ok` 판정과 호환)

    v8 컬럼: entry_atr(진입 ATR, D 프로필 트레일링), initial_stop(최초 손절가, R 계산), position_id(분할 청산 묶음 키).
    v8 SQL 적용 전 DB 면 해당 키를 빼고 한 번 재시도한다.
    """
    if is_live is None:
        is_live = getattr(config, 'LIVE_CRYPTO', False) if market == "CRYPTO" else getattr(config, 'LIVE_STOCK', False)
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
        "buy_time": datetime.now(timezone.utc).isoformat(),
        "is_live": bool(is_live),
        "entry_atr": entry_atr,
        "initial_stop": stop_loss if initial_stop is None else initial_stop,
        "position_id": position_id or str(uuid.uuid4()),
    }
    try:
        supabase = get_supabase()
        try:
            response = supabase.table("trades").insert(trade_data).execute()
        except Exception as e:
            if not _is_missing_column_error(e):
                raise
            print(f"[DB] trades v8 컬럼 없음 → 기존 형식으로 재시도 ({e})")
            legacy = {k: v for k, v in trade_data.items() if k not in V8_TRADE_COLUMNS}
            response = supabase.table("trades").insert(legacy).execute()
        return _first_id(response) or True
    except Exception as e:
        print(f"[DB Error] insert_trade failed: {e}")
        return False

def get_active_trades():
    try:
        supabase = get_supabase()
        response = supabase.table("trades").select("*").eq("status", "active").execute()
        return response.data
    except Exception as e:
        print(f"[DB Error] get_active_trades failed: {e}")
        return []

def calc_position_krw(portfolio_value, ai_ratio, multiplier=1.0):
    """
    1회 매수금(KRW) 산정: 총자산 × POSITION_SIZE_PCT × 레짐 배율 × AI 권장 비중.
    언더사이징 방지를 위해 하한(max(총자산 × MIN_POSITION_PCT, MIN_POSITION_KRW))을 보장하되,
    1회 기본 매수금(POSITION_SIZE_PCT)을 초과하지 않는다. 매수 거절(ai_ratio<=0, 배율 0)은 0 반환.
    """
    if ai_ratio <= 0 or multiplier <= 0:
        return 0.0
    base = portfolio_value * config.POSITION_SIZE_PCT
    floor_amt = max(portfolio_value * getattr(config, 'MIN_POSITION_PCT', 0.05),
                    getattr(config, 'MIN_POSITION_KRW', 500000))
    floor_amt = min(floor_amt, base)
    return max(base * multiplier * ai_ratio, floor_amt)

def get_invested_krw(active_trades=None):
    """활성 포지션의 총 투자금(KRW 환산). 미국주식 investment_amount 는 USD 이므로 고정 환율로 환산."""
    if active_trades is None:
        active_trades = get_active_trades()
    fx = getattr(config, 'USD_KRW_FALLBACK', 1350)
    total = 0.0
    for t in active_trades:
        try:
            inv = float(t.get("investment_amount", 0) or 0)
        except (TypeError, ValueError):
            inv = 0.0
        total += inv * fx if t.get("market") == "US" else inv
    return total

def count_stock_slots(active_trades=None):
    """
    주식(KR/US) 슬롯 사용량을 (물리적 보유 종목 수, 가중 슬롯 수) 로 반환합니다.
    1차 익절을 마쳤고 손절선이 매수가 이상으로 잠긴 '무손실(risk-free)' 종목은
    STOCK_RISKFREE_SLOT_WEIGHT(기본 0.5) 만 슬롯을 차지합니다. 그 외 종목은 1.0.
    """
    if active_trades is None:
        active_trades = get_active_trades()
    weight = getattr(config, 'STOCK_RISKFREE_SLOT_WEIGHT', 0.5)
    raw = 0
    weighted = 0.0
    for t in active_trades:
        if t.get("market") not in ("US", "KR"):
            continue
        raw += 1
        try:
            risk_free = bool(t.get("partial_sold")) and float(t.get("stop_loss") or 0) >= float(t.get("buy_price") or 0) > 0
        except (TypeError, ValueError):
            risk_free = False
        weighted += weight if risk_free else 1.0
    return raw, weighted

def count_new_crypto_entries_today():
    """
    오늘(UTC 00:00 이후) 신규 진입한 코인 종목 수를 반환합니다.
    분할 익절 기록은 buy_time 이 동일하게 복제되므로 (ticker, buy_time) 기준으로 중복 제거합니다.
    조회 실패 시 안전을 위해 상한 값을 반환해 신규 진입을 막습니다(fail-closed).
    """
    try:
        supabase = get_supabase()
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        rows = supabase.table("trades").select("ticker,buy_time").eq("market", "CRYPTO").gte("buy_time", today_start).execute().data
        return len({(r["ticker"], r["buy_time"]) for r in rows})
    except Exception as e:
        print(f"[DB Error] count_new_crypto_entries_today failed: {e}")
        return getattr(config, 'MAX_NEW_CRYPTO_PER_DAY', 2)

def get_sold_trades(limit=10, market=None):
    try:
        supabase = get_supabase()
        query = supabase.table("trades").select("*").eq("status", "sold")
        if market:
            query = query.eq("market", market)
        response = query.order("sell_time", desc=True).limit(limit).execute()
        return response.data
    except Exception as e:
        print(f"[DB Error] get_sold_trades failed: {e}")
        return []

def get_portfolio_value(fx=None, is_live=None):
    """
    가상 투자 총 자산을 계산합니다.
    총 자산 = 초기 시드머니 + 누적 실현 손익(Realized PnL, KRW)
    이 값을 기반으로 고정 비율(%) 포지션 사이징이 작동합니다.

    [회계 수정] 미국 주식(US)의 sell/buy 가격은 USD 이므로 실현 손익에 환율을 곱해 KRW 로 환산한다.
    (과거에는 USD 손익을 원화로 그대로 더해 1/1350 로 과소 반영됨)
    fx 기본값은 USD_KRW_FALLBACK — 매수금 USD 환산(bot_stock)·노출 한도(get_invested_krw)와 같은 환율을 써서
    사이징 판단의 기준을 일치시킨다. 실시간 환율을 쓰려면 호출부에서 fx 를 넘긴다.
    is_live=False 를 주면 가상 거래 기록만 집계한다 (실전 모드에서 가상 강등 진입 시 사용).
    """
    if fx is None:
        fx = getattr(config, 'USD_KRW_FALLBACK', 1350)
    try:
        supabase = get_supabase()
        query = supabase.table("trades").select("market,buy_price,sell_price,quantity").eq("status", "sold")
        if is_live is not None:
            query = query.eq("is_live", bool(is_live))
        sold = query.execute().data

        realized_pnl = sum(trade_pnl_krw(t, fx) for t in (sold or []))

        portfolio_value = config.INITIAL_VIRTUAL_BUDGET + realized_pnl
        return max(portfolio_value, config.INITIAL_VIRTUAL_BUDGET * 0.1)  # 최소 시드의 10%는 보장 (0원 방지)
    except Exception as e:
        print(f"[DB Error] get_portfolio_value failed: {e}")
        return config.INITIAL_VIRTUAL_BUDGET

def get_cooldown_tickers(days=None):
    """
    최근 N일 이내에 손절(손실 매도)된 종목의 티커 목록을 반환합니다.
    이 목록에 있는 종목은 쿨다운 기간이 끝날 때까지 재매수를 차단합니다.
    """
    if days is None:
        days = getattr(config, 'COOLDOWN_DAYS', 7)
    try:
        supabase = get_supabase()
        from datetime import datetime, timezone, timedelta
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        
        recent_sold = supabase.table("trades").select("ticker,buy_price,sell_price").eq("status", "sold").gte("sell_time", cutoff).execute().data
        
        cooldown_tickers = set()
        for t in recent_sold:
            if float(t.get("sell_price", 0)) < float(t.get("buy_price", 0)):
                cooldown_tickers.add(t["ticker"])
        
        return cooldown_tickers
    except Exception as e:
        print(f"[DB Error] get_cooldown_tickers failed: {e}")
        return set()

def get_recent_sold_tickers(hours=None):
    """
    최근 N시간 이내에 매도(익절/손절 포함)된 종목의 티커와 경과 시간을 반환합니다.
    추세 끝물 재진입 방지를 위한 쿨다운에 사용됩니다.
    반환 포맷: {ticker: elapsed_hours}
    """
    if hours is None:
        hours = getattr(config, 'RE_ENTRY_COOLDOWN_HOURS', 24)
    try:
        supabase = get_supabase()
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(hours=hours)).isoformat()
        
        recent_sold = supabase.table("trades").select("ticker,sell_time").eq("status", "sold").gte("sell_time", cutoff).execute().data
        
        sold_dict = {}
        for t in recent_sold:
            ticker = t["ticker"]
            sell_time_str = t.get("sell_time")
            if sell_time_str:
                try:
                    sell_time = datetime.fromisoformat(sell_time_str.replace('Z', '+00:00'))
                    elapsed_hours = (now - sell_time).total_seconds() / 3600.0
                    # 가장 최근에 팔린 시간 기준으로 저장 (가장 작은 elapsed_hours)
                    if ticker not in sold_dict or elapsed_hours < sold_dict[ticker]:
                        sold_dict[ticker] = elapsed_hours
                except:
                    pass
        return sold_dict
    except Exception as e:
        print(f"[DB Error] get_recent_sold_tickers failed: {e}")
        return {}

def update_trade_sold(trade_id, sell_price, reason):
    try:
        supabase = get_supabase()
        now = datetime.now(timezone.utc).isoformat()
        supabase.table("trades").update({
            "status": "sold",
            "sell_price": sell_price,
            "sell_time": now,
            "sell_reason": reason
        }).eq("id", trade_id).execute()
        return True
    except Exception as e:
        print(f"[DB Error] update_trade_sold failed: {e}")
        return False

def update_trade_add_position(trade_id, new_quantity, new_investment, new_buy_price, new_target, new_stop_loss,
                              entry_atr=None, initial_stop=None):
    """
    물타기(추가 매수) 후 평단가 및 목표가/손절가를 재계산하여 기존 액티브 데이터 덮어쓰기.
    (1차 익절 후 잔량 갱신에도 쓰인다. entry_atr/initial_stop 은 물타기 때만 넘긴다 — v8 컬럼, 없으면 빼고 재시도)
    """
    try:
        supabase = get_supabase()
        update_data = {
            "quantity": new_quantity,
            "investment_amount": new_investment,
            "buy_price": new_buy_price,
            "target_price": new_target,
            "stop_loss": new_stop_loss
        }
        extra = {k: v for k, v in (("entry_atr", entry_atr), ("initial_stop", initial_stop)) if v is not None}
        try:
            supabase.table("trades").update({**update_data, **extra}).eq("id", trade_id).execute()
        except Exception as e:
            if not (extra and _is_missing_column_error(e)):
                raise
            supabase.table("trades").update(update_data).eq("id", trade_id).execute()
        return True
    except Exception as e:
        print(f"[DB Error] update_trade_add_position failed: {e}")
        return False

def update_trade_partial_sell(active_trade, sell_price, reason, sold_ratio=0.5):
    """
    분할 매도: 기존 액티브 데이터의 수량과 금액을 깎고,
    팔린 만큼의 수량/금액을 가진 새로운 'sold' 데이터를 생성하여 기록함.
    """
    try:
        supabase = get_supabase()
        now = datetime.now(timezone.utc).isoformat()
        
        old_qty = float(active_trade.get('quantity', 0))
        old_inv = float(active_trade.get('investment_amount', 0))
        
        sold_qty = old_qty * sold_ratio
        sold_inv = old_inv * sold_ratio
        
        remain_qty = old_qty - sold_qty
        remain_inv = old_inv - sold_inv
        
        # 1. 기존 액티브 데이터 수량 감소 + 분할매도 완료 플래그
        supabase.table("trades").update({
            "quantity": remain_qty,
            "investment_amount": remain_inv,
            "partial_sold": True,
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
            "sell_reason": reason,
            "is_live": active_trade.get("is_live", getattr(config, 'LIVE_CRYPTO', False) if active_trade["market"] == "CRYPTO" else getattr(config, 'LIVE_STOCK', False))
        }
        # v8: 분할 청산 행도 같은 포지션으로 묶이도록 position_id 등을 그대로 복사 (컬럼이 있는 DB 에서만 키가 존재)
        for k in V8_TRADE_COLUMNS:
            if active_trade.get(k) is not None:
                sold_data[k] = active_trade[k]
        supabase.table("trades").insert(sold_data).execute()
        return True
    except Exception as e:
        print(f"[DB Error] update_trade_partial_sell failed: {e}")
        return False

def get_pending_sells():
    try:
        supabase = get_supabase()
        response = supabase.table("trades").select("*").eq("status", "pending_sell").execute()
        return response.data
    except Exception as e:
        print(f"[DB Error] get_pending_sells failed: {e}")
        return []

def get_bot_settings():
    try:
        supabase = get_supabase()
        response = supabase.table("bot_settings").select("*").eq("id", 1).execute()
        if response.data:
            return response.data[0]
    except Exception as e:
        print(f"[DB Error] get_bot_settings failed: {e}")
    # fail-closed: 설정을 읽지 못하면(=DB 장애, 거래 기록 불가) 신규 매수를 멈춘다. 매도 감시는 paused_tickers 만 사용.
    return {"global_pause": True, "paused_tickers": [], "_fetch_failed": True}


# ==========================================
# 시장별·모드별 신규 진입 ON/OFF + 실전 소액 캡 (sql/v8 bot_settings 컬럼)
# ==========================================
def market_toggle_columns(market):
    """시장 → (실전 토글 컬럼, 가상 토글 컬럼). 예: CRYPTO → ('crypto_live_enabled', 'crypto_virtual_enabled')."""
    m = market.lower()
    return f"{m}_live_enabled", f"{m}_virtual_enabled"


def market_entry_mode(settings, market, live_requested):
    """
    이번 회차 신규 진입(신규 매수·물타기)을 어떤 모드로 할지 결정한다.
    반환: 'live'(실주문) / 'virtual'(DB 가상 기록) / None(신규 진입 금지)

    - settings 조회 실패(_fetch_failed) → None (fail-closed)
    - v8 컬럼이 없으면(마이그레이션 전) True 로 간주 → 기존 동작 그대로
    - 실전 요청(LIVE_*=True) + 실전 OFF + 가상 ON → 'virtual': 실주문 없이 가상 기록으로 데이터 수집 계속
    - 시장 OFF 는 신규 진입만 막는다. 보유 포지션의 익절/손절 감시(bot_monitor)는 영향받지 않는다.
    """
    if not settings or settings.get("_fetch_failed"):
        return None
    live_col, virtual_col = market_toggle_columns(market)
    live_on = settings.get(live_col)
    virtual_on = settings.get(virtual_col)
    live_on = True if live_on is None else bool(live_on)
    virtual_on = True if virtual_on is None else bool(virtual_on)
    if live_requested and live_on:
        return "live"
    if virtual_on:
        return "virtual"
    return None


def _cap_value(raw, ceiling):
    """캡 컬럼 값 → None(제한 없음) 또는 0 이상 ceiling 이하 금액. 숫자가 아니면 0 (= 실주문 차단, fail-closed)."""
    if raw is None:
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if v != v or v < 0:
        return 0.0
    return min(v, ceiling)


def live_crypto_caps(settings):
    """대시보드 실전 소액 캡 → (1회 주문 상한, 실전 총 노출 상한). None 은 제한 없음. config 상한으로 클램프."""
    ceiling = float(getattr(config, "LIVE_CRYPTO_CAP_CEILING_KRW", 100_000_000))
    settings = settings or {}
    return (_cap_value(settings.get("live_crypto_max_order_krw"), ceiling),
            _cap_value(settings.get("live_crypto_max_exposure_krw"), ceiling))


def filter_trades_by_mode(trades, mode, market=None):
    """활성 거래 중 해당 모드(live=is_live True / virtual=False)·시장 것만."""
    want_live = mode == "live"
    return [t for t in (trades or [])
            if bool(t.get("is_live")) == want_live and (market is None or t.get("market") == market)]


def set_global_pause(paused=True, reason=None):
    """bot_settings.global_pause 전환. 성공 시 True. (긴급 정지용, last_error 컬럼에 사유 기록 시도)"""
    now = datetime.now(timezone.utc).isoformat()
    try:
        supabase = get_supabase()
        supabase.table("bot_settings").update({"global_pause": paused, "updated_at": now}).eq("id", 1).execute()
    except Exception as e:
        print(f"[DB Error] set_global_pause failed: {e}")
        return False
    if reason:
        try:
            supabase.table("bot_settings").update({"last_error": str(reason)[:500]}).eq("id", 1).execute()
        except Exception as e:
            print(f"[DB Error] set_global_pause last_error 기록 실패 (무시): {e}")
    return True

def update_live_capital(amount):
    try:
        supabase = get_supabase()
        supabase.table("bot_settings").update({"live_capital": amount}).eq("id", 1).execute()
    except Exception as e:
        print(f"[DB Error] update_live_capital failed: {e}")


def update_live_capital_breakdown(total: float, upbit: float, kis: float):
    """
    업비트와 한국투자증권 자산을 분리하여 DB에 저장합니다.
    total = upbit + kis 합산 총액
    upbit = 업비트 총 자산 (KRW + 코인 평가금액)
    kis   = 한국투자증권 총 자산 (예수금 + 주식 평가금액)
    """
    try:
        supabase = get_supabase()
        supabase.table("bot_settings").update({
            "live_capital": total,
            "upbit_capital": upbit,
            "kis_capital": kis,
            # DB 하트비트: bot_monitor 자산 동기화 스레드가 최소 5분마다 호출 → 피루/대시보드가 봇 생존 판단에 사용
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", 1).execute()
        return True
    except Exception as e:
        print(f"[DB Error] update_live_capital_breakdown failed: {e}")
        return False


# ==========================================
# 일일 손실 킬스위치
# ==========================================
KST = timezone(timedelta(hours=9))


def kst_day_start_utc(now=None):
    """KST 기준 오늘 00:00 을 UTC datetime 으로 반환."""
    now = now or datetime.now(timezone.utc)
    kst_now = now.astimezone(KST)
    return kst_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def trade_pnl_krw(row, fx=None):
    """청산 1건의 실현 손익(KRW). 미국 주식은 USD 손익 × 환율."""
    if fx is None:
        fx = getattr(config, 'USD_KRW_FALLBACK', 1350)
    try:
        pnl = (float(row.get("sell_price") or 0) - float(row.get("buy_price") or 0)) * float(row.get("quantity") or 0)
    except (TypeError, ValueError):
        return 0.0
    return pnl * fx if row.get("market") == "US" else pnl


def get_realized_pnl_since(since_utc, markets, fx=None):
    """since_utc 이후 청산(sold)된 거래의 실현 손익 합계(KRW). 조회 실패 시 None."""
    try:
        supabase = get_supabase()
        rows = (supabase.table("trades").select("market,buy_price,sell_price,quantity")
                .eq("status", "sold").gte("sell_time", since_utc.isoformat())
                .in_("market", list(markets)).execute().data)
    except Exception as e:
        print(f"[DB Error] get_realized_pnl_since failed: {e}")
        return None
    return sum(trade_pnl_krw(r, fx) for r in (rows or []))


def check_daily_loss_limit(portfolio_value, markets, limit_pct=None, now=None):
    """
    일일 손실 킬스위치. (blocked, today_pnl_krw, limit_krw) 반환.
    당일(KST) 실현 손익 <= -(portfolio_value × limit_pct) 이면 blocked=True.
    손익 조회에 실패하거나 기준 자산이 0 이하이면 fail-closed 로 blocked=True.
    """
    if limit_pct is None:
        limit_pct = getattr(config, 'DAILY_LOSS_LIMIT_PCT', 0.05)
    if not portfolio_value or portfolio_value <= 0:
        return True, None, 0.0
    limit_krw = portfolio_value * limit_pct
    pnl = get_realized_pnl_since(kst_day_start_utc(now), markets)
    if pnl is None:
        return True, None, limit_krw
    return pnl <= -limit_krw, pnl, limit_krw


# ==========================================
# 주간 브리핑 저장소 (sql/v7_security_rls_and_briefings.sql 의 weekly_briefings)
# ==========================================
def get_trades_sold_between(start_utc, end_utc):
    """기간 내 청산 거래 목록. 실패 시 None."""
    try:
        supabase = get_supabase()
        return (supabase.table("trades").select("*").eq("status", "sold")
                .gte("sell_time", start_utc.isoformat()).lt("sell_time", end_utc.isoformat())
                .order("sell_time").execute().data) or []
    except Exception as e:
        print(f"[DB Error] get_trades_sold_between failed: {e}")
        return None


def weekly_briefing_exists(week_key):
    """해당 주차 브리핑이 이미 저장됐으면 True, 없으면 False, 조회 실패(테이블 미생성 등) 시 None."""
    try:
        supabase = get_supabase()
        rows = supabase.table("weekly_briefings").select("id").eq("week_key", week_key).limit(1).execute().data
        return bool(rows)
    except Exception as e:
        print(f"[DB Error] weekly_briefing_exists failed: {e}")
        return None


def insert_weekly_briefing(record):
    try:
        supabase = get_supabase()
        supabase.table("weekly_briefings").insert(record).execute()
        return True
    except Exception as e:
        print(f"[DB Error] insert_weekly_briefing failed: {e}")
        return False


def insert_ai_log(ticker, reasoning, score=None, decision="AI_ANALYSIS", market="CRYPTO", tech_score=None,
                  ai_ratio=None, exit_profile=None, is_live=None):
    """
    AI 판단 기록. 반환: 새 ai_logs 행 id (응답에 없거나 실패면 None).

    v8 확장 컬럼(decision, market, tech_score, ai_ratio, exit_profile)을 함께 기록한다. 과거에는 decision 을 계산하고도
    저장하지 않았다. v8 SQL 적용 전 DB(PGRST204)면 기존 컬럼만으로 한 번 재시도한다.
    진입 게이트 결과(gate_result)·최종 점수·trade_id 는 매수 판단이 끝난 뒤 update_ai_log_gate 로 채운다.
    """
    if is_live is None:
        is_live = getattr(config, 'LIVE_CRYPTO', False) if market == "CRYPTO" else getattr(config, 'LIVE_STOCK', False)
    base = {
        "ticker": ticker,
        "message": reasoning,
        "score": score,
        "is_live": bool(is_live),
        "timestamp": datetime.now(timezone.utc).isoformat()
    }
    extended = {**base, "decision": decision, "market": market, "tech_score": tech_score,
                "ai_ratio": ai_ratio, "exit_profile": exit_profile}
    try:
        supabase = get_supabase()
        try:
            response = supabase.table("ai_logs").insert(extended).execute()
        except Exception as e:
            if not _is_missing_column_error(e):
                raise
            print(f"[DB] ai_logs v8 컬럼 없음 → 기존 형식으로 기록 ({e})")
            response = supabase.table("ai_logs").insert(base).execute()
        return _first_id(response)
    except Exception as e:
        print(f"[DB Error] insert_ai_log failed: {e}")
        return None


def update_ai_log_gate(log_id, gate_result, trade_id=None, final_score=None):
    """
    AI 로그에 진입 게이트 결과를 남긴다 (예: ENTERED, ENTERED_ADD, REJECTED_SCORE, REJECTED_EXPOSURE,
    REJECTED_CHASE, REJECTED_LIVE_CAP, ORDER_FAILED, DB_FAILED). 로그 id 가 없거나 v8 컬럼이 없으면 조용히 False.
    매매 흐름에 영향을 주지 않도록 예외를 밖으로 던지지 않는다.
    """
    if not log_id:
        return False
    payload = {"gate_result": gate_result}
    if trade_id is not None and trade_id is not True:
        payload["trade_id"] = trade_id
    if final_score is not None:
        payload["final_score"] = final_score
    try:
        supabase = get_supabase()
        supabase.table("ai_logs").update(payload).eq("id", log_id).execute()
        return True
    except Exception as e:
        if not _is_missing_column_error(e):
            print(f"[DB Error] update_ai_log_gate failed: {e}")
        return False

def update_active_trade_current_price(trade_id, current_price):
    try:
        supabase = get_supabase()
        supabase.table("trades").update({
            "current_price": current_price
        }).eq("id", trade_id).execute()
    except Exception as e:
        print(f"[DB Error] update_active_trade_current_price failed: {e}")

def get_unlearned_trades():
    """
    매도 완료된 내역 중 아직 자가 학습에 사용되지 않은 거래를 가져옵니다.
    """
    try:
        supabase = get_supabase()
        # is_learned 컬럼이 없는 경우를 대비해 에러 무시
        response = supabase.table("trades").select("*").eq("status", "sold").is_("is_learned", False).execute()
        return response.data
    except Exception as e:
        print(f"[DB Error] get_unlearned_trades failed: {e}")
        return []

def mark_trade_as_learned(trade_id):
    """
    학습이 완료된 거래 내역의 is_learned를 True로 변경합니다.
    """
    try:
        supabase = get_supabase()
        supabase.table("trades").update({"is_learned": True}).eq("id", trade_id).execute()
    except Exception as e:
        print(f"[DB Error] mark_trade_as_learned failed: {e}")

def update_peak_price(trade_id, peak_price):
    """
    1차 익절 후 최고가를 추적하여 DB에 저장합니다.
    트레일링 스탑이 이 최고가를 기준으로 동적으로 조정됩니다.
    """
    try:
        supabase = get_supabase()
        supabase.table("trades").update({
            "peak_price": peak_price
        }).eq("id", trade_id).execute()
    except Exception as e:
        print(f"[DB Error] update_peak_price failed: {e}")

def update_trade_stop_loss(trade_id, new_stop_loss):
    """
    동적 트레일링 스탑: 최고가가 갱신될 때마다 손절가도 함께 끌어올립니다.
    """
    try:
        supabase = get_supabase()
        supabase.table("trades").update({
            "stop_loss": new_stop_loss
        }).eq("id", trade_id).execute()
    except Exception as e:
        print(f"[DB Error] update_trade_stop_loss failed: {e}")

