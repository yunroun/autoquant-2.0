"""P2 청산 구조 A/B 백테스트 (오프라인 연구 기록).

live_sim 의 운영 동일 규칙 위에서 청산 파라미터만 바꿔 시장별 성과를 비교한다.
P0 안전장치(-7% 하드캡, 비중 한도, 레짐 필터, 킬스위치)는 바꾸지 않으며, 기본은 비용(수수료·슬리피지) 포함.
DB 쓰기·API 키 사용 없음 (Upbit 공개 캔들 + yfinance).

실행:
    python -m backtesting.p2_exit_ab --start 2025-01-01 --end 2026-12-09 --split-years \
        --cache <임시폴더>/p2_data.pkl --json <임시폴더>/p2_results.json

2026-12-10 결과 요약(장기 구간, 비용 포함): Baseline PF 1.27 / +14.76% → D(A+B+C2.0) PF 1.56 / +31.43%.
연도 분할(2025·2026) 모두 D 가 Baseline 보다 우수. 코인은 어떤 청산 조합에서도 PF < 1 (진입 문제 → P3).
"""
import argparse
import json
import os
import pickle
from dataclasses import replace
from datetime import date

from backtesting import live_sim as ls

B = ls.ExitParams()
EP = ls.EntryParams()
E1 = replace(B, early_tp_pct=None, trailing_atr_mult=2.5)

# (이름, 공통 ExitParams, 시장별 ExitParams, 시장별 EntryParams)
VARIANTS = [
    ("Baseline", B, {}, {}),
    ("A 본전지연", replace(B, be_only_after_partial=True), {}, {}),
    ("B 조기익절제거", replace(B, early_tp_pct=None), {}, {}),
    ("C ATR트레일 2.0", replace(B, trailing_atr_mult=2.0), {}, {}),
    ("C ATR트레일 2.5", replace(B, trailing_atr_mult=2.5), {}, {}),
    ("D 조합(A+B+C2.0)", replace(B, be_only_after_partial=True, early_tp_pct=None, trailing_atr_mult=2.0), {}, {}),
    ("D 조합(A+B+C2.5)", replace(B, be_only_after_partial=True, early_tp_pct=None, trailing_atr_mult=2.5), {}, {}),
    ("E1 코인: 조기익절X+ATR2.5", B, {"CRYPTO": E1}, {}),
    ("E2 코인: E1+본전지연", B, {"CRYPTO": replace(E1, be_only_after_partial=True)}, {}),
    ("E3 코인: E1+목표 2.0ATR", B, {"CRYPTO": E1}, {"CRYPTO": replace(EP, atr_tp_mult=2.0)}),
]
SPLIT_VARIANTS = ("Baseline", "B 조기익절제거", "D 조합(A+B+C2.0)", "D 조합(A+B+C2.5)", "E2 코인: E1+본전지연")


def load_data(start, end, cache=None, universe="season2"):
    """데이터 로드 (cache 경로를 주면 pickle 재사용 — 레포 밖 임시 폴더 권장)."""
    if cache and os.path.exists(cache):
        with open(cache, "rb") as f:
            return pickle.load(f)
    data = ls.load_universe(universe, start, end)
    if cache:
        with open(cache, "wb") as f:
            pickle.dump(data, f)
    return data


def run_variant(data, start, end, exit_params, exit_by_market=None, entry_by_market=None, **cfg_over):
    insts, btc, stock_regime = data
    cfg = ls.SimConfig(start, end, exit_params=exit_params,
                       exit_params_by_market=dict(exit_by_market or {}),
                       entry_params_by_market=dict(entry_by_market or {}), **cfg_over)
    return ls.Simulator(insts, cfg, btc, stock_regime).run()


def row_of(rep):
    out = {"ALL": {"n": rep["all"].get("positions", 0), "win": rep["all"].get("win_rate_ex_be"),
                   "pf": rep["all"].get("profit_factor"), "ret": rep["total_return_pct"],
                   "expR": rep["all"].get("expectancy_R"), "mdd": rep["max_drawdown_pct"],
                   "reached7": rep["all"].get("reached_7pct"), "give": rep["all"].get("giveback_after_7pct_ratio"),
                   "reasons": rep["all"].get("exit_reasons")}}
    for m in ls.MARKETS:
        b = rep["by_market"][m]
        out[m] = {"n": b.get("positions", 0), "win": b.get("win_rate_ex_be"), "pf": b.get("profit_factor"),
                  "ret": b.get("contrib_return_pct"), "expR": b.get("expectancy_R"), "mdd": b.get("mdd_pct"),
                  "reached7": b.get("reached_7pct"), "give": b.get("giveback_after_7pct_ratio"),
                  "reasons": b.get("exit_reasons")}
    return out


def _f(v, kind):
    if v is None:
        return "-"
    return {"pf": f"{v:.2f}", "ret": f"{v:+.2f}%", "expR": f"{v:+.3f}", "mdd": f"{v:.2f}%",
            "give": f"{v * 100:.0f}%", "win": f"{v * 100:.1f}%"}[kind]


def print_tables(results):
    for seg in ("ALL",) + ls.MARKETS:
        print(f"\n### {seg}  (시장별 총수익률·MDD = 공용 시드 대비 기여분)")
        print("| 실험군 | 건수 | 승률 | PF | 총수익률 | 기대값(R) | MDD | +7%도달 | 반납률 |")
        print("|---|---|---|---|---|---|---|---|---|")
        for name, row in results.items():
            r = row[seg]
            print(f"| {name} | {r['n']} | {_f(r['win'], 'win')} | {_f(r['pf'], 'pf')} | {_f(r['ret'], 'ret')} | "
                  f"{_f(r['expR'], 'expR')} | {_f(r['mdd'], 'mdd')} | {r['reached7']} | {_f(r['give'], 'give')} |")
    print("\n### 청산 사유 (CRYPTO)")
    for name, row in results.items():
        print(f"- {name}: {row['CRYPTO']['reasons']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="P2 청산 구조 A/B 백테스트")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2025, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 9))
    ap.add_argument("--cache", help="데이터 pickle 캐시 경로 (레포 밖 권장)")
    ap.add_argument("--json", help="결과 JSON 저장 경로")
    ap.add_argument("--split-years", action="store_true", help="연도별 분할 견고성 점검도 실행")
    args = ap.parse_args(argv)

    data = load_data(args.start, args.end, args.cache)
    results = {name: row_of(run_variant(data, args.start, args.end, ex, exm, enm))
               for name, ex, exm, enm in VARIANTS}
    print_tables(results)

    split = {}
    if args.split_years:
        by_name = {v[0]: v for v in VARIANTS}
        for y in range(args.start.year, args.end.year + 1):
            s, e = max(args.start, date(y, 1, 1)), min(args.end, date(y, 12, 31))
            print(f"\n### 연도 분할 {s} ~ {e}")
            print("| 실험군 | 건수 | PF | 총수익률 | MDD | KR PF | US PF | CRYPTO PF (건수) |")
            print("|---|---|---|---|---|---|---|---|")
            for name in SPLIT_VARIANTS:
                _, ex, exm, enm = by_name[name]
                r = row_of(run_variant(data, s, e, ex, exm, enm))
                split[f"{y}:{name}"] = r
                a = r["ALL"]
                print(f"| {name} | {a['n']} | {_f(a['pf'], 'pf')} | {_f(a['ret'], 'ret')} | {_f(a['mdd'], 'mdd')} | "
                      f"{_f(r['KR']['pf'], 'pf')} | {_f(r['US']['pf'], 'pf')} | "
                      f"{_f(r['CRYPTO']['pf'], 'pf')} ({r['CRYPTO']['n']}) |")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"variants": results, "split": split}, f, ensure_ascii=False, indent=2, default=str)
    return results, split


if __name__ == "__main__":
    main()
