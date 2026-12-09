"""backtesting/live_sim.py 단위 테스트 (네트워크 없음: 합성 데이터·가짜 세션)."""
import unittest
from datetime import date, timedelta
from unittest import mock

from tests import _bootstrap  # noqa: F401  (.env/DB 차단 스텁을 먼저 적용)

from backtesting import live_sim as ls
from backtesting.live_sim import Bar, ExitParams, Position, exit_step


def crypto_pos(**over):
    """코인형: ATR 이 커서 손절은 -7% 하드캡, 목표가 +36% (buy 100, atr 12)."""
    target, stop = ls.initial_levels(100.0, 12.0)
    p = Position("BTC", "CRYPTO", qty=1.0, buy_price=100.0, invested=100.0, target=target, stop=stop, atr=12.0)
    return ls.replace(p, **over) if over else p


def stock_pos(**over):
    """주식형: ATR 2.5 → 손절 97.5 (-1 ATR), 목표가 107.5 (+3 ATR). +9% 조기 익절은 목표가보다 멀어 미발동."""
    target, stop = ls.initial_levels(100.0, 2.5)
    p = Position("PG", "US", qty=1.0, buy_price=100.0, invested=100.0, target=target, stop=stop, atr=2.5)
    return ls.replace(p, **over) if over else p


def rp(fills):
    """(사유, 가격) 목록 — 부동소수 오차(109.00000000000001 등) 제거용 반올림."""
    return [(f.reason, round(f.price, 6)) for f in fills]


def proceeds(fills):
    return sum(f.qty * f.price for f in fills)


class TestInitialLevels(unittest.TestCase):
    def test_atr_vs_hard_cap(self):
        self.assertEqual(ls.initial_levels(100.0, 12.0), (136.0, 93.0))      # ATR 손절(-12%)보다 -7% 하드캡이 타이트
        self.assertEqual(ls.initial_levels(100.0, 2.5), (107.5, 97.5))       # ATR 손절이 더 타이트


class TestExitStepBaseline(unittest.TestCase):
    def test_stop_loss(self):
        pos, fills = exit_step(crypto_pos(), Bar(99, 100, 92, 92.5))
        self.assertIsNone(pos)
        self.assertEqual([(f.reason, f.price, f.closes) for f in fills], [(ls.R_STOP, 93.0, True)])

    def test_gap_down_fills_at_open(self):
        pos, fills = exit_step(crypto_pos(), Bar(90, 91, 89, 90))
        self.assertIsNone(pos)
        self.assertEqual(fills[0].price, 90)

    def test_plus7_then_breakeven_exit_next_bar(self):
        pos, fills = exit_step(crypto_pos(), Bar(100, 108, 99, 107))      # 양봉: O→L→H→C
        self.assertEqual(fills, [])
        self.assertEqual(pos.stop, 100.0)                                 # +7% 본전 스탑 발동
        pos2, fills2 = exit_step(pos, Bar(106, 106.5, 99, 99.5))
        self.assertIsNone(pos2)
        self.assertEqual([(f.reason, f.price) for f in fills2], [(ls.R_BE, 100.0)])
        self.assertAlmostEqual(proceeds(fills2), 100.0)                  # 손익 0원

    def test_plus7_and_breakeven_in_same_bearish_bar(self):
        pos, fills = exit_step(crypto_pos(), Bar(100, 108, 99, 99.5))     # 음봉: O→H→L→C
        self.assertIsNone(pos)
        self.assertEqual(fills[0].reason, ls.R_BE)

    def test_same_values_bullish_bar_stays_open(self):
        pos, fills = exit_step(crypto_pos(), Bar(100, 108, 99, 107.5))    # 저가가 먼저 → 아직 손절선 93
        self.assertIsNotNone(pos)
        self.assertEqual(fills, [])

    def test_early_tp_25pct_then_remaining_at_breakeven(self):
        pos, fills = exit_step(crypto_pos(), Bar(100, 110, 99.5, 109.5))
        self.assertEqual(rp(fills), [(ls.R_EARLY, 109.0)])
        self.assertAlmostEqual(fills[0].qty, 0.25)
        self.assertAlmostEqual(pos.qty, 0.75)
        self.assertAlmostEqual(pos.invested, 75.0)
        self.assertTrue(pos.partial_sold)
        self.assertEqual(pos.stop, 100.0)
        self.assertEqual(pos.peak, 110.0)
        self.assertEqual(pos.target, 136.0)                              # 원래 목표가 = 2차(전량) 목표
        pos2, fills2 = exit_step(pos, Bar(108, 108, 99, 99.2))
        self.assertIsNone(pos2)
        self.assertEqual([(f.reason, f.price) for f in fills2], [(ls.R_TRAIL, 100.0)])
        self.assertAlmostEqual(proceeds(fills + fills2), 102.25)          # +9% 에도 포지션 수익은 +2.25%

    def test_early_tp_then_original_target_sells_all_same_bar(self):
        pos, fills = exit_step(crypto_pos(), Bar(100, 140, 99.8, 139))
        self.assertIsNone(pos)
        self.assertEqual(rp(fills), [(ls.R_EARLY, 109.0), (ls.R_FINAL, 136.0)])
        self.assertAlmostEqual(fills[1].qty, 0.75)

    def test_first_target_30pct_and_raised_target(self):
        pos, fills = exit_step(stock_pos(), Bar(100, 108, 99.5, 107.8))
        self.assertEqual([(f.reason, f.price) for f in fills], [(ls.R_FIRST, 107.5)])
        self.assertAlmostEqual(fills[0].qty, 0.3)
        self.assertAlmostEqual(pos.qty, 0.7)
        self.assertAlmostEqual(pos.target, 107.5 + 7.5 * 1.5)            # 118.75
        self.assertEqual(pos.stop, 100.0)
        self.assertEqual(pos.peak, 108.0)

    def test_trend_continuation_trailing_stop(self):
        pos, _ = exit_step(stock_pos(), Bar(100, 108, 99.5, 107.8))
        pos, fills = exit_step(pos, Bar(108, 115, 107.9, 114.5))
        self.assertEqual(fills, [])
        self.assertEqual(pos.peak, 115.0)
        self.assertAlmostEqual(pos.stop, 103.5)                          # 115 × 0.9
        pos, fills = exit_step(pos, Bar(114, 114, 102, 102.5))
        self.assertIsNone(pos)
        self.assertEqual([(f.reason, round(f.price, 4)) for f in fills], [(ls.R_TRAIL, 103.5)])

    def test_trailing_below_breakeven_keeps_breakeven_stop(self):
        pos, _ = exit_step(stock_pos(), Bar(100, 108, 99.5, 107.8))      # 고점 108 → 108×0.9=97.2 < 본전
        pos, fills = exit_step(pos, Bar(107, 110, 106, 109))
        self.assertEqual(pos.stop, 100.0)                                # 고점 +11.1% 전까지 손절선은 본전
        self.assertEqual(fills, [])

    def test_stop_first_when_bar_touches_stop_and_take_profit(self):
        pos, fills = exit_step(crypto_pos(), Bar(100, 110, 92, 95))      # 음봉이라 경로상으론 고가 먼저지만
        self.assertIsNone(pos)
        self.assertEqual([(f.reason, f.price) for f in fills], [(ls.R_STOP, 93.0)])   # 동시 터치 → 손절 우선

    def test_gap_up_above_target_partial_at_open(self):
        pos, fills = exit_step(stock_pos(), Bar(110, 111, 109, 110.5))
        self.assertEqual([(f.reason, f.price) for f in fills], [(ls.R_FIRST, 110.0)])
        self.assertEqual(pos.stop, 100.0)

    def test_input_position_is_not_mutated(self):
        original = crypto_pos()
        exit_step(original, Bar(100, 110, 99.5, 109.5))
        self.assertEqual(original, crypto_pos())


class TestExitStepVariants(unittest.TestCase):
    """P2 A/B 용 파라미터 교체가 동작하는지."""

    def test_breakeven_only_after_partial(self):
        p = ExitParams(be_only_after_partial=True)
        pos, _ = exit_step(crypto_pos(), Bar(100, 108, 99, 107), p)
        self.assertEqual(pos.stop, 93.0)
        pos, fills = exit_step(pos, Bar(106, 106.5, 99, 99.5), p)
        self.assertIsNotNone(pos)
        self.assertEqual(fills, [])

    def test_disable_early_tp(self):
        pos, fills = exit_step(crypto_pos(), Bar(100, 110, 99.5, 109.5), ExitParams(early_tp_pct=None))
        self.assertEqual(fills, [])
        self.assertEqual(pos.stop, 100.0)

    def test_atr_trailing(self):
        p = ExitParams(trailing_atr_mult=3.0)
        pos, _ = exit_step(stock_pos(), Bar(100, 108, 99.5, 107.8), p)
        pos, _ = exit_step(pos, Bar(108, 115, 107.9, 114.5, atr=2.5), p)
        self.assertAlmostEqual(pos.stop, 115 - 7.5)

    def test_disable_breakeven(self):
        pos, _ = exit_step(crypto_pos(), Bar(100, 108, 99, 107), ExitParams(be_trigger_pct=None))
        self.assertEqual(pos.stop, 93.0)


def flat_rows(start, n, price=100.0):
    return [{"date": start + timedelta(days=i), "open": price, "high": price * 1.002, "low": price * 0.998,
             "close": price, "volume": 1.0} for i in range(n)]


class TestEngine(unittest.TestCase):
    D0 = date(2026, 1, 1)

    def make_sim(self, extra_bars, no_costs=True, score=14, **cfg_over):
        rows = flat_rows(self.D0, 130)
        signal_day = rows[-1]["date"]
        for i, (o, h, l, c) in enumerate(extra_bars, start=1):
            rows.append({"date": signal_day + timedelta(days=i), "open": o, "high": h, "low": l, "close": c, "volume": 1})
        inst = ls.Instrument("KR", "033780", "KT&G", rows)
        sig = {"score": score, "reason": "t", "ratio": 1.0, "atr": 2.5, "close": 100.0, "gain7": 0.0}
        inst.signal = lambda d: sig if d == signal_day else None
        cfg = ls.SimConfig(start=signal_day, end=rows[-1]["date"], **cfg_over)
        if no_costs:
            cfg.fee, cfg.sell_tax, cfg.slippage = {}, {}, 0.0
        return ls.Simulator([inst], cfg), cfg

    def test_market_specific_entry_params_keep_hard_cap(self):
        ep = ls.EntryParams(atr_sl_mult=2.0)                         # 2.0 ATR = -5% (하드캡 -7% 안쪽)
        sim, _ = self.make_sim([(100, 101, 99, 100)], entry_params_by_market={"KR": ep})
        sim.run()
        self.assertAlmostEqual(sim.closed[0].initial_stop, 95.0)
        ep_wide = ls.EntryParams(atr_sl_mult=4.0)                    # -10% 요청 → 하드캡 -7% 로 제한
        sim, _ = self.make_sim([(100, 101, 99, 100)], entry_params_by_market={"KR": ep_wide})
        sim.run()
        self.assertAlmostEqual(sim.closed[0].initial_stop, 93.0)

    def test_market_specific_exit_params(self):
        bars = [(100, 101, 99.5, 100.5), (100.5, 107.2, 100.2, 107), (106, 106, 99, 99.5)]
        sim, _ = self.make_sim(bars, exit_params_by_market={"KR": ExitParams(be_trigger_pct=None)})
        sim.run()
        self.assertEqual(sim.closed[0].exit_reason, ls.R_END)        # 본전 스탑 비활성 → 99 에서 안 팔림
        sim, _ = self.make_sim(bars, exit_params_by_market={"CRYPTO": ExitParams(be_trigger_pct=None)})
        sim.run()
        self.assertEqual(sim.closed[0].exit_reason, ls.R_BE)         # 다른 시장 설정은 KR 에 영향 없음

    def test_min_tech_score(self):
        sim, _ = self.make_sim([(100, 101, 99, 100)], score=9)
        sim.run()
        self.assertEqual(sim.closed, [])                             # 운영 기준 10점 미만 → 미진입
        sim, _ = self.make_sim([(100, 101, 99, 100)], score=9, min_tech_score={"KR": 8})
        sim.run()
        self.assertEqual(len(sim.closed), 1)

    def test_market_contribution_and_mdd(self):
        sim, _ = self.make_sim([(100, 101, 99, 100), (99, 99.5, 96, 96.5)])
        rep = sim.run()
        kr = rep["by_market"]["KR"]
        self.assertAlmostEqual(kr["contrib_return_pct"], rep["total_return_pct"])
        self.assertGreater(kr["mdd_pct"], 0)
        self.assertEqual(rep["by_market"]["CRYPTO"]["contrib_return_pct"], 0.0)

    def test_next_open_entry_and_stop_exit_minus_1R(self):
        sim, cfg = self.make_sim([(100, 101, 99, 100), (99, 99.5, 96, 96.5)])
        rep = sim.run()
        rec = sim.closed[0]
        self.assertEqual(rec.entry_date, self.D0 + timedelta(days=130))   # 신호 다음 날 시가
        self.assertEqual(rec.entry_price, 100.0)
        self.assertEqual(rec.initial_stop, 97.5)
        self.assertEqual(rec.exit_reason, ls.R_STOP)
        self.assertAlmostEqual(rec.ret_pct, -2.5)
        self.assertAlmostEqual(rec.r_multiple, -1.0)
        self.assertAlmostEqual(rec.cost_krw, ls.calc_position_krw(cfg.initial_capital, 1.0))   # 10% 사이징
        self.assertAlmostEqual(rep["all"]["expectancy_R"], -1.0)
        self.assertLess(rep["total_return_pct"], 0)

    def test_costs_reduce_result(self):
        sim, _ = self.make_sim([(100, 101, 99, 100), (99, 99.5, 96, 96.5)], no_costs=False)
        sim.run()
        rec = sim.closed[0]
        self.assertAlmostEqual(rec.entry_price, 100.1)                 # 슬리피지 0.1%
        self.assertLess(rec.ret_pct, -2.5)                             # 수수료·거래세·슬리피지만큼 더 나쁨

    def test_chase_cancel(self):
        sim, _ = self.make_sim([(102, 103, 101, 102)])
        sim.run()
        self.assertEqual(sim.closed, [])
        self.assertEqual(sim.stats["chase_cancel"], 1)

    def test_breakeven_after_7pct_counted(self):
        sim, _ = self.make_sim([(100, 101, 99.5, 100.5), (100.5, 107.2, 100.2, 107), (106, 106, 99, 99.5)])
        rep = sim.run()
        a = rep["all"]
        self.assertEqual(a["reached_7pct"], 1)
        self.assertEqual(a["be_after_7pct"], 1)
        self.assertEqual(a["exit_reasons"], {ls.R_BE: 1})

    def test_end_of_period_close(self):
        sim, _ = self.make_sim([(100, 101, 99.5, 100.5), (100.5, 102, 100, 101)])
        rep = sim.run()
        self.assertEqual(sim.closed[0].exit_reason, ls.R_END)
        self.assertEqual(rep["excluding_end_of_period"]["positions"], 0)


class TestSummary(unittest.TestCase):
    def rec(self, ret, mfe, reason, risk=7.0):
        r = ls.PositionRecord("X", "CRYPTO", date(2026, 1, 1), 100.0, 100.0 - risk, 136.0)
        r.cost_krw = 1_000_000
        r.proceeds_krw = 1_000_000 * (1 + ret / 100)
        r.mfe_pct = mfe
        r.exit_reason = reason
        r.fills = [{"date": "2026-01-02", "reason": reason, "qty": 1.0, "price": 100 + ret, "buy_price": 100.0}]
        return r

    def test_position_level_metrics(self):
        recs = [self.rec(2.25, 9.5, ls.R_TRAIL), self.rec(0.0, 8.0, ls.R_BE), self.rec(-7.0, 1.0, ls.R_STOP)]
        cfg = ls.SimConfig(date(2026, 1, 1), date(2026, 2, 1))
        rep = ls.summarize(recs, [(date(2026, 1, 1), 1e7), (date(2026, 1, 2), 9.9e6)], cfg)
        a = rep["all"]
        self.assertEqual((a["wins"], a["losses"], a["breakeven"]), (1, 1, 1))
        self.assertAlmostEqual(a["win_rate_ex_be"], 0.5)
        self.assertAlmostEqual(a["profit_factor"], 22_500 / 70_000)
        self.assertAlmostEqual(a["expectancy_R"], (2.25 / 7 + 0 - 1) / 3)
        self.assertEqual(a["reached_7pct"], 2)
        self.assertAlmostEqual(a["be_after_7pct_ratio"], 0.5)
        self.assertAlmostEqual(a["giveback_after_7pct_ratio"], 1.0)
        self.assertAlmostEqual(rep["max_drawdown_pct"], 1.0)
        self.assertIn("포지션 단위", ls.format_report(rep))


class TestRegime(unittest.TestCase):
    def series(self, closes):
        return ls.RegimeSeries([{"date": date(2026, 1, 1) + timedelta(days=i), "close": c} for i, c in enumerate(closes)])

    def test_btc_buffer(self):
        up = self.series([100 + i for i in range(40)])
        flat = self.series([100.0] * 40)
        d = date(2026, 1, 1) + timedelta(days=39)
        self.assertEqual(ls.btc_multiplier(up, d), 1.0)
        self.assertEqual(ls.btc_multiplier(flat, d), 0.0)       # EMA20 + 1.5% 미달
        self.assertEqual(ls.btc_multiplier(None, d), 1.0)       # 운영과 같은 fail-open
        # P3 실험: 축소 진입 구간 / 버퍼 0
        self.assertEqual(ls.btc_multiplier(flat, d, 0.015, -0.015, 0.5), 0.5)   # gap 0 ∈ (-1.5%, +1.5%]
        self.assertEqual(ls.btc_multiplier(flat, d, 0.0), 0.0)                  # gap 0 은 '> 0' 아님
        down = self.series([100.0] * 39 + [97.0])
        self.assertEqual(ls.btc_multiplier(down, d, 0.015, -0.015, 0.5), 0.0)   # -1.5% 미만은 차단 유지

    def test_stock_regime_levels(self):
        d = date(2026, 1, 1) + timedelta(days=39)
        self.assertEqual(ls.stock_regime_multiplier([self.series([100 + i for i in range(40)])], d), 1.0)
        self.assertEqual(ls.stock_regime_multiplier([self.series([100.0] * 39 + [98.5])], d), 0.5)
        self.assertEqual(ls.stock_regime_multiplier([self.series([100.0] * 39 + [90.0])], d), 0.0)


class FakeResp:
    def __init__(self, data, status=200):
        self._data = data
        self.status_code = status
        self.ok = status == 200

    def json(self):
        return self._data


class TestUpbitPagination(unittest.TestCase):
    def test_paginates_with_to_and_filters_range(self):
        end = date(2026, 12, 9)
        all_days = [end - timedelta(days=i) for i in range(350)]          # 최신 → 과거

        def candle(d):
            return {"candle_date_time_utc": f"{d.isoformat()}T00:00:00", "opening_price": 1, "high_price": 2,
                    "low_price": 0.5, "trade_price": 1.5, "candle_acc_trade_volume": 10}

        calls = []

        def get(url, params=None, timeout=None):
            calls.append(dict(params))
            to_day = date.fromisoformat(params["to"][:10])
            page = [d for d in all_days if d < to_day][:200]
            return FakeResp([candle(d) for d in page])

        session = mock.Mock(get=get)
        rows = ls.fetch_upbit_daily("BTC", end - timedelta(days=299), end, session=session, sleep_sec=0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["to"], "2026-12-10 00:00:00")
        self.assertEqual(calls[1]["to"], f"{(end - timedelta(days=199)).isoformat()} 00:00:00")
        self.assertEqual(len(rows), 300)
        self.assertEqual(rows[0]["date"], end - timedelta(days=299))
        self.assertEqual(rows[-1]["date"], end)
        self.assertEqual(calls[0]["market"], "KRW-BTC")


if __name__ == "__main__":
    unittest.main()
