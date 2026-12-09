"""
청산 규칙 단일 소스 (bots/bot_monitor.py 와 backtesting/live_sim.py 공용).

순수 함수만 둔다: DB·주문·네트워크·config import 없음. 운영 봇은 decide_exit() 의 결정을 받아
기존 순서(본전 스탑 DB 반영 → 분할/전량 매도 주문 → DB 기록 → 알림)대로 부수효과만 실행한다.

감시 1회(현재가 = price) 판정 순서 — 2026-12 운영 규칙과 동일
  1) 본전 스탑: 수익률 >= be_trigger_pct 이고 손절선 < 매수가면 손절선 = 매수가
     (be_only_after_partial=True 면 분할 익절 이후에만)
  2) 조기 중간 익절: 수익률 >= early_tp_pct, 미분할, 목표가 미만, 손절 아님 → early_tp_ratio 매도,
     잔량 손절선 = max(손절선, 매수가), 최고가 = 현재가
  3) 1차 목표가: 현재가 >= 목표가, 미분할 → first_tp_ratio 매도, 목표가 = 체결가 + (체결가 - 매수가) × target_raise_mult,
     손절선 = 매수가, 최고가 = 체결가
  4) 트레일링(분할 이후, 목표가·손절 아님): 신고가면 최고가 갱신, 손절선 = max(손절선, 트레일 레벨)
     트레일 레벨 = 최고가 - ATR × trailing_atr_mult (진입 ATR 이 있을 때) 또는 최고가 × (1 - trailing_pct)
  5) 전량 매도: (분할 이후 목표가 재도달) 또는 현재가 <= 손절선

프로필
  baseline : 현행 규칙 (+7% 본전, +9% 25% 조기 익절, 3×ATR 30% 분할, -10% 트레일링)
  d        : P2 채택 후보 = 본전 스탑은 분할 익절 이후에만 + 조기 익절 제거 + 고점 - 2.0×ATR 트레일링
"""
from dataclasses import dataclass, replace
from typing import Optional

R_EARLY = "조기 중간 익절"
R_FIRST = "1차 목표가 분할 익절"
R_FINAL = "최종 목표가 전량 익절"
R_STOP = "안전 손절"
R_BE = "본전 스탑"
R_TRAIL = "트레일링 스탑"

HOLD = "HOLD"
EARLY_TP = "EARLY_TP"
FIRST_TP = "FIRST_TP"
TRAIL = "TRAIL"
SELL_ALL = "SELL_ALL"

PROFILES = ("baseline", "d")


@dataclass(frozen=True)
class ExitParams:
    """청산 규칙 파라미터. 기본값 = 현행 운영 규칙(baseline). None 이면 해당 규칙 비활성."""
    be_trigger_pct: Optional[float] = 7.0      # 수익률 +N% 도달 시 손절선을 매수가로 (본전 스탑)
    be_only_after_partial: bool = False        # True 면 분할 익절 이후에만 본전 스탑
    early_tp_pct: Optional[float] = 9.0        # 조기 중간 익절 트리거 (config.EARLY_TP_PCT)
    early_tp_ratio: float = 0.25               # 조기 중간 익절 비율 (config.EARLY_TP_RATIO)
    first_tp_ratio: float = 0.30               # 목표가 도달 시 분할 매도 비율
    target_raise_mult: float = 1.5             # 잔량 목표가 = 가격 + (가격 - 매수가) × mult
    trailing_pct: Optional[float] = 0.10       # 고점 대비 -10% 트레일링 (분할 익절 이후, ATR 없을 때 폴백)
    trailing_atr_mult: Optional[float] = None  # 설정 시 고점 - ATR × mult 트레일링 (trailing_pct 보다 우선)
    profile: str = "baseline"


@dataclass(frozen=True)
class ExitState:
    """판정에 필요한 포지션 상태 (운영 trades 행 / 시뮬레이터 포지션 공통)."""
    buy_price: float
    target: float
    stop: float
    peak: float = 0.0
    partial_sold: bool = False
    atr: Optional[float] = None                # 진입 시점 ATR (trades.entry_atr). 없으면 % 트레일링 폴백


@dataclass(frozen=True)
class ExitDecision:
    action: str                     # HOLD / EARLY_TP / FIRST_TP / TRAIL / SELL_ALL
    reason: Optional[str]           # R_* (매도 동작일 때)
    sell_ratio: float               # 보유 수량 대비 매도 비율 (SELL_ALL = 1.0)
    be_raised: bool                 # 판정 전에 손절선을 매수가로 올렸는지 (운영: 즉시 DB 반영)
    stop: float                     # 판정 후 손절선
    target: float                   # 판정 후 목표가 (FIRST_TP 는 판정가 기준, 운영은 체결가로 first_tp_levels 재계산)
    peak: float                     # 판정 후 최고가
    peak_changed: bool = False      # 최고가를 새로 기록해야 하는지 (운영: update_peak_price)
    stop_changed: bool = False      # TRAIL 에서 손절선이 올라갔는지 (운영: update_trade_stop_loss)


def build_exit_params(profile="baseline", early_tp_pct=9.0, early_tp_ratio=0.25, d_trailing_atr_mult=2.0) -> ExitParams:
    """프로필 이름 → ExitParams. 알 수 없는 이름은 ValueError (호출부에서 baseline 으로 폴백)."""
    name = (profile or "baseline").strip().lower()
    base = ExitParams(early_tp_pct=early_tp_pct, early_tp_ratio=early_tp_ratio, profile="baseline")
    if name == "baseline":
        return base
    if name == "d":
        return replace(base, be_only_after_partial=True, early_tp_pct=None,
                       trailing_atr_mult=d_trailing_atr_mult, profile="d")
    raise ValueError(f"unknown exit profile: {profile!r} (지원: {', '.join(PROFILES)})")


def params_from_config(cfg, market=None) -> ExitParams:
    """config 모듈(또는 같은 속성을 가진 객체) → ExitParams. 시장별 프로필(EXIT_PROFILE_<시장>)이 있으면 우선.

    잘못된 프로필 값은 안전하게 baseline(현행 규칙)으로 처리한다.
    """
    by_market = getattr(cfg, "EXIT_PROFILE_BY_MARKET", {}) or {}
    profile = (market and by_market.get(market)) or getattr(cfg, "EXIT_PROFILE", "baseline")
    kw = dict(early_tp_pct=getattr(cfg, "EARLY_TP_PCT", 9.0), early_tp_ratio=getattr(cfg, "EARLY_TP_RATIO", 0.25),
              d_trailing_atr_mult=getattr(cfg, "EXIT_D_TRAILING_ATR_MULT", 2.0))
    try:
        return build_exit_params(profile, **kw)
    except ValueError as e:
        print(f"[ExitRules] {e} → baseline 으로 처리합니다.")
        return build_exit_params("baseline", **kw)


def trail_level(peak, atr, p: ExitParams):
    if p.trailing_atr_mult is not None and atr:
        return peak - atr * p.trailing_atr_mult
    if p.trailing_pct is not None:
        return peak * (1 - p.trailing_pct)
    return None


def first_tp_levels(fill_price, buy_price, p: ExitParams):
    """1차 분할 익절 체결 후 잔량의 (목표가, 손절선)."""
    return fill_price + (fill_price - buy_price) * p.target_raise_mult, buy_price


def loss_reason(partial_sold, stop, buy_price):
    if partial_sold:
        return R_TRAIL
    if stop >= buy_price * (1 - 1e-9):
        return R_BE
    return R_STOP


def decide_exit(state: ExitState, price: float, p: ExitParams) -> ExitDecision:
    """감시 1회 판정 (순수 함수)."""
    buy = state.buy_price
    pnl = (price - buy) / buy * 100 if buy > 0 else 0.0
    stop = state.stop
    be_raised = False
    if (p.be_trigger_pct is not None and pnl >= p.be_trigger_pct and stop < buy
            and (state.partial_sold or not p.be_only_after_partial)):
        stop = buy
        be_raised = True

    partial = state.partial_sold
    target = state.target
    is_first = price >= target and not partial
    is_final = price >= target and partial
    is_loss = price <= stop

    if (p.early_tp_pct is not None and pnl >= p.early_tp_pct and not partial
            and price < target and not is_loss):
        return ExitDecision(EARLY_TP, R_EARLY, p.early_tp_ratio, be_raised,
                            stop=max(stop, buy), target=target, peak=price, peak_changed=True)
    if is_first:
        new_target, new_stop = first_tp_levels(price, buy, p)
        return ExitDecision(FIRST_TP, R_FIRST, p.first_tp_ratio, be_raised,
                            stop=new_stop, target=new_target, peak=price, peak_changed=True)
    if partial and not is_final and not is_loss:
        peak = state.peak if state.peak and state.peak > 0 else price
        peak_changed = not (state.peak and state.peak > 0)
        new_stop = stop
        if price > peak:
            peak = price
            peak_changed = True
            ts = trail_level(peak, state.atr, p)
            if ts is not None and ts > new_stop:
                new_stop = ts
        stop_changed = new_stop > stop
        action = TRAIL if (peak_changed or stop_changed) else HOLD
        return ExitDecision(action, None, 0.0, be_raised, stop=new_stop, target=target, peak=peak,
                            peak_changed=peak_changed, stop_changed=stop_changed)
    if is_final or is_loss:
        reason = R_FINAL if is_final else loss_reason(partial, stop, buy)
        return ExitDecision(SELL_ALL, reason, 1.0, be_raised, stop=stop, target=target, peak=state.peak)
    return ExitDecision(HOLD, None, 0.0, be_raised, stop=stop, target=target, peak=state.peak)


def describe_trailing(p: ExitParams):
    """알림 문구용 트레일링 설명."""
    if p.trailing_atr_mult is not None:
        return f"최고점 대비 -{p.trailing_atr_mult:g}×ATR"
    if p.trailing_pct is not None:
        return f"최고점 대비 -{p.trailing_pct * 100:g}%"
    return "트레일링 없음"
