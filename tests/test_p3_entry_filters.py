"""backtesting/p3_entry_filters.py 단위 테스트 (네트워크 없음: 합성 데이터)."""
import unittest
from datetime import date, timedelta
from unittest import mock

from tests import _bootstrap  # noqa: F401  (.env/DB 차단 스텁을 먼저 적용)

from backtesting import live_sim as ls
from backtesting import p3_entry_filters as p3

D0 = date(2026, 1, 1)


def rows_with_tail(tail, n=130, price=100.0):
    rows = [{"date": D0 + timedelta(days=i), "open": price, "high": price * 1.002, "low": price * 0.998,
             "close": price, "volume": 1.0} for i in range(n)]
    for i, (o, h, l, c) in enumerate(tail, start=n):
        rows.append({"date": D0 + timedelta(days=i), "open": o, "high": h, "low": l, "close": c, "volume": 1.0})
    return rows


def make_inst(tail, signal_days, market="KR", score=12, atr=2.5):
    inst = ls.Instrument(market, "T1", "T1", rows_with_tail(tail))
    sig = {"score": score, "trend": "full", "dist_ema20": 0.01, "gain7": 0.02, "atr": atr, "close": 100.0}
    inst.signal = lambda d: dict(sig) if d in signal_days else None
    return inst


class NoCost(unittest.TestCase):
    def setUp(self):
        for target, values in ((ls.DEFAULT_FEE, {"KR": 0.0, "US": 0.0, "CRYPTO": 0.0}), (ls.DEFAULT_SELL_TAX, {"KR": 0.0})):
            p = mock.patch.dict(target, values)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(p3, "SLIP", 0.0)
        p.start()
        self.addCleanup(p.stop)


class TestCandidates(NoCost):
    def test_next_open_entry_and_forward_returns(self):
        sig_day = D0 + timedelta(days=129)
        tail = [(100, 101, 99.5, 100)] + [(100 + i, 101 + i, 99 + i, 100 + i) for i in range(1, 25)]
        inst = make_inst(tail, {sig_day})
        cands = p3.build_candidates([inst], None, {}, D0, D0 + timedelta(days=200))
        self.assertEqual(len(cands), 1)
        c = cands[0]
        self.assertEqual(c.entry, 100.0)                       # T+1 시가
        self.assertAlmostEqual(c.fwd[5], 0.05)                 # 진입 후 5번째 봉 종가 105
        self.assertAlmostEqual(c.fwd[20], 0.20)
        self.assertFalse(c.chase)
        self.assertEqual(c.regime_mult, 1.0)                   # 레짐 데이터 없음 → 운영과 같은 fail-open

    def test_chase_flag(self):
        sig_day = D0 + timedelta(days=129)
        inst = make_inst([(102, 103, 101, 102)], {sig_day})
        c = p3.build_candidates([inst], None, {}, D0, D0 + timedelta(days=200))[0]
        self.assertTrue(c.chase)                               # 시가 102 > 신호 종가 100 × 1.015

    def test_managed_stop_is_minus_1R(self):
        sig_day = D0 + timedelta(days=129)
        inst = make_inst([(100, 101, 99, 100), (99, 99.5, 96, 96.5)], {sig_day})
        c = p3.build_candidates([inst], None, {}, D0, D0 + timedelta(days=200))[0]
        res = p3.managed(c, p3.EXIT_BASE, p3.EP_BASE)
        self.assertAlmostEqual(res["ret"], -0.025)             # 손절 97.5
        self.assertAlmostEqual(res["R"], -1.0)
        self.assertTrue(res["quick_stop"])
        self.assertIs(p3.managed(c, p3.EXIT_BASE, p3.EP_BASE), res)   # 메모이즈

    def test_wider_stop_respects_hard_cap(self):
        sig_day = D0 + timedelta(days=129)
        inst = make_inst([(100, 101, 99, 100)], {sig_day}, atr=6.0)
        c = p3.build_candidates([inst], None, {}, D0, D0 + timedelta(days=200))[0]
        self.assertAlmostEqual(p3.risk_pct(c, p3.EP_BASE), 0.06)     # 1.0 ATR = 6%
        self.assertAlmostEqual(p3.risk_pct(c, p3.EP_SL15), 0.07)     # 1.5 ATR = 9% → -7% 하드캡


class TestHelpers(unittest.TestCase):
    def cand(self, idx, ticker="A"):
        return p3.Cand("KR", ticker, D0 + timedelta(days=idx), idx, 10, "full", 0.0, 0.0, 1.0, 0.01, 100.0,
                       None, 1.0, False, 100.0)

    def test_dedup_keeps_signals_at_least_gap_apart_per_ticker(self):
        cs = [self.cand(i) for i in (0, 1, 4, 5, 9, 10)] + [self.cand(1, "B")]
        kept = p3.dedup(cs, gap=5)
        self.assertEqual([(c.ticker, c.idx) for c in kept], [("A", 0), ("A", 5), ("A", 10), ("B", 1)])

    def test_buckets(self):
        self.assertEqual([p3.score_bucket(s) for s in (11, 10, 9, 8, 7)], ["≥10", "≥10", "8~9", "8~9", "≤7"])
        self.assertEqual(p3.btc_bucket(0.02), "> +1.5% (운영 진입)")
        self.assertEqual(p3.btc_bucket(0.015), "0 ~ +1.5%")         # 운영은 '> 1.5%' 만 진입
        self.assertEqual(p3.btc_bucket(-0.015), "< -1.5%")
        self.assertEqual(p3.btc_bucket(None), "n/a")
        self.assertEqual(p3.g7_bucket(0.26), "> 25% (운영 차단)")
        self.assertEqual(p3.dist_bucket(0.03), "≤ 3% (눌림목 +3)")
        self.assertEqual(p3.dist_bucket(0.081), "> 8% (과열 -2)")


if __name__ == "__main__":
    unittest.main()
