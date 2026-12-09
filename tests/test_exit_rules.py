"""strategy/exit_rules.py 단위 테스트 + 운영 bot_monitor ↔ 오프라인 live_sim 동일성(parity) 테스트.

동일성 테스트: 같은 가격 경로(감시 틱 시퀀스)를
  (A) 실제 bots.bot_monitor.check_active_trades (DB 는 상태를 기억하는 가짜 저장소, 가상 거래 모드)
  (B) backtesting.live_sim._tick (일봉 엔진이 쓰는 감시 1회 판정)
에 각각 흘려 보내고, 매 틱 손절선·목표가·최고가·분할 여부·잔량과 체결(사유·수량·가격)이 같은지 확인한다.
"""
import random
import unittest
from unittest import mock

from tests import _bootstrap  # noqa: F401  (.env/DB 차단 스텁을 먼저 적용)

import config
from strategy import exit_rules as er
from strategy.exit_rules import ExitParams, ExitState, decide_exit
from backtesting import live_sim as ls
from infra import db_client, telegram_ui
from bots import bot_monitor

BASE = er.build_exit_params("baseline")
D = er.build_exit_params("d")


class TestDecideExitBaseline(unittest.TestCase):
    def st(self, **over):
        s = dict(buy_price=100.0, target=130.0, stop=93.0, peak=0.0, partial_sold=False, atr=10.0)
        s.update(over)
        return ExitState(**s)

    def test_hold_inside_range(self):
        d = decide_exit(self.st(), 104.0, BASE)
        self.assertEqual((d.action, d.be_raised, d.stop), (er.HOLD, False, 93.0))

    def test_breakeven_raised_at_7pct(self):
        d = decide_exit(self.st(), 107.0, BASE)
        self.assertEqual((d.action, d.be_raised, d.stop), (er.HOLD, True, 100.0))

    def test_early_tp_at_9pct(self):
        d = decide_exit(self.st(), 109.0, BASE)
        self.assertEqual((d.action, d.reason, d.sell_ratio), (er.EARLY_TP, er.R_EARLY, 0.25))
        self.assertTrue(d.be_raised)
        self.assertEqual((d.stop, d.peak, d.target), (100.0, 109.0, 130.0))

    def test_first_tp_raises_target_and_locks_breakeven(self):
        d = decide_exit(self.st(target=107.5, stop=97.5), 108.0, BASE)
        self.assertEqual((d.action, d.sell_ratio), (er.FIRST_TP, 0.30))
        self.assertAlmostEqual(d.target, 108 + 8 * 1.5)
        self.assertEqual((d.stop, d.peak), (100.0, 108.0))
        self.assertEqual(er.first_tp_levels(110.0, 100.0, BASE), (125.0, 100.0))

    def test_trailing_pct_after_partial(self):
        d = decide_exit(self.st(partial_sold=True, stop=100.0, peak=110.0), 120.0, BASE)
        self.assertEqual(d.action, er.TRAIL)
        self.assertTrue(d.peak_changed and d.stop_changed)
        self.assertAlmostEqual(d.stop, 108.0)                         # 120 × 0.9

    def test_trailing_never_lowers_stop(self):
        d = decide_exit(self.st(partial_sold=True, stop=100.0, peak=105.0), 106.0, BASE)
        self.assertEqual((d.action, d.stop), (er.TRAIL, 100.0))       # 95.4 < 100 → 유지, 최고가만 갱신
        self.assertFalse(d.stop_changed)

    def test_sell_all_reasons(self):
        self.assertEqual(decide_exit(self.st(), 92.0, BASE).reason, er.R_STOP)
        self.assertEqual(decide_exit(self.st(stop=100.0), 99.0, BASE).reason, er.R_BE)
        self.assertEqual(decide_exit(self.st(stop=100.0, partial_sold=True, peak=110), 99.0, BASE).reason, er.R_TRAIL)
        self.assertEqual(decide_exit(self.st(partial_sold=True, stop=100.0, peak=120), 131.0, BASE).reason, er.R_FINAL)

    def test_peak_missing_is_initialized(self):
        d = decide_exit(self.st(partial_sold=True, stop=100.0, peak=0.0), 104.0, BASE)
        self.assertEqual((d.action, d.peak, d.peak_changed), (er.TRAIL, 104.0, True))


class TestDecideExitProfileD(unittest.TestCase):
    def test_d_has_no_breakeven_or_early_tp_before_partial(self):
        s = ExitState(100.0, 130.0, 93.0, atr=10.0)
        d = decide_exit(s, 112.0, D)
        self.assertEqual((d.action, d.be_raised, d.stop), (er.HOLD, False, 93.0))

    def test_d_breakeven_after_partial_and_atr_trailing(self):
        s = ExitState(100.0, 150.0, 95.0, peak=130.0, partial_sold=True, atr=10.0)
        d = decide_exit(s, 140.0, D)
        self.assertTrue(d.be_raised)                                   # 분할 이후에는 본전 스탑 적용
        self.assertAlmostEqual(d.stop, 140.0 - 2.0 * 10.0)             # 고점 - 2.0×ATR

    def test_d_without_entry_atr_falls_back_to_pct(self):
        s = ExitState(100.0, 150.0, 100.0, peak=130.0, partial_sold=True, atr=None)
        self.assertAlmostEqual(decide_exit(s, 140.0, D).stop, 126.0)   # 140 × 0.9

    def test_profiles_from_config(self):
        cfg = mock.Mock(EXIT_PROFILE="d", EXIT_PROFILE_BY_MARKET={"CRYPTO": "baseline"},
                        EARLY_TP_PCT=9.0, EARLY_TP_RATIO=0.25, EXIT_D_TRAILING_ATR_MULT=2.5)
        self.assertEqual(er.params_from_config(cfg, "KR").trailing_atr_mult, 2.5)
        self.assertEqual(er.params_from_config(cfg, "CRYPTO").profile, "baseline")
        cfg.EXIT_PROFILE = "typo"
        self.assertEqual(er.params_from_config(cfg, "KR").profile, "baseline")   # 알 수 없는 값 → 현행 규칙

    def test_config_default_is_baseline(self):
        self.assertEqual(config.EXIT_PROFILE, "baseline")
        self.assertEqual(er.params_from_config(config, "CRYPTO"), BASE)
        self.assertEqual(BASE, ExitParams())                            # live_sim 기본값 = 운영 baseline


class TestLiveSimUsesSharedRules(unittest.TestCase):
    def test_same_classes_and_function(self):
        self.assertIs(ls.ExitParams, er.ExitParams)
        self.assertEqual(ls.R_TRAIL, er.R_TRAIL)
        with mock.patch.object(er, "decide_exit", wraps=er.decide_exit) as spy:
            ls.exit_step(ls.Position("X", "KR", 1.0, 100.0, 100.0, 130.0, 93.0, atr=10.0), ls.Bar(100, 104, 99, 103))
        self.assertGreater(spy.call_count, 0)


# ---------------------------------------------------------------------------
# 동일성 (parity): 실제 bot_monitor.check_active_trades vs live_sim._tick
# ---------------------------------------------------------------------------
class FakeTradeStore:
    """bot_monitor 가 호출하는 db_client 쓰기 함수를 받아 거래 1건의 상태를 갱신하는 가짜 저장소."""

    def __init__(self, trade):
        self.trade = trade
        self.fills = []          # (kind, qty, price, reason_text)

    def active(self):
        return [dict(self.trade)] if self.trade["status"] == "active" else []

    def stop_loss(self, trade_id, v):
        self.trade["stop_loss"] = v

    def peak(self, trade_id, v):
        self.trade["peak_price"] = v

    def partial(self, active_trade, sell_price, reason, sold_ratio=0.5):
        q = float(active_trade["quantity"]) * sold_ratio
        self.fills.append(("partial", q, sell_price, reason))
        self.trade["quantity"] = float(active_trade["quantity"]) - q
        self.trade["investment_amount"] = float(active_trade["investment_amount"]) * (1 - sold_ratio)
        self.trade["partial_sold"] = True
        return True

    def add_position(self, trade_id, new_quantity, new_investment, new_buy_price, new_target, new_stop_loss, **kw):
        self.trade.update(quantity=new_quantity, investment_amount=new_investment, buy_price=new_buy_price,
                          target_price=new_target, stop_loss=new_stop_loss)
        return True

    def sold(self, trade_id, sell_price, reason):
        self.fills.append(("all", float(self.trade["quantity"]), sell_price, reason))
        self.trade["status"] = "sold"
        self.trade["quantity"] = 0.0          # 전량 청산 후 잔량 0 (live_sim 과 같은 표현)
        return True


def random_path(seed, n=250, vol=0.03):
    rnd = random.Random(seed)
    p, out = 100.0, []
    drift = rnd.uniform(-0.004, 0.006)
    for _ in range(n):
        p *= 1 + rnd.gauss(drift, vol)
        out.append(round(max(p, 1.0), 6))
    return out


class TestMonitorSimParity(unittest.TestCase):
    def setUp(self):
        _bootstrap.reset_safety()
        patches = [
            mock.patch.object(config, "LIVE_CRYPTO", False),
            mock.patch.object(telegram_ui, "send_telegram_message"),
            mock.patch.object(telegram_ui, "get_exchange_rate", return_value=1300.0),
            mock.patch.object(db_client, "get_bot_settings", return_value={"global_pause": False, "paused_tickers": []}),
            mock.patch.object(db_client, "update_active_trade_current_price"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_bot(self, trade, prices, profile):
        store = FakeTradeStore(trade)
        states = []
        with mock.patch.object(config, "EXIT_PROFILE", profile), \
             mock.patch.object(db_client, "get_active_trades", side_effect=store.active), \
             mock.patch.object(db_client, "update_trade_stop_loss", side_effect=store.stop_loss), \
             mock.patch.object(db_client, "update_peak_price", side_effect=store.peak), \
             mock.patch.object(db_client, "update_trade_partial_sell", side_effect=store.partial), \
             mock.patch.object(db_client, "update_trade_add_position", side_effect=store.add_position), \
             mock.patch.object(db_client, "update_trade_sold", side_effect=store.sold):
            for px in prices:
                if store.trade["status"] != "active":
                    break
                with mock.patch.object(bot_monitor, "_prefetch_prices", return_value={trade["ticker"]: px}):
                    bot_monitor.check_active_trades()
                t = store.trade
                states.append((round(float(t["stop_loss"]), 9), round(float(t["target_price"]), 9),
                               round(float(t.get("peak_price") or 0), 9), bool(t["partial_sold"]),
                               round(float(t["quantity"]), 12), t["status"]))
        return store, states

    def run_sim(self, trade, prices, params):
        st = {"qty": float(trade["quantity"]), "buy_price": float(trade["buy_price"]),
              "invested": float(trade["investment_amount"]), "target": float(trade["target_price"]),
              "stop": float(trade["stop_loss"]), "peak": 0.0, "partial_sold": False, "closed": False}
        atr = trade.get("entry_atr")
        fills, states = [], []
        for px in prices:
            if st["closed"]:
                break
            ls._tick(st, px, params, fills, atr)
            states.append((round(st["stop"], 9), round(st["target"], 9), round(st["peak"] or 0, 9),
                           bool(st["partial_sold"]), round(st["qty"], 12), "sold" if st["closed"] else "active"))
        return fills, states

    def assert_parity(self, seed, profile, with_atr):
        rnd = random.Random(seed * 7 + 1)
        atr = rnd.uniform(1.5, 9.0)
        target, stop = ls.initial_levels(100.0, atr)
        trade = {"id": seed, "market": rnd.choice(["CRYPTO", "KR", "US"]), "ticker": "T", "name": "T",
                 "buy_price": 100.0, "target_price": target, "stop_loss": stop, "peak_price": 0,
                 "quantity": 1.0, "investment_amount": 100.0, "partial_sold": False, "is_live": False,
                 "status": "active", "buy_time": "2026-12-01T00:00:00+00:00",
                 "entry_atr": atr if with_atr else None}
        prices = random_path(seed)
        params = er.build_exit_params(profile)
        store, bot_states = self.run_bot(dict(trade), prices, profile)
        sim_fills, sim_states = self.run_sim(trade, prices, params)
        ctx = f"seed={seed} profile={profile} atr={'Y' if with_atr else 'N'}"
        self.assertEqual(bot_states, sim_states, ctx)
        self.assertEqual(len(store.fills), len(sim_fills), ctx)
        for (kind, q, px, text), f in zip(store.fills, sim_fills):
            self.assertAlmostEqual(q, f.qty, places=12, msg=ctx)
            self.assertAlmostEqual(px, f.price, places=9, msg=ctx)
            self.assertEqual(kind == "all", f.closes, ctx)
            if f.closes:
                self.assertEqual(text, bot_monitor._sell_all_reason_text(f.reason, params), ctx)
            else:
                self.assertEqual(text.startswith("조기"), f.reason == er.R_EARLY, ctx)
        return len(sim_fills)

    def test_random_paths_baseline_and_d(self):
        total_fills = 0
        for seed in range(200):
            for profile in ("baseline", "d"):
                for with_atr in (True, False):
                    total_fills += self.assert_parity(seed, profile, with_atr)
        self.assertGreater(total_fills, 300)                    # 경로들이 실제로 다양한 청산을 거쳤는지

    def test_parity_covers_all_actions(self):
        """대표 경로에서 조기 익절·1차 익절·트레일링·전량 청산이 모두 나오는지 (테스트 자체의 커버리지 확인)."""
        reasons = set()
        for seed in range(200):
            for profile in ("baseline", "d"):
                trade_prices = random_path(seed)
                params = er.build_exit_params(profile)
                atr = random.Random(seed * 7 + 1).uniform(1.5, 9.0)
                target, stop = ls.initial_levels(100.0, atr)
                st = {"qty": 1.0, "buy_price": 100.0, "invested": 100.0, "target": target, "stop": stop,
                      "peak": 0.0, "partial_sold": False, "closed": False}
                fills = []
                for px in trade_prices:
                    if st["closed"]:
                        break
                    ls._tick(st, px, params, fills, atr)
                reasons |= {f.reason for f in fills}
        self.assertTrue({er.R_EARLY, er.R_FIRST, er.R_FINAL, er.R_STOP, er.R_BE, er.R_TRAIL} <= reasons, reasons)


if __name__ == "__main__":
    unittest.main()
