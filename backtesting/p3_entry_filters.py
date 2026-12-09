"""P3 진입 필터 기여도 & 코인 PF 부진 원인 분석 (오프라인 연구 기록).

1) 후보 단위 분석: 모든 종목·모든 날의 evaluate_score 신호(필터 탈락분 포함)를 하나씩 독립적으로
   'T 종가 신호 → T+1 시가 진입'으로 가정하고,
   - 진입 후 5·10·20봉 종가 수익률(비용 포함)과 R(= 수익률 / 초기 손절 폭)
   - 실제 청산 규칙(Baseline / P2 D 조합)으로 끝까지 운용했을 때의 수익률·R·PF·조기 손절 비율
   을 필터 구간별로 비교한다. 같은 종목의 인접 신호는 겹치므로 구간별로 5봉 간격 비중첩 샘플만 쓴다.
2) 포트폴리오 단위 분석: live_sim 엔진(슬롯·노출·쿨다운 등 운영 규칙 포함)에 필터 변형을 넣어 재실행.

P0 안전장치(-7% 하드캡, 비중 한도, 킬스위치)는 바꾸지 않는다. BTC 레짐 버퍼 변형은 오프라인 실험일 뿐이다.
DB 쓰기·API 키 사용 없음.

실행:
    python -m backtesting.p3_entry_filters --cache <임시폴더>/p2_data.pkl --json <임시폴더>/p3.json
"""
import argparse
import json
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Dict, List, Optional

from backtesting import live_sim as ls
from backtesting.p2_exit_ab import load_data, run_variant, _f

EXIT_BASE = ls.ExitParams()
EXIT_D = replace(EXIT_BASE, be_only_after_partial=True, early_tp_pct=None, trailing_atr_mult=2.0)
EP_BASE = ls.EntryParams()
EP_SL15 = replace(EP_BASE, atr_sl_mult=1.5)
HORIZONS = (5, 10, 20)
MAX_HOLD = 60          # 운용 시뮬레이션 최대 보유 봉 수 (초과 시 종가 청산)
DEDUP_GAP = 5          # 같은 종목·같은 구간에서 5봉 이내 신호는 중복으로 보고 제외
SLIP = 0.001


@dataclass
class Cand:
    market: str
    ticker: str
    day: date
    idx: int                      # 신호 봉 인덱스
    score: int
    trend: str
    dist_ema20: float
    gain7: float
    atr: float
    atr_pct: float
    close: float
    regime_gap: Optional[float]   # CRYPTO: BTC EMA20 괴리, 주식: 지수 중 최악 괴리
    regime_mult: float            # 운영 규칙 기준 레짐 배수
    chase: bool                   # T+1 시가가 신호 종가 × 1.015 초과 (운영: 주문 취소)
    entry: Optional[float] = None
    fwd: Dict[int, Optional[float]] = field(default_factory=dict)
    _managed: Dict[tuple, dict] = field(default_factory=dict)


def _costs(market):
    fee = ls.DEFAULT_FEE.get(market, 0.0)
    return fee, fee + ls.DEFAULT_SELL_TAX.get(market, 0.0)


def build_candidates(insts, btc, stock_regime, start, end) -> List[Cand]:
    out = []
    for inst in insts:
        rows = inst.rows
        buy_fee, sell_fee = _costs(inst.market)
        for d, i in inst.index.items():
            if not (start <= d <= end) or i + 1 >= len(rows):
                continue
            sig = inst.signal(d)
            if sig is None:
                continue
            if inst.market == "CRYPTO":
                gap = btc.gap_asof(d) if btc else None
                mult = ls.btc_multiplier(btc, d)
            else:
                series = stock_regime.get(inst.market, [])
                gaps = [g for g in (s.gap_asof(d) for s in series) if g is not None]
                gap = min(gaps) if gaps else None
                mult = ls.stock_regime_multiplier(series, d)
            nxt = rows[i + 1]
            entry = nxt["open"] * (1 + SLIP)
            c = Cand(inst.market, inst.ticker, d, i, sig["score"], sig["trend"], sig["dist_ema20"], sig["gain7"],
                     sig["atr"], sig["atr"] / sig["close"], sig["close"], gap, mult,
                     nxt["open"] > sig["close"] * 1.015, entry)
            cost_in = entry * (1 + buy_fee)
            for k in HORIZONS:
                j = i + 1 + k
                if j < len(rows):
                    c.fwd[k] = rows[j]["close"] * (1 - SLIP) * (1 - sell_fee) / cost_in - 1
                else:
                    c.fwd[k] = None
            c.inst = inst
            out.append(c)
    return out


def risk_pct(c: Cand, ep: ls.EntryParams):
    _t, stop = ls.initial_levels(c.entry, c.atr, ep)
    return (c.entry - stop) / c.entry


def managed(c: Cand, xp: ls.ExitParams, ep: ls.EntryParams):
    """실제 청산 규칙으로 단독 운용 (최대 MAX_HOLD 봉, 데이터 끝이면 종가 청산)."""
    key = (id(xp), id(ep))
    if key in c._managed:
        return c._managed[key]
    rows = c.inst.rows
    buy_fee, sell_fee = _costs(c.market)
    target, stop = ls.initial_levels(c.entry, c.atr, ep)
    pos = ls.Position(c.ticker, c.market, 1.0, c.entry, c.entry, target, stop, atr=c.atr)
    proceeds, held, bars, mfe = 0.0, 1.0, 0, 0.0
    j = c.idx + 1
    while j < len(rows) and bars < MAX_HOLD and pos is not None:
        r = rows[j]
        mfe = max(mfe, r["high"] / c.entry - 1)
        pos, fills = ls.exit_step(pos, ls.Bar(r["open"], r["high"], r["low"], r["close"], c.atr), xp)
        for f in fills:
            proceeds += f.qty * f.price * (1 - SLIP) * (1 - sell_fee)
            held -= f.qty
        bars += 1
        j += 1
    if pos is not None and held > 1e-12:
        last = rows[j - 1]["close"]
        proceeds += held * last * (1 - SLIP) * (1 - sell_fee)
    ret = proceeds / (c.entry * (1 + buy_fee)) - 1
    rk = risk_pct(c, ep)
    res = {"ret": ret, "R": ret / rk if rk > 0 else 0.0, "bars": bars, "mfe": mfe,
           "quick_stop": ret < 0 and bars <= 3}
    c._managed[key] = res
    return res


def dedup(cands: List[Cand], gap=DEDUP_GAP) -> List[Cand]:
    kept, last = [], {}
    for c in sorted(cands, key=lambda x: (x.market, x.ticker, x.idx)):
        k = (c.market, c.ticker)
        if k in last and c.idx - last[k] < gap:
            continue
        kept.append(c)
        last[k] = c.idx
    return kept


def stats(cands: List[Cand], ep=EP_BASE):
    cs = dedup(cands)
    n = len(cs)
    if n == 0:
        return {"n": 0}
    out = {"n": n}
    for k in HORIZONS:
        v = [c.fwd[k] for c in cs if c.fwd.get(k) is not None]
        out[f"fwd{k}"] = sum(v) / len(v) if v else None
        rv = [c.fwd[k] / risk_pct(c, ep) for c in cs if c.fwd.get(k) is not None]
        out[f"R{k}"] = sum(rv) / len(rv) if rv else None
        out[f"win{k}"] = sum(1 for x in v if x > 0) / len(v) if v else None
    for tag, xp in (("base", EXIT_BASE), ("D", EXIT_D)):
        m = [managed(c, xp, ep) for c in cs]
        gp = sum(x["ret"] for x in m if x["ret"] > 0)
        gl = -sum(x["ret"] for x in m if x["ret"] < 0)
        out[f"{tag}_R"] = sum(x["R"] for x in m) / n
        out[f"{tag}_ret"] = sum(x["ret"] for x in m) / n
        out[f"{tag}_pf"] = gp / gl if gl > 0 else None
        out[f"{tag}_win"] = sum(1 for x in m if x["ret"] > 0) / n
        out[f"{tag}_quick"] = sum(1 for x in m if x["quick_stop"]) / n
    out["atr_pct"] = sum(c.atr_pct for c in cs) / n
    out["risk_pct"] = sum(risk_pct(c, ep) for c in cs) / n
    out["capped"] = sum(1 for c in cs if c.atr * ep.atr_sl_mult / c.entry >= ep.max_loss_pct - 1e-9) / n
    return out


HDR = ("| 구간 | n | fwd5 | fwd10 | fwd20 | R10 | 승률10 | 운용 R(Base) | 운용 R(D) | PF(D) | 승률(D) "
       "| 3봉내 손절(D) |")
SEP = "|---|---|---|---|---|---|---|---|---|---|---|---|"


def pct(v):
    return "-" if v is None else f"{v * 100:+.2f}%"


def line(name, s):
    if s.get("n", 0) == 0:
        return f"| {name} | 0 | - | - | - | - | - | - | - | - | - | - |"
    return (f"| {name} | {s['n']} | {pct(s['fwd5'])} | {pct(s['fwd10'])} | {pct(s['fwd20'])} | "
            f"{_f(s['R10'], 'expR')} | {_f(s['win10'], 'win')} | {_f(s['base_R'], 'expR')} | {_f(s['D_R'], 'expR')} | "
            f"{_f(s['D_pf'], 'pf')} | {_f(s['D_win'], 'win')} | {_f(s['D_quick'], 'win')} |")


def score_bucket(s):
    return "≥10" if s >= 10 else ("8~9" if s >= 8 else "≤7")


def btc_bucket(g):
    if g is None:
        return "n/a"
    if g > 0.015:
        return "> +1.5% (운영 진입)"
    if g > 0.0:
        return "0 ~ +1.5%"
    if g > -0.015:
        return "-1.5% ~ 0"
    return "< -1.5%"


def g7_bucket(g):
    if g < 0:
        return "< 0%"
    if g <= 0.10:
        return "0 ~ 10%"
    if g <= 0.25:
        return "10 ~ 25%"
    return "> 25% (운영 차단)"


def dist_bucket(x):
    if x <= 0.03:
        return "≤ 3% (눌림목 +3)"
    if x <= 0.08:
        return "3 ~ 8%"
    return "> 8% (과열 -2)"


def table(title, groups, results, key, ep=EP_BASE):
    print(f"\n#### {title}")
    print(HDR)
    print(SEP)
    res = {}
    for name, cs in groups:
        s = stats(cs, ep)
        res[name] = s
        print(line(name, s))
    results[key] = res


def candidate_analysis(cands, results):
    live_ok = lambda c: c.regime_mult > 0 and not c.chase and (c.market != "CRYPTO" or c.gain7 <= 0.25)
    order = ("≥10", "8~9", "≤7")

    # 1) 기술점수 구간 (운영 레짐·7일 상승률·추격 필터 통과 후보)
    print("\n### [1] 기술점수 구간별 (레짐·추격·7일 상승률 필터 통과 후보)")
    for m in ls.MARKETS:
        groups = [(b, [c for c in cands if c.market == m and live_ok(c) and score_bucket(c.score) == b]) for b in order]
        groups.append(("8~9 중 완전정배열", [c for c in cands if c.market == m and live_ok(c)
                                          and score_bucket(c.score) == "8~9" and c.trend == "full"]))
        groups.append(("8~9 중 부분정배열", [c for c in cands if c.market == m and live_ok(c)
                                          and score_bucket(c.score) == "8~9" and c.trend == "partial"]))
        table(m, groups, results, f"score:{m}")

    cr = [c for c in cands if c.market == "CRYPTO" and not c.chase]
    # 2) BTC 레짐 괴리 구간 × 점수
    print("\n### [2] CRYPTO — BTC EMA20 괴리 구간별 (추격·7일 상승률 필터 통과)")
    bb = ("> +1.5% (운영 진입)", "0 ~ +1.5%", "-1.5% ~ 0", "< -1.5%")
    for sb in ("≥10", "8~9"):
        groups = [(b, [c for c in cr if c.gain7 <= 0.25 and score_bucket(c.score) == sb and btc_bucket(c.regime_gap) == b])
                  for b in bb]
        table(f"기술점수 {sb}", groups, results, f"btc:{sb}")

    # 3) 고점 추격 여부: 10점 이상 후보의 7일 상승률·EMA20 괴리
    print("\n### [3] 고점 추격 진단 — 기술점수 ≥10, 레짐 통과 후보")
    for m in ("CRYPTO", "KR", "US"):
        base = [c for c in cands if c.market == m and c.regime_mult > 0 and not c.chase and c.score >= 10]
        table(f"{m} — 7일 상승률", [(b, [c for c in base if g7_bucket(c.gain7) == b])
                                  for b in ("< 0%", "0 ~ 10%", "10 ~ 25%", "> 25% (운영 차단)")], results, f"g7:{m}")
        table(f"{m} — EMA20 괴리", [(b, [c for c in base if dist_bucket(c.dist_ema20) == b])
                                  for b in ("≤ 3% (눌림목 +3)", "3 ~ 8%", "> 8% (과열 -2)")], results, f"dist:{m}")

    # 4) 코인 손절 폭 1.0 vs 1.5 ATR (하드캡 -7% 유지)
    print("\n### [4] CRYPTO 손절 폭 — 기술점수 ≥10, 운영 필터 통과 후보 (운용 결과는 수익률 기준 비교)")
    base = [c for c in cr if c.regime_mult > 0 and c.gain7 <= 0.25 and c.score >= 10]
    print("| 손절 폭 | n | 평균 ATR% | 평균 손절 폭 | -7% 캡 적용 | 운용 수익률(Base) | 운용 수익률(D) | PF(D) | 승률(D) | 3봉내 손절(D) |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    res = {}
    for name, ep in (("1.0×ATR (운영)", EP_BASE), ("1.5×ATR", EP_SL15)):
        s = stats(base, ep)
        res[name] = s
        if s["n"]:
            print(f"| {name} | {s['n']} | {s['atr_pct'] * 100:.2f}% | {s['risk_pct'] * 100:.2f}% | {_f(s['capped'], 'win')} | "
                  f"{pct(s['base_ret'])} | {pct(s['D_ret'])} | {_f(s['D_pf'], 'pf')} | {_f(s['D_win'], 'win')} | "
                  f"{_f(s['D_quick'], 'win')} |")
    results["stop_width"] = res
    # 비교용: 시장별 ATR% / 손절 폭
    print("\n시장별 평균 ATR%·손절 폭 (기술점수 ≥10, 레짐 통과):")
    for m in ls.MARKETS:
        s = stats([c for c in cands if c.market == m and c.regime_mult > 0 and c.score >= 10 and not c.chase])
        if s["n"]:
            print(f"- {m}: n {s['n']}, ATR {s['atr_pct'] * 100:.2f}%, 손절 폭 {s['risk_pct'] * 100:.2f}%, "
                  f"-7% 캡 적용 {s['capped'] * 100:.0f}%, 3봉내 손절(D) {s['D_quick'] * 100:.0f}%")


PORTFOLIO_VARIANTS = [
    ("D (P2 채택 후보, 기준)", {}),
    ("D + 코인 최소점수 8", {"min_tech_score": {"KR": 10, "US": 10, "CRYPTO": 8}}),
    ("D + BTC 버퍼 0%", {"btc_buffer": 0.0}),
    ("D + BTC ±1.5% 축소진입(0.5)", {"btc_reduced_floor": -0.015}),
    ("D + 코인 손절 1.5ATR", {"entry_params_by_market": {"CRYPTO": EP_SL15}}),
    ("D + 7일상승 제한 10%", {"gain7_limit": 0.10}),
    ("D + 7일상승 제한 해제", {"gain7_limit": None}),
]


def portfolio_analysis(data, start, end, results):
    print("\n### [5] 포트폴리오 재실행 (live_sim 엔진, 청산 = D 조합, 비용 포함)")
    years = [(start, end)] + [(max(start, date(y, 1, 1)), min(end, date(y, 12, 31))) for y in range(start.year, end.year + 1)]
    print("| 변형 | 전체 PF | 총수익률 | MDD | CRYPTO 건수 | CRYPTO PF | CRYPTO 기대값(R) | CRYPTO 기여 | CRYPTO MDD "
          "| " + " | ".join(f"{s.year} CRYPTO PF(건수)" for s, _ in years[1:]) + " |")
    print("|---|---|---|---|---|---|---|---|---|" + "---|" * (len(years) - 1))
    res = {}
    for name, over in PORTFOLIO_VARIANTS:
        over = dict(over)
        ebm = over.pop("entry_params_by_market", None)
        reps = [run_variant(data, s, e, EXIT_D, None, ebm, **over) for s, e in years]
        r = reps[0]
        c = r["by_market"]["CRYPTO"]
        yr = " | ".join(f"{_f(x['by_market']['CRYPTO'].get('profit_factor'), 'pf')} ({x['by_market']['CRYPTO'].get('positions', 0)})"
                        for x in reps[1:])
        print(f"| {name} | {_f(r['all'].get('profit_factor'), 'pf')} | {_f(r['total_return_pct'], 'ret')} | "
              f"{_f(r['max_drawdown_pct'], 'mdd')} | {c.get('positions', 0)} | {_f(c.get('profit_factor'), 'pf')} | "
              f"{_f(c.get('expectancy_R'), 'expR')} | {_f(c.get('contrib_return_pct'), 'ret')} | {_f(c.get('mdd_pct'), 'mdd')} | {yr} |")
        res[name] = {"all_pf": r["all"].get("profit_factor"), "ret": r["total_return_pct"], "mdd": r["max_drawdown_pct"],
                     "crypto": {k: c.get(k) for k in ("positions", "profit_factor", "expectancy_R", "contrib_return_pct",
                                                      "mdd_pct", "exit_reasons")},
                     "engine": r["engine_stats"]}
    results["portfolio"] = res


def main(argv=None):
    ap = argparse.ArgumentParser(description="P3 진입 필터 기여도 분석")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2025, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 9))
    ap.add_argument("--cache", help="데이터 pickle 캐시 경로 (레포 밖 권장)")
    ap.add_argument("--json", help="결과 JSON 저장 경로")
    ap.add_argument("--skip-portfolio", action="store_true")
    args = ap.parse_args(argv)

    data = load_data(args.start, args.end, args.cache)
    insts, btc, stock_regime = data
    cands = build_candidates(insts, btc, stock_regime, args.start, args.end)
    print(f"[P3] 후보 신호 {len(cands)}건 (종목·일 단위, 비중첩 샘플링 전) / 기간 {args.start} ~ {args.end}")
    results = {}
    candidate_analysis(cands, results)
    if not args.skip_portfolio:
        portfolio_analysis(data, args.start, args.end, results)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2, default=str)
    return results


if __name__ == "__main__":
    main()
