"""
AutoQuant 2.0 실거래 동일 규칙 오프라인 시뮬레이터 (P1)

목적
  현재 운영 봇(bot_crypto / bot_stock / bot_monitor)의 진입·청산 규칙을 일봉 데이터로 재현해
  "방어는 되는데 수익이 안 나는" 원인(청산 구조의 손익비)을 포지션 단위로 측정한다.
  P2 에서는 ExitParams / EntryParams 만 바꿔 A/B 테스트한다.

격리 원칙
  - 운영 코드는 import 만 한다(evaluate_score, calc_position_krw, 지표 함수, config 상수). 수정하지 않는다.
  - .env 를 읽지 않는다: config 를 import 할 때 dotenv 를 no-op 으로 대체 → API 키가 비어 있고 LIVE_* 는 False.
  - Supabase / 업비트 인증 API / KIS / Gemini 를 호출하지 않는다. 시세는 업비트 공개 캔들 API 와 yfinance 만 사용.

재현하는 운영 규칙 (2026-12 기준 코드)
  진입 (signal: t일 종가, fill: 해당 종목의 다음 거래일 시가)
    - 기술 점수 evaluate_score >= 10 (점수순 정렬, 10 미만이 나오면 탐색 종료), 종목당 AI 평가 상위 3개 제한
    - AI(Gemini/LSTM) 게이트는 재현 불가(비결정적·사후 지식 오염) → '승인 가정'(점수 ai_score_assumed, 비중 ai_ratio_assumed)
    - 코인: BTC 종가 > EMA20 × (1 + BTC_REGIME_BUFFER) 일 때만, 7일 상승률 25% 초과 차단,
            당일 매도 종목 재진입 차단(24h), 하루 신규 진입 MAX_NEW_CRYPTO_PER_DAY, 최대 MAX_CRYPTO_POSITIONS
    - 주식: 지수 EMA20 괴리 레짐(1.0 / 0.5 / 0.0), 가중 슬롯(무손실 0.5) MAX_STOCK_POSITIONS / 하드캡 7
    - 공통: 손실 청산 후 COOLDOWN_DAYS 재진입 금지, 총 투자 비중 MAX_TOTAL_EXPOSURE_PCT, 물타기(-3%, 한도 4.05×기본금),
            일일 손실 킬스위치 DAILY_LOSS_LIMIT_PCT, 시가가 신호 종가 대비 +1.5% 초과면 추격 매수 취소
    - 매수금: calc_position_krw(가상 총자산, AI 비중, 레짐 배율) 그대로 사용 (가상 총자산 = 시드 + 누적 실현손익)
  청산 (exit_step: bot_monitor.check_active_trades 의 판정 순서를 가격 레벨 단위로 재현)
    - +7% 본전 스탑 → +9% 25% 조기 익절(잔량 손절선 본전 이상) → 목표가(buy + 3×ATR) 30% 분할 익절,
      잔량 목표가 = 가격 + (가격 - 매수가) × 1.5, 손절선 = 매수가 → 고점 대비 -10% 트레일링 → 목표가 재도달/손절선 이탈 시 전량
    - 손절선 = max(매수가 - 1×ATR, 매수가 × (1 - 7%)) (하드 손절 -7%)

보수적 체결 규칙
  - 봉 내부 경로: 양봉 O→L→H→C, 음봉 O→H→L→C. 각 구간에서 넘는 가격 레벨마다 운영 감시 로직(_tick)을 실행.
  - 시가 갭: 시가에서 먼저 판정 (갭 하락으로 손절선 아래면 시가 체결).
  - 한 봉에서 기존 손절선과 익절 레벨(조기 익절/목표가)에 모두 닿으면 무조건 손절 먼저.
  - 수수료·슬리피지 편도 반영 (시장별 수수료, 국내 매도 거래세, slippage 기본 0.1%).

실행 예
  python -m backtesting.live_sim --start 2026-10-09 --end 2026-12-09 --universe season2
  python -m backtesting.live_sim --start 2025-01-01 --end 2026-12-09 --universe config --crypto-top 30 --json out.json
"""
import argparse
import json
import os
import sys
import time
import types
from dataclasses import dataclass, field, asdict, replace, fields as dc_fields
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _import_config_without_env():
    """config 를 .env 없이 import (dotenv.load_dotenv 를 일시적으로 no-op 으로 대체)."""
    if "config" in sys.modules:
        return sys.modules["config"]
    real = sys.modules.get("dotenv")
    stub = types.ModuleType("dotenv")
    stub.load_dotenv = lambda *a, **k: False
    sys.modules["dotenv"] = stub
    try:
        import config as _config
    finally:
        if real is not None:
            sys.modules["dotenv"] = real
        else:
            sys.modules.pop("dotenv", None)
    return _config


config = _import_config_without_env()
from market.technical_indicators import (  # noqa: E402  (운영 지표·점수 함수 재사용)
    calculate_ema, calculate_rsi, calculate_macd, calculate_atr, evaluate_score,
)
from infra.db_client import calc_position_krw  # noqa: E402  (운영 매수금 산정 재사용, DB 호출 없음)

# ==========================================
# 청산 상태 머신
# ==========================================
R_EARLY = "조기 중간 익절"
R_FIRST = "1차 목표가 분할 익절"
R_FINAL = "최종 목표가 전량 익절"
R_STOP = "안전 손절"
R_BE = "본전 스탑"
R_TRAIL = "트레일링 스탑"
R_END = "기간 종료 청산"


@dataclass(frozen=True)
class ExitParams:
    """청산 규칙 파라미터. 기본값 = 현행 운영 규칙. None 이면 해당 규칙 비활성."""
    be_trigger_pct: Optional[float] = 7.0      # 수익률 +N% 도달 시 손절선을 매수가로 (본전 스탑)
    be_only_after_partial: bool = False        # True 면 분할 익절 이후에만 본전 스탑 (P2 실험용)
    early_tp_pct: Optional[float] = getattr(config, "EARLY_TP_PCT", 9.0)
    early_tp_ratio: float = getattr(config, "EARLY_TP_RATIO", 0.25)
    first_tp_ratio: float = 0.30               # 목표가 도달 시 분할 매도 비율
    target_raise_mult: float = 1.5             # 잔량 목표가 = 가격 + (가격 - 매수가) × mult
    trailing_pct: Optional[float] = 0.10       # 고점 대비 -10% 트레일링 (분할 익절 이후)
    trailing_atr_mult: Optional[float] = None  # 설정 시 고점 - ATR × mult 트레일링 (trailing_pct 보다 우선, P2 실험용)


@dataclass(frozen=True)
class EntryParams:
    atr_tp_mult: float = config.ATR_TAKE_PROFIT_MULT
    atr_sl_mult: float = config.ATR_STOP_LOSS_MULT
    max_loss_pct: float = config.MAX_LOSS_PCT


@dataclass(frozen=True)
class Bar:
    open: float
    high: float
    low: float
    close: float
    atr: Optional[float] = None
    day: Optional[date] = None


@dataclass(frozen=True)
class Position:
    """운영 trades 행의 청산 판정에 필요한 필드. invested 는 종목 통화 기준(미국 주식 USD)."""
    ticker: str
    market: str
    qty: float
    buy_price: float
    invested: float
    target: float
    stop: float
    peak: float = 0.0
    partial_sold: bool = False
    atr: float = 0.0


@dataclass(frozen=True)
class Fill:
    reason: str
    qty: float
    price: float          # 비용 반영 전 체결 레벨
    closes: bool          # True 면 포지션 전량 종료


_POSITION_FIELDS = [f.name for f in dc_fields(Position)]


def initial_levels(price, atr, ep: EntryParams = EntryParams()):
    """운영 bot_crypto/bot_stock 과 동일한 목표가·손절가."""
    target = price + atr * ep.atr_tp_mult
    stop_atr = price - atr * ep.atr_sl_mult
    stop_cap = price * (1 - ep.max_loss_pct)
    stop = max(stop_atr, stop_cap)
    if stop >= price:
        stop = stop_cap
    return target, stop


def _trail_level(peak, atr, p: ExitParams):
    if p.trailing_atr_mult is not None and atr:
        return peak - atr * p.trailing_atr_mult
    if p.trailing_pct is not None:
        return peak * (1 - p.trailing_pct)
    return None


def _loss_reason(st):
    if st["partial_sold"]:
        return R_TRAIL
    if st["stop"] >= st["buy_price"] * (1 - 1e-9):
        return R_BE
    return R_STOP


def _sell_partial(st, ratio, price, reason, fills):
    q = st["qty"] * ratio
    fills.append(Fill(reason, q, price, False))
    st["qty"] -= q
    st["invested"] *= (1 - ratio)
    st["partial_sold"] = True


def _tick(st, price, p: ExitParams, fills, atr):
    """bot_monitor.check_active_trades 의 한 번 감시(현재가 = price)와 같은 판정."""
    buy = st["buy_price"]
    pnl = (price - buy) / buy * 100
    if (p.be_trigger_pct is not None and pnl >= p.be_trigger_pct and st["stop"] < buy
            and (st["partial_sold"] or not p.be_only_after_partial)):
        st["stop"] = buy
    partial = st["partial_sold"]
    target = st["target"]
    stop = st["stop"]
    is_first = price >= target and not partial
    is_final = price >= target and partial
    is_loss = price <= stop

    if (p.early_tp_pct is not None and pnl >= p.early_tp_pct and not partial
            and price < target and not is_loss):
        _sell_partial(st, p.early_tp_ratio, price, R_EARLY, fills)
        st["stop"] = max(stop, buy)
        st["peak"] = price
        return
    if is_first:
        _sell_partial(st, p.first_tp_ratio, price, R_FIRST, fills)
        st["target"] = price + (price - buy) * p.target_raise_mult
        st["stop"] = buy
        st["peak"] = price
    elif partial and not is_final and not is_loss:
        peak = st["peak"] or price
        if price > peak:
            peak = price
            ts = _trail_level(peak, atr, p)
            if ts is not None and ts > st["stop"]:
                st["stop"] = ts
        st["peak"] = peak
    elif is_final or is_loss:
        fills.append(Fill(R_FINAL if is_final else _loss_reason(st), st["qty"], price, True))
        st["qty"] = 0.0
        st["closed"] = True


def _next_profit_level(st, p: ExitParams):
    """이번 봉에서 매도를 일으킬 가장 가까운 익절 레벨 (손절-익절 동시 터치 판정용)."""
    levels = [st["target"]]
    if p.early_tp_pct is not None and not st["partial_sold"]:
        lv = st["buy_price"] * (1 + p.early_tp_pct / 100)
        if lv < st["target"]:
            levels.append(lv)
    return min(levels)


def _move_up(st, a, b, p, fills, atr):
    for _ in range(50):
        levels = []
        buy = st["buy_price"]
        if (p.be_trigger_pct is not None and st["stop"] < buy
                and (st["partial_sold"] or not p.be_only_after_partial)):
            levels.append(buy * (1 + p.be_trigger_pct / 100))
        if p.early_tp_pct is not None and not st["partial_sold"]:
            lv = buy * (1 + p.early_tp_pct / 100)
            if lv < st["target"]:
                levels.append(lv)
        levels.append(st["target"])
        crossed = [lv for lv in levels if a < lv <= b]
        if not crossed:
            break
        lv = min(crossed)
        _tick(st, lv, p, fills, atr)
        if st.get("closed"):
            return
        a = lv
    _tick(st, b, p, fills, atr)


def _move_down(st, a, b, p, fills, atr):
    if b <= st["stop"] < a:
        _tick(st, st["stop"], p, fills, atr)


def exit_step(position: Position, bar: Bar, params: Optional[ExitParams] = None) -> Tuple[Optional[Position], List[Fill]]:
    """
    순수 함수: 보유 포지션 + 일봉 1개 → (갱신된 포지션 또는 전량 청산 시 None, 체결 목록).
    체결 가격은 비용 반영 전 레벨 가격이다(수수료·슬리피지는 엔진이 적용).
    """
    p = params or ExitParams()
    st = asdict(position)
    st["closed"] = False
    atr = bar.atr if bar.atr else position.atr
    fills: List[Fill] = []

    _tick(st, bar.open, p, fills, atr)                       # 시가(갭) 판정
    if not st["closed"]:
        stop0 = st["stop"]
        if bar.low <= stop0 and bar.high >= _next_profit_level(st, p):
            _tick(st, stop0, p, fills, atr)                   # 손절·익절 동시 터치 → 손절 우선
        else:
            path = [bar.low, bar.high] if bar.close >= bar.open else [bar.high, bar.low]
            path.append(bar.close)
            cur = bar.open
            for nxt in path:
                if st["closed"]:
                    break
                if nxt > cur:
                    _move_up(st, cur, nxt, p, fills, atr)
                elif nxt < cur:
                    _move_down(st, cur, nxt, p, fills, atr)
                cur = nxt
    if st["closed"]:
        return None, fills
    return Position(**{k: st[k] for k in _POSITION_FIELDS}), fills


# ==========================================
# 데이터 수집 (공개 시세만)
# ==========================================
UPBIT_URL = "https://api.upbit.com/v1"


def fetch_upbit_daily(market, start: date, end: date, session=None, sleep_sec=0.15, max_pages=40):
    """
    업비트 공개 일봉 API 를 `to` 파라미터로 페이지네이션해 [start, end] 구간(UTC 일자 기준)을 수집.
    반환: [{date, open, high, low, close, volume}] 오래된 순.
    """
    import requests
    s = session or requests
    if not market.startswith("KRW-"):
        market = f"KRW-{market}"
    to = (end + timedelta(days=1)).strftime("%Y-%m-%d 00:00:00")   # exclusive, UTC
    rows = {}
    for _ in range(max_pages):
        res = None
        for attempt in range(4):
            res = s.get(f"{UPBIT_URL}/candles/days", params={"market": market, "count": 200, "to": to}, timeout=10)
            if getattr(res, "status_code", 200) == 429:
                time.sleep(1.0 + attempt)
                continue
            break
        if res is None or not res.ok:
            break
        data = res.json()
        if not data:
            break
        for c in data:
            d = date.fromisoformat(c["candle_date_time_utc"][:10])
            rows[d] = {"date": d, "open": float(c["opening_price"]), "high": float(c["high_price"]),
                       "low": float(c["low_price"]), "close": float(c["trade_price"]),
                       "volume": float(c.get("candle_acc_trade_volume", 0) or 0)}
        oldest = data[-1]["candle_date_time_utc"]
        if len(data) < 200 or date.fromisoformat(oldest[:10]) <= start:
            break
        to = oldest.replace("T", " ")
        if sleep_sec:
            time.sleep(sleep_sec)
    return [rows[d] for d in sorted(rows) if start <= d <= end]


def fetch_upbit_top_markets(n=30):
    """현재 24h 거래대금 상위 KRW 마켓 (운영 get_top_volume_coins 와 같은 기준, 생존 편향 주의)."""
    import requests
    mk = requests.get(f"{UPBIT_URL}/market/all", timeout=10).json()
    krw = [m["market"] for m in mk if m["market"].startswith("KRW-")]
    tk = requests.get(f"{UPBIT_URL}/ticker", params={"markets": ",".join(krw)}, timeout=10).json()
    tk.sort(key=lambda x: x["acc_trade_price_24h"], reverse=True)
    return [t["market"] for t in tk[:n]]


def fetch_yf_daily(symbols, start: date, end: date):
    """yfinance 일봉(운영과 같이 auto_adjust 기본값). 반환: {symbol: rows}."""
    import yfinance as yf
    import pandas as pd
    out = {}
    if not symbols:
        return out
    df = yf.download(list(symbols), start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
                     interval="1d", group_by="ticker", progress=False, threads=True)
    for sym in symbols:
        try:
            sub = df[sym] if isinstance(df.columns, pd.MultiIndex) else df
        except KeyError:
            continue
        sub = sub.dropna(subset=["Open", "High", "Low", "Close"])
        rows = [{"date": idx.date(), "open": float(r["Open"]), "high": float(r["High"]),
                 "low": float(r["Low"]), "close": float(r["Close"]), "volume": float(r.get("Volume", 0) or 0)}
                for idx, r in sub.iterrows()]
        if rows:
            out[sym] = rows
    return out


# ==========================================
# 종목 데이터 + 지표
# ==========================================
class Instrument:
    def __init__(self, market, ticker, name, rows):
        import pandas as pd
        self.market = market
        self.ticker = ticker
        self.name = name
        df = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
        c = df["close"]
        df["ema20"] = calculate_ema(c, 20)
        df["ema50"] = calculate_ema(c, 50)
        df["ema120"] = calculate_ema(c, 120)
        df["rsi"] = calculate_rsi(c, 14)
        _, _, df["macd_hist"] = calculate_macd(c)
        df["atr"] = calculate_atr(df["high"], df["low"], c, 14)
        df["gain7"] = c / c.shift(7) - 1
        self.df = df
        self.rows = df.to_dict("records")
        self.index = {r["date"]: i for i, r in enumerate(self.rows)}

    def bar(self, d) -> Optional[Bar]:
        i = self.index.get(d)
        if i is None:
            return None
        r = self.rows[i]
        atr = r["atr"] if r["atr"] == r["atr"] else None
        return Bar(r["open"], r["high"], r["low"], r["close"], atr, day=d)

    def signal(self, d):
        """t일 종가 기준 evaluate_score. 운영과 같이 히스토리 120개 미만이면 후보 제외."""
        i = self.index.get(d)
        if i is None or i + 1 < 120:
            return None
        r = self.rows[i]
        vals = [r["ema20"], r["ema50"], r["ema120"], r["rsi"], r["macd_hist"], r["atr"]]
        if any(v != v for v in vals):
            return None
        score, reason, ratio, atr = evaluate_score(r["close"], r["ema20"], r["ema50"], r["ema120"],
                                                   r["rsi"], r["macd_hist"], r["atr"])
        g7 = r["gain7"] if r["gain7"] == r["gain7"] else 0.0
        c = r["close"]
        if c > r["ema20"] > r["ema50"] > r["ema120"]:
            trend = "full"            # 완전 정배열 (+5)
        elif c > r["ema50"]:
            trend = "partial"         # EMA50 위 단기 반등 (+2)
        elif c < r["ema120"]:
            trend = "down"            # 역배열 (-2)
        else:
            trend = "mixed"
        return {"score": score, "reason": reason, "ratio": ratio, "atr": float(atr),
                "close": c, "gain7": g7, "trend": trend, "dist_ema20": c / r["ema20"] - 1,
                "rsi": r["rsi"], "macd_hist": r["macd_hist"]}


class RegimeSeries:
    """지수 종가 + EMA20 (as-of 조회)."""

    def __init__(self, rows):
        import pandas as pd
        df = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
        df["ema20"] = calculate_ema(df["close"], 20)
        self.dates = list(df["date"])
        self.close = list(df["close"])
        self.ema20 = list(df["ema20"])
        self.n = list(range(1, len(df) + 1))

    def gap_asof(self, d):
        import bisect
        i = bisect.bisect_right(self.dates, d) - 1
        if i < 0 or self.n[i] < 25:
            return None
        return self.close[i] / self.ema20[i] - 1


def btc_multiplier(btc: Optional[RegimeSeries], d, buffer: Optional[float] = None,
                   reduced_floor: Optional[float] = None, reduced_mult: float = 0.5):
    """운영: BTC 종가가 EMA20 × (1 + buffer) 초과면 1.0, 아니면 0.0 (차단).

    reduced_floor 를 주면(P3 실험용) reduced_floor < gap <= buffer 구간은 reduced_mult 로 축소 진입.
    """
    if btc is None:
        return 1.0                       # 운영: 조회 실패 시 1.0 (fail-open)
    gap = btc.gap_asof(d)
    if gap is None:
        return 1.0
    buf = getattr(config, "BTC_REGIME_BUFFER", 0.015) if buffer is None else buffer
    if gap > buf:
        return 1.0
    if reduced_floor is not None and gap > reduced_floor:
        return reduced_mult
    return 0.0


def stock_regime_multiplier(series: List[RegimeSeries], d):
    gaps = [g for g in (s.gap_asof(d) for s in series) if g is not None]
    if not gaps:
        return 1.0                       # 운영: 지수 조회 실패 시 1.0
    worst = min(gaps)
    if worst >= config.STOCK_REGIME_FULL_GAP:
        return 1.0
    if worst >= config.STOCK_REGIME_BLOCK_GAP:
        return config.STOCK_REGIME_REDUCED_MULT
    return 0.0


# ==========================================
# 시뮬레이션 엔진
# ==========================================
MARKETS = ("KR", "US", "CRYPTO")
DEFAULT_FEE = {"CRYPTO": 0.0005, "KR": 0.00015, "US": 0.001}   # 편도 수수료 (근사치, 파라미터)
DEFAULT_SELL_TAX = {"KR": 0.0020}                               # 국내 주식 매도 거래세 (근사치)


@dataclass
class SimConfig:
    start: date
    end: date
    initial_capital: float = config.INITIAL_VIRTUAL_BUDGET
    exit_params: ExitParams = ExitParams()
    entry_params: EntryParams = EntryParams()
    fee: Dict[str, float] = field(default_factory=lambda: dict(DEFAULT_FEE))
    sell_tax: Dict[str, float] = field(default_factory=lambda: dict(DEFAULT_SELL_TAX))
    slippage: float = 0.001
    fx: float = getattr(config, "USD_KRW_FALLBACK", 1350)
    ai_score_assumed: int = 10       # AI 게이트 '승인 가정' (재현 불가 구간)
    ai_ratio_assumed: float = 1.0
    ai_eval_limit: int = 3
    chase_limit: float = 1.015       # 시가 > 신호 종가 × 1.015 → 추격 매수 취소
    be_band_pct: float = 0.5         # |포지션 수익률| <= 0.5% 를 본전으로 분류
    close_open_at_end: bool = True
    # --- 실험용 (기본값 = 운영 규칙) ---
    exit_params_by_market: Dict[str, ExitParams] = field(default_factory=dict)    # 시장별 청산 규칙 (없으면 exit_params)
    entry_params_by_market: Dict[str, EntryParams] = field(default_factory=dict)  # 시장별 목표가/손절 폭 (하드캡 포함)
    min_tech_score: Dict[str, int] = field(default_factory=lambda: {"KR": 10, "US": 10, "CRYPTO": 10})
    gain7_limit: Optional[float] = config.ENTRY_BLOCK_7D_GAIN_PCT   # 코인 7일 상승률 진입 차단 (None = 해제)
    btc_buffer: float = getattr(config, "BTC_REGIME_BUFFER", 0.015)
    btc_reduced_floor: Optional[float] = None    # 설정 시 floor < gap <= buffer 는 축소 진입
    btc_reduced_mult: float = 0.5


@dataclass
class PositionRecord:
    ticker: str
    market: str
    entry_date: date
    entry_price: float
    initial_stop: float
    initial_target: float
    qty_bought: float = 0.0
    cost_krw: float = 0.0
    proceeds_krw: float = 0.0
    cost_basis_native: float = 0.0    # 보유 수량의 비용(수수료 포함) 잔액
    adds: int = 0
    mfe_pct: float = 0.0
    mae_pct: float = 0.0
    fills: list = field(default_factory=list)
    exit_date: Optional[date] = None
    exit_reason: Optional[str] = None

    @property
    def pnl_krw(self):
        return self.proceeds_krw - self.cost_krw

    @property
    def ret_pct(self):
        return self.pnl_krw / self.cost_krw * 100 if self.cost_krw else 0.0

    @property
    def risk_pct(self):
        return (self.entry_price - self.initial_stop) / self.entry_price * 100

    @property
    def r_multiple(self):
        return self.ret_pct / self.risk_pct if self.risk_pct > 0 else 0.0


@dataclass
class Order:
    inst: "Instrument"
    signal_date: date
    signal_close: float
    atr: float
    invest_native: float
    is_add: bool


class Simulator:
    def __init__(self, instruments: List[Instrument], cfg: SimConfig,
                 btc: Optional[RegimeSeries] = None, stock_regime: Optional[Dict[str, List[RegimeSeries]]] = None):
        self.insts = instruments
        self.cfg = cfg
        self.btc = btc
        self.stock_regime = stock_regime or {}
        self.open: Dict[Tuple[str, str], Tuple[Position, PositionRecord]] = {}
        self.pending: List[Order] = []
        self.closed: List[PositionRecord] = []
        self.realized_krw = 0.0
        self.cash = cfg.initial_capital
        self.equity_curve: List[Tuple[date, float]] = []
        self.last_close: Dict[Tuple[str, str], float] = {}
        self.last_sell: Dict[Tuple[str, str], date] = {}
        self.loss_cooldown: Dict[Tuple[str, str], date] = {}
        self.realized_by_day: Dict[Tuple[date, str], float] = {}
        self.new_crypto_by_day: Dict[date, int] = {}
        self.stats = {"chase_cancel": 0, "signals": 0, "orders": 0, "adds": 0, "killswitch_days": 0,
                      "regime_block_days": {"CRYPTO": 0, "KR": 0, "US": 0}, "regime_reduced_days": {"CRYPTO": 0}}
        self.realized_by_market: Dict[str, float] = {m: 0.0 for m in MARKETS}
        self.market_curve: Dict[str, List[float]] = {m: [] for m in MARKETS}   # 시장별 (실현 + 미실현) 손익

    # ---------- helpers ----------
    def _xp(self, market) -> ExitParams:
        return self.cfg.exit_params_by_market.get(market, self.cfg.exit_params)

    def _ep(self, market) -> EntryParams:
        return self.cfg.entry_params_by_market.get(market, self.cfg.entry_params)

    def _fxm(self, market):
        return self.cfg.fx if market == "US" else 1.0

    def _group(self, market):
        return "CRYPTO" if market == "CRYPTO" else "STOCK"

    def portfolio_value(self):
        """운영 get_portfolio_value: 시드 + 누적 실현손익 (최소 시드의 10%)."""
        return max(self.cfg.initial_capital + self.realized_krw, self.cfg.initial_capital * 0.1)

    def _held(self, market, ticker):
        return self.open.get((market, ticker))

    def _pending_for(self, market, ticker):
        return any(o.inst.market == market and o.inst.ticker == ticker for o in self.pending)

    def _invested_krw(self):
        tot = sum(pos.invested * self._fxm(pos.market) for pos, _ in self.open.values())
        tot += sum(o.invest_native * self._fxm(o.inst.market) for o in self.pending)
        return tot

    # ---------- fills ----------
    def _buy(self, order: Order, bar: Bar):
        m = order.inst.market
        key = (m, order.inst.ticker)
        if bar.open > order.signal_close * self.cfg.chase_limit:
            self.stats["chase_cancel"] += 1
            return
        price = bar.open * (1 + self.cfg.slippage)
        fee = self.cfg.fee.get(m, 0.0)
        qty = order.invest_native / (price * (1 + fee))
        cost_native = qty * price * (1 + fee)
        invested = qty * price
        self.cash -= cost_native * self._fxm(m)
        held = self.open.get(key)
        if held and order.is_add:
            pos, rec = held
            new_qty = pos.qty + qty
            new_inv = pos.invested + invested
            avg = new_inv / new_qty
            target, stop = initial_levels(avg, order.atr, self._ep(m))
            pos = replace(pos, qty=new_qty, invested=new_inv, buy_price=avg, target=target, stop=stop, atr=order.atr)
            rec.adds += 1
            self.stats["adds"] += 1
        else:
            target, stop = initial_levels(price, order.atr, self._ep(m))
            pos = Position(order.inst.ticker, m, qty, price, invested, target, stop, atr=order.atr)
            rec = PositionRecord(order.inst.ticker, m, bar.day, price, stop, target)
        rec.qty_bought += qty
        rec.cost_krw += cost_native * self._fxm(m)
        rec.cost_basis_native += cost_native
        self.open[key] = (pos, rec)

    def _apply_fills(self, key, pos_before: Position, rec: PositionRecord, fills: List[Fill], d: date):
        m = pos_before.market
        fee = self.cfg.fee.get(m, 0.0) + self.cfg.sell_tax.get(m, 0.0)
        qty_held = pos_before.qty
        for f in fills:
            px = f.price * (1 - self.cfg.slippage)
            proceeds = f.qty * px * (1 - fee)
            basis = rec.cost_basis_native * (f.qty / qty_held) if qty_held > 0 else 0.0
            rec.cost_basis_native -= basis
            qty_held -= f.qty
            pnl_krw = (proceeds - basis) * self._fxm(m)
            rec.proceeds_krw += proceeds * self._fxm(m)
            self.cash += proceeds * self._fxm(m)
            self.realized_krw += pnl_krw
            self.realized_by_market[m] = self.realized_by_market.get(m, 0.0) + pnl_krw
            gk = (d, self._group(m))
            self.realized_by_day[gk] = self.realized_by_day.get(gk, 0.0) + pnl_krw
            rec.fills.append({"date": d.isoformat(), "reason": f.reason, "qty": f.qty, "price": f.price,
                              "buy_price": pos_before.buy_price})
            self.last_sell[key] = d
            if f.price < pos_before.buy_price:       # 운영: sell_price < buy_price 인 청산 → 손절 쿨다운
                self.loss_cooldown[key] = d + timedelta(days=getattr(config, "COOLDOWN_DAYS", 7))
            if f.closes:
                rec.exit_date = d
                rec.exit_reason = f.reason

    def _process_exits(self, d):
        for key in list(self.open):
            pos, rec = self.open[key]
            inst = self._inst_by_key[key]
            bar = inst.bar(d)
            if bar is None:
                continue
            rec.mfe_pct = max(rec.mfe_pct, (bar.high / pos.buy_price - 1) * 100)
            rec.mae_pct = min(rec.mae_pct, (bar.low / pos.buy_price - 1) * 100)
            new_pos, fills = exit_step(pos, bar, self._xp(pos.market))
            if fills:
                self._apply_fills(key, pos, rec, fills, d)
            if new_pos is None:
                del self.open[key]
                self.closed.append(rec)
            else:
                self.open[key] = (new_pos, rec)

    def _mark_to_market(self, d):
        for inst in self.insts:
            b = inst.bar(d)
            if b is not None:
                self.last_close[(inst.market, inst.ticker)] = b.close
        mv = 0.0
        unreal = {m: 0.0 for m in MARKETS}
        for key, (pos, rec) in self.open.items():
            px = self.last_close.get(key, pos.buy_price)
            fx = self._fxm(pos.market)
            mv += pos.qty * px * fx
            unreal[pos.market] = unreal.get(pos.market, 0.0) + (pos.qty * px - rec.cost_basis_native) * fx
        self.equity_curve.append((d, self.cash + mv))
        for m in MARKETS:
            self.market_curve[m].append(self.realized_by_market.get(m, 0.0) + unreal.get(m, 0.0))

    # ---------- signals ----------
    def _kill_switch(self, d, group, pv):
        loss = self.realized_by_day.get((d, group), 0.0)
        return loss <= -pv * getattr(config, "DAILY_LOSS_LIMIT_PCT", 0.05)

    def _can_add(self, pos: Position, sig, invest_native, market):
        if sig["close"] > pos.buy_price * 0.97:
            return False
        base = config.INVEST_AMOUNT_USD if market == "US" else config.INVEST_AMOUNT_KRW
        return pos.invested + invest_native <= base * (config.MAX_ADDITIONAL_BUYS + 1.05)

    def _signals_crypto(self, d):
        cands = [(i, i.signal(d)) for i in self.insts if i.market == "CRYPTO"]
        cands = [(i, s) for i, s in cands if s is not None]
        if not cands:
            return
        pv = self.portfolio_value()
        mult = btc_multiplier(self.btc, d, self.cfg.btc_buffer, self.cfg.btc_reduced_floor, self.cfg.btc_reduced_mult)
        if mult <= 0:
            self.stats["regime_block_days"]["CRYPTO"] += 1
            return
        if mult < 1.0:
            self.stats["regime_reduced_days"]["CRYPTO"] += 1
        if self._kill_switch(d, "CRYPTO", pv):
            self.stats["killswitch_days"] += 1
            return
        cands.sort(key=lambda x: x[1]["score"], reverse=True)
        ai_eval = 0
        for inst, sig in cands:
            held = self._held("CRYPTO", inst.ticker)
            n_crypto = sum(1 for k in self.open if k[0] == "CRYPTO") + \
                sum(1 for o in self.pending if o.inst.market == "CRYPTO" and not o.is_add)
            if n_crypto >= config.MAX_CRYPTO_POSITIONS:
                break
            if sig["score"] < self.cfg.min_tech_score.get("CRYPTO", 10):
                break
            if self.cfg.gain7_limit is not None and sig["gain7"] > self.cfg.gain7_limit:
                continue
            if self.last_sell.get(("CRYPTO", inst.ticker)) == d:          # 24h 재진입 쿨다운 근사
                continue
            if self.loss_cooldown.get(("CRYPTO", inst.ticker), date.min) > d:
                continue
            if not held and self.new_crypto_by_day.get(d, 0) >= config.MAX_NEW_CRYPTO_PER_DAY:
                break
            if ai_eval >= self.cfg.ai_eval_limit:
                break
            ai_eval += 1
            self.stats["signals"] += 1
            if sig["score"] + self.cfg.ai_score_assumed < 14 or self.cfg.ai_score_assumed < 4:
                continue
            invest = calc_position_krw(pv, self.cfg.ai_ratio_assumed, mult)
            if self._invested_krw() + invest > pv * config.MAX_TOTAL_EXPOSURE_PCT:
                continue
            if self._pending_for("CRYPTO", inst.ticker):
                continue
            if held:
                if not self._can_add(held[0], sig, invest, "CRYPTO"):
                    continue
            self.pending.append(Order(inst, d, sig["close"], sig["atr"], invest, bool(held)))
            self.stats["orders"] += 1
            if not held:
                self.new_crypto_by_day[d] = self.new_crypto_by_day.get(d, 0) + 1

    def _stock_slots(self):
        raw, weighted = 0, 0.0
        w = config.STOCK_RISKFREE_SLOT_WEIGHT
        for (m, _t), (pos, _r) in self.open.items():
            if m not in ("KR", "US"):
                continue
            raw += 1
            weighted += w if (pos.partial_sold and pos.stop >= pos.buy_price > 0) else 1.0
        for o in self.pending:
            if o.inst.market in ("KR", "US") and not o.is_add:
                raw += 1
                weighted += 1.0
        return raw, weighted

    def _signals_stock(self, d, market):
        cands = [(i, i.signal(d)) for i in self.insts if i.market == market]
        cands = [(i, s) for i, s in cands if s is not None]
        if not cands:
            return
        mult = stock_regime_multiplier(self.stock_regime.get(market, []), d)
        if mult <= 0:
            self.stats["regime_block_days"][market] += 1
            return
        pv = self.portfolio_value()
        if self._kill_switch(d, "STOCK", pv):
            self.stats["killswitch_days"] += 1
            return
        cands.sort(key=lambda x: x[1]["score"], reverse=True)
        ai_eval = 0
        for inst, sig in cands:
            raw, weighted = self._stock_slots()
            if raw >= config.MAX_STOCK_POSITIONS_HARD or weighted >= config.MAX_STOCK_POSITIONS:
                break
            if sig["score"] < self.cfg.min_tech_score.get(market, 10):
                break
            if self.loss_cooldown.get((market, inst.ticker), date.min) > d:
                continue
            if ai_eval >= self.cfg.ai_eval_limit:
                break
            ai_eval += 1
            self.stats["signals"] += 1
            if sig["score"] + self.cfg.ai_score_assumed < 14 or self.cfg.ai_score_assumed < 4:
                continue
            position_krw = calc_position_krw(pv, self.cfg.ai_ratio_assumed)
            if mult < 1.0:
                position_krw *= mult
            if self._invested_krw() + position_krw > pv * config.MAX_TOTAL_EXPOSURE_PCT:
                continue
            invest = position_krw if market == "KR" else position_krw / 1350   # 운영과 동일한 고정 환산
            if self._pending_for(market, inst.ticker):
                continue
            held = self._held(market, inst.ticker)
            if held and not self._can_add(held[0], sig, invest, market):
                continue
            self.pending.append(Order(inst, d, sig["close"], sig["atr"], invest, bool(held)))
            self.stats["orders"] += 1

    # ---------- main loop ----------
    def run(self):
        self._inst_by_key = {(i.market, i.ticker): i for i in self.insts}
        dates = sorted({d for i in self.insts for d in i.index if self.cfg.start <= d <= self.cfg.end})
        for d in dates:
            # 1) 전일 신호 → 오늘 시가 체결 (해당 종목 봉이 있는 날)
            remaining = []
            for o in self.pending:
                bar = o.inst.bar(d)
                if bar is None or d <= o.signal_date:
                    remaining.append(o)
                    continue
                self._buy(o, bar)
            self.pending = remaining
            # 2) 청산 판정 (오늘 진입분 포함, 시가 이후 경로)
            self._process_exits(d)
            # 3) 평가
            self._mark_to_market(d)
            # 4) 종가 신호
            self._signals_stock(d, "KR")
            self._signals_stock(d, "US")
            self._signals_crypto(d)
        if self.cfg.close_open_at_end and dates:
            last = dates[-1]
            for key in list(self.open):
                pos, rec = self.open.pop(key)
                px = self.last_close.get(key, pos.buy_price)
                self._apply_fills(key, pos, rec, [Fill(R_END, pos.qty, px, True)], last)
                self.closed.append(rec)
            if self.equity_curve:
                self.equity_curve[-1] = (last, self.cash)
        return self.report()

    def report(self):
        rep = summarize(self.closed, self.equity_curve, self.cfg, self.stats)
        cap = self.cfg.initial_capital
        for m in MARKETS:
            b = rep["by_market"].setdefault(m, {"positions": 0})
            # 공용 시드 대비 시장별 기여 수익률·MDD (세 시장 기여 수익률 합 = 총수익률)
            b["contrib_return_pct"] = self.realized_by_market.get(m, 0.0) / cap * 100
            b["mdd_pct"] = max_drawdown_pct([cap + v for v in self.market_curve[m]] or [cap])
        return rep


# ==========================================
# 리포트 (포지션 단위)
# ==========================================
def _agg(recs, band):
    n = len(recs)
    if n == 0:
        return {"positions": 0}
    pnl = [r.pnl_krw for r in recs]
    wins = [r for r in recs if r.ret_pct > band]
    losses = [r for r in recs if r.ret_pct < -band]
    gp = sum(p for p in pnl if p > 0)
    gl = sum(p for p in pnl if p < 0)
    reached7 = [r for r in recs if r.mfe_pct >= 7.0]
    be7 = [r for r in reached7 if abs(r.ret_pct) <= band]
    giveback7 = [r for r in reached7 if r.ret_pct <= 2.5]
    reasons = {}
    for r in recs:
        reasons[r.exit_reason] = reasons.get(r.exit_reason, 0) + 1
    return {
        "positions": n,
        "wins": len(wins), "losses": len(losses), "breakeven": n - len(wins) - len(losses),
        "win_rate_ex_be": len(wins) / (len(wins) + len(losses)) if (wins or losses) else None,
        "net_pnl_krw": round(sum(pnl)),
        "profit_factor": (gp / -gl) if gl < 0 else None,
        "avg_win_krw": round(sum(r.pnl_krw for r in wins) / len(wins)) if wins else None,
        "avg_loss_krw": round(sum(r.pnl_krw for r in losses) / len(losses)) if losses else None,
        "expectancy_R": sum(r.r_multiple for r in recs) / n,
        "avg_ret_pct": sum(r.ret_pct for r in recs) / n,
        "avg_mfe_pct": sum(r.mfe_pct for r in recs) / n,
        "avg_mae_pct": sum(r.mae_pct for r in recs) / n,
        "reached_7pct": len(reached7),
        "be_after_7pct": len(be7),
        "be_after_7pct_ratio": len(be7) / len(reached7) if reached7 else None,
        "giveback_after_7pct_ratio": len(giveback7) / len(reached7) if reached7 else None,
        "exit_reasons": reasons,
    }


def max_drawdown_pct(values):
    peak, mdd = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak * 100 if peak > 0 else 0.0)
    return mdd


def summarize(closed: List[PositionRecord], equity_curve, cfg: SimConfig, stats=None):
    band = cfg.be_band_pct
    eq = [v for _, v in equity_curve] or [cfg.initial_capital]
    mdd = max_drawdown_pct(eq)
    # 운영 DB 와 같은 '행 단위'(분할 청산 1건 = 1행) 집계 → 측정 착시 비교용
    rows = [(f["price"] - f["buy_price"]) * f["qty"] for r in closed for f in r.fills]
    row_wins = sum(1 for x in rows if x > 0)
    row_losses = sum(1 for x in rows if x < 0)
    out = {
        "period": [cfg.start.isoformat(), cfg.end.isoformat()],
        "be_band": band,
        "total_return_pct": (eq[-1] / cfg.initial_capital - 1) * 100,
        "max_drawdown_pct": mdd,
        "all": _agg(closed, band),
        "by_market": {m: _agg([r for r in closed if r.market == m], band) for m in ("KR", "US", "CRYPTO")},
        "excluding_end_of_period": _agg([r for r in closed if r.exit_reason != R_END], band),
        "row_level_like_db": {"rows": len(rows), "wins": row_wins, "losses": row_losses,
                              "win_rate": row_wins / (row_wins + row_losses) if (row_wins + row_losses) else None},
        "engine_stats": stats or {},
        "exit_params": asdict(cfg.exit_params),
        "exit_params_by_market": {m: asdict(p) for m, p in cfg.exit_params_by_market.items()},
        "entry_params_by_market": {m: asdict(p) for m, p in cfg.entry_params_by_market.items()},
    }
    return out


def _fmt(v, nd=2, pct=False):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v*100:.1f}%" if pct else f"{v:,.{nd}f}"
    return f"{v:,}" if isinstance(v, int) else str(v)


def format_report(rep):
    a = rep["all"]
    lines = [
        f"기간 {rep['period'][0]} ~ {rep['period'][1]}",
        f"총수익률 {rep['total_return_pct']:+.2f}% | MDD {rep['max_drawdown_pct']:.2f}%",
    ]
    if a.get("positions", 0) == 0:
        lines.append("청산 포지션 없음")
        return "\n".join(lines)
    lines += [
        f"[포지션 단위] {a['positions']}건: 승 {a['wins']} / 패 {a['losses']} / 본전 {a['breakeven']} "
        f"| 승률(BE제외) {_fmt(a['win_rate_ex_be'], pct=True)} | PF {_fmt(a['profit_factor'])}",
        f"  순손익 {a['net_pnl_krw']:,}원 | 평균익 {_fmt(a['avg_win_krw'])} / 평균손 {_fmt(a['avg_loss_krw'])} "
        f"| 기대값 {a['expectancy_R']:+.3f}R | 평균수익률 {a['avg_ret_pct']:+.2f}%",
        f"  MFE 평균 {a['avg_mfe_pct']:+.2f}% / MAE 평균 {a['avg_mae_pct']:+.2f}%",
        f"  +7% 도달 {a['reached_7pct']}건 → 본전(±{rep.get('be_band', 0.5)}%) 청산 {a['be_after_7pct']}건 "
        f"({_fmt(a['be_after_7pct_ratio'], pct=True)}) | 수익 +2.5% 이하로 반납 {_fmt(a['giveback_after_7pct_ratio'], pct=True)}",
        f"  청산 사유: {a['exit_reasons']}",
    ]
    for m, b in rep["by_market"].items():
        if b.get("positions"):
            lines.append(f"  - {m}: {b['positions']}건, PF {_fmt(b['profit_factor'])}, 승률 {_fmt(b['win_rate_ex_be'], pct=True)}, "
                         f"기대값 {b['expectancy_R']:+.3f}R, 순손익 {b['net_pnl_krw']:,}원")
    rl = rep["row_level_like_db"]
    lines.append(f"[DB식 행 단위] {rl['rows']}행, 승률 {_fmt(rl['win_rate'], pct=True)} (분할 청산 1건 = 1행)")
    lines.append(f"[엔진] {rep['engine_stats']}")
    return "\n".join(lines)


# ==========================================
# 유니버스 구성 / CLI
# ==========================================
SEASON2_UNIVERSE = {
    # 브리핑(10/09~10/26)에 등장한 시즌 2 보유·청산 종목 + 같은 기간 주요 대형주/코인
    "KR": ["011200", "033780", "068270", "005930", "000660", "005380", "035420", "012450"],
    "US": ["PG", "DIS", "MRK", "AMD", "AMZN", "NVDA", "ARM", "AAPL", "MSFT", "GOOGL"],
    "CRYPTO": ["BTC", "ETH", "XRP", "SOL", "ADA", "AXS", "ONDO", "IOTA", "WLD", "ENS", "LINK", "DOGE"],
}


def load_universe(universe, start, end, crypto_top=30, verbose=True):
    warm_start = start - timedelta(days=300)
    if universe == "season2":
        kr, us, cr = SEASON2_UNIVERSE["KR"], SEASON2_UNIVERSE["US"], SEASON2_UNIVERSE["CRYPTO"]
    else:
        kr, us = list(dict.fromkeys(config.KR_TICKERS)), list(config.US_TICKERS)
        cr = [m.split("-", 1)[1] for m in fetch_upbit_top_markets(crypto_top)]
    insts = []
    if verbose:
        print(f"[data] yfinance KR {len(kr)} / US {len(us)}, Upbit {len(cr)} 종목 수집 ({warm_start} ~ {end})")
    kr_data = fetch_yf_daily([f"{t}.KS" for t in kr], warm_start, end)
    missing = [t for t in kr if len(kr_data.get(f"{t}.KS", [])) < 130]
    kq = fetch_yf_daily([f"{t}.KQ" for t in missing], warm_start, end) if missing else {}
    for t in kr:
        rows = kr_data.get(f"{t}.KS")
        if t in missing and len(kq.get(f"{t}.KQ", [])) > len(rows or []):
            rows = kq[f"{t}.KQ"]
        if rows:
            insts.append(Instrument("KR", t, config.KR_TICKERS.get(t, t), rows))
    us_data = fetch_yf_daily(us, warm_start, end)
    for t in us:
        if us_data.get(t):
            insts.append(Instrument("US", t, config.US_TICKERS.get(t, t), us_data[t]))
    for t in cr:
        rows = fetch_upbit_daily(t, warm_start, end)
        if rows:
            insts.append(Instrument("CRYPTO", t, t, rows))
    idx = fetch_yf_daily([s for v in config.STOCK_REGIME_INDEXES.values() for s in v], warm_start, end)
    stock_regime = {m: [RegimeSeries(idx[s]) for s in syms if idx.get(s)] for m, syms in config.STOCK_REGIME_INDEXES.items()}
    btc_rows = next((i.rows for i in insts if i.market == "CRYPTO" and i.ticker == "BTC"), None)
    if btc_rows is None:
        btc_rows = fetch_upbit_daily("BTC", warm_start, end)
    btc = RegimeSeries([{"date": r["date"], "close": r["close"]} for r in btc_rows]) if btc_rows else None
    if verbose:
        print(f"[data] 로드 완료: {len(insts)} 종목 (KR {sum(i.market=='KR' for i in insts)}, "
              f"US {sum(i.market=='US' for i in insts)}, CRYPTO {sum(i.market=='CRYPTO' for i in insts)})")
    return insts, btc, stock_regime


def main(argv=None):
    ap = argparse.ArgumentParser(description="AutoQuant 실거래 동일 규칙 오프라인 시뮬레이터")
    ap.add_argument("--start", required=True, type=date.fromisoformat)
    ap.add_argument("--end", required=True, type=date.fromisoformat)
    ap.add_argument("--universe", choices=["season2", "config"], default="season2")
    ap.add_argument("--crypto-top", type=int, default=30)
    ap.add_argument("--no-costs", action="store_true", help="수수료·슬리피지 0 (운영 가상투자 기록과 같은 조건)")
    ap.add_argument("--json", help="결과 JSON 저장 경로")
    args = ap.parse_args(argv)

    insts, btc, stock_regime = load_universe(args.universe, args.start, args.end, args.crypto_top)
    # 기본: 비용 반영 + 비용 0(운영 가상투자 기록과 같은 조건) 두 가지. --no-costs 면 비용 0 만.
    variants = [("no_costs", True)] if args.no_costs else [("costs", False), ("no_costs", True)]
    results = {}
    for name, no_costs in variants:
        cfg = SimConfig(args.start, args.end)
        if no_costs:
            cfg.fee, cfg.sell_tax, cfg.slippage = {}, {}, 0.0
        rep = Simulator(insts, cfg, btc, stock_regime).run()
        results[name] = rep
        print(f"\n===== Baseline ({'비용 0' if no_costs else '수수료·슬리피지 반영'}) =====")
        print(format_report(rep))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2, default=str)
    return results


if __name__ == "__main__":
    main()
