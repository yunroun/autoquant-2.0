"""단계 ① (sql/v8 대응 코드) 단위 테스트: 회계 환율 수정, PGRST204 하위 호환, 시장·모드별 ON/OFF,
실전 소액 캡, ai_logs decision/gate 기록, 포지션 단위 집계. (DB·거래소·LLM 호출은 전부 스텁/mock)"""
import importlib.util
import os
import sys
import types
import unittest
from unittest import mock

from tests import _bootstrap
from tests._bootstrap import FakeSupabase, FakeResult

import config
from infra import db_client, telegram_ui
import market.upbit_api as upbit_api
from bots import bot_crypto, weekly_briefing


class PGRST204Supabase(FakeSupabase):
    """insert/update payload 에 v8 컬럼이 있으면 PostgREST 'column not in schema cache' 오류를 내는 v7 DB 흉내."""

    def __init__(self, v8_keys, data=None, returning=None):
        super().__init__(data)
        self.v8_keys = set(v8_keys)
        self.returning = returning or []

    def table(self, name):
        client = self
        q = super().table(name)
        orig_execute = q.execute

        def execute():
            for (m, args, _k) in q.calls:
                if m in ("insert", "update") and args and self.v8_keys & set(args[0]):
                    client.executed.append((name, q.calls))
                    raise RuntimeError("{'code': 'PGRST204', 'message': \"Could not find the 'x' column of "
                                       "'trades' in the schema cache\"}")
            res = orig_execute()
            return FakeResult(client.returning) if client.returning else res
        q.execute = execute
        return q


class TestPortfolioValueFx(unittest.TestCase):
    ROWS = [
        {"market": "US", "buy_price": 10, "sell_price": 12, "quantity": 10},        # +20$ → +27,000원
        {"market": "KR", "buy_price": 1000, "sell_price": 900, "quantity": 10},     # -1,000원
        {"market": "CRYPTO", "buy_price": 100, "sell_price": 110, "quantity": 1},   # +10원
    ]

    def run_pv(self, **kw):
        fake = FakeSupabase({"trades": self.ROWS})
        with mock.patch.object(db_client, "get_supabase", return_value=fake), \
             mock.patch.object(config, "USD_KRW_FALLBACK", 1350), \
             mock.patch.object(config, "INITIAL_VIRTUAL_BUDGET", 10_000_000):
            return db_client.get_portfolio_value(**kw), fake

    def test_usd_pnl_converted_with_fallback_fx(self):
        pv, _ = self.run_pv()
        self.assertAlmostEqual(pv, 10_000_000 + 27_000 - 1_000 + 10)    # 과거 버그: +20 (USD 그대로)

    def test_explicit_fx_and_live_filter(self):
        pv, fake = self.run_pv(fx=1400, is_live=False)
        self.assertAlmostEqual(pv, 10_000_000 + 28_000 - 990)
        calls = fake.executed[0][1]
        self.assertIn(("eq", ("is_live", False), {}), calls)

    def test_no_filter_by_default(self):
        _, fake = self.run_pv()
        self.assertFalse(any(c[0] == "eq" and c[1][0] == "is_live" for c in fake.executed[0][1]))


class TestTradeWritesV8(unittest.TestCase):
    def test_insert_trade_writes_v8_and_returns_id(self):
        fake = FakeSupabase({"trades": [{"id": 42}]})
        with mock.patch.object(db_client, "get_supabase", return_value=fake):
            rid = db_client.insert_trade("CRYPTO", "SOL", "SOL", 100, 130, 93, 100, 1, is_live=False,
                                         entry_atr=5.0)
        self.assertEqual(rid, 42)
        p = fake.payloads("trades", "insert")[0]
        self.assertEqual((p["entry_atr"], p["initial_stop"], p["is_live"]), (5.0, 93, False))
        self.assertEqual(len(p["position_id"]), 36)

    def test_insert_trade_returns_true_without_id(self):
        with mock.patch.object(db_client, "get_supabase", return_value=FakeSupabase()):
            self.assertIs(db_client.insert_trade("KR", "005930", "S", 1, 2, 0.5, 1, 1), True)

    def test_insert_trade_pgrst204_fallback(self):
        fake = PGRST204Supabase(db_client.V8_TRADE_COLUMNS, returning=[{"id": 7}])
        with mock.patch.object(db_client, "get_supabase", return_value=fake):
            self.assertEqual(db_client.insert_trade("KR", "005930", "S", 1, 2, 0.5, 1, 1, entry_atr=0.1), 7)
        inserts = fake.payloads("trades", "insert")
        self.assertEqual(len(inserts), 2)
        self.assertFalse(set(db_client.V8_TRADE_COLUMNS) & set(inserts[1]))

    def test_other_errors_are_not_retried(self):
        bad = FakeSupabase(fail_tables={"trades"})
        with mock.patch.object(db_client, "get_supabase", return_value=bad):
            self.assertFalse(db_client.insert_trade("KR", "005930", "S", 1, 2, 0.5, 1, 1))
        self.assertEqual(len(bad.payloads("trades", "insert")), 1)

    def test_add_position_fallback_and_plain(self):
        fake = PGRST204Supabase(db_client.V8_TRADE_COLUMNS)
        with mock.patch.object(db_client, "get_supabase", return_value=fake):
            self.assertTrue(db_client.update_trade_add_position(1, 2, 200, 100, 130, 93, entry_atr=5.0, initial_stop=93))
            self.assertTrue(db_client.update_trade_add_position(1, 2, 200, 100, 130, 93))
        ups = fake.payloads("trades", "update")
        self.assertEqual([("entry_atr" in u) for u in ups], [True, False, False])

    def test_partial_sell_copies_position_id(self):
        fake = FakeSupabase()
        trade = {"id": 1, "market": "CRYPTO", "ticker": "SOL", "name": "SOL", "buy_price": 100, "target_price": 130,
                 "stop_loss": 93, "quantity": 1.0, "investment_amount": 100, "buy_time": "t", "is_live": False,
                 "position_id": "pid-1", "entry_atr": 5.0, "initial_stop": 93}
        with mock.patch.object(db_client, "get_supabase", return_value=fake):
            self.assertTrue(db_client.update_trade_partial_sell(trade, 110, "r", 0.3))
        sold = fake.payloads("trades", "insert")[0]
        self.assertEqual((sold["position_id"], sold["entry_atr"], sold["initial_stop"]), ("pid-1", 5.0, 93))
        legacy = dict(trade)
        for k in db_client.V8_TRADE_COLUMNS:
            legacy.pop(k)
        fake2 = FakeSupabase()
        with mock.patch.object(db_client, "get_supabase", return_value=fake2):
            db_client.update_trade_partial_sell(legacy, 110, "r", 0.3)
        self.assertNotIn("position_id", fake2.payloads("trades", "insert")[0])


class TestMarketModes(unittest.TestCase):
    def test_entry_mode_matrix(self):
        mode = db_client.market_entry_mode
        self.assertEqual(mode({}, "CRYPTO", True), None)                            # 빈 설정 = 조회 실패 취급
        legacy = {"global_pause": False}
        self.assertEqual(mode(legacy, "CRYPTO", True), "live")                      # v8 전: 기존 동작
        self.assertEqual(mode(legacy, "CRYPTO", False), "virtual")
        s = {"crypto_live_enabled": False, "crypto_virtual_enabled": True}
        self.assertEqual(mode(s, "CRYPTO", True), "virtual")                        # 실전 OFF → 가상 강등
        s = {"crypto_live_enabled": False, "crypto_virtual_enabled": False}
        self.assertIsNone(mode(s, "CRYPTO", True))
        s = {"crypto_live_enabled": True, "crypto_virtual_enabled": False}
        self.assertIsNone(mode(s, "CRYPTO", False))                                 # 가상 모드인데 가상 OFF
        self.assertEqual(mode({"kr_virtual_enabled": False, "us_virtual_enabled": True}, "KR", False), None)
        self.assertEqual(mode({"kr_virtual_enabled": False, "us_virtual_enabled": True}, "US", False), "virtual")
        self.assertIsNone(mode({"_fetch_failed": True, "crypto_virtual_enabled": True}, "CRYPTO", False))

    def test_caps(self):
        with mock.patch.object(config, "LIVE_CRYPTO_CAP_CEILING_KRW", 1_000_000):
            self.assertEqual(db_client.live_crypto_caps({}), (None, None))
            self.assertEqual(db_client.live_crypto_caps({"live_crypto_max_order_krw": "50000",
                                                         "live_crypto_max_exposure_krw": 5e9}), (50000.0, 1_000_000))
            self.assertEqual(db_client.live_crypto_caps({"live_crypto_max_order_krw": "abc",
                                                         "live_crypto_max_exposure_krw": -1}), (0.0, 0.0))

    def test_filter_trades_by_mode(self):
        rows = [{"is_live": True, "market": "CRYPTO"}, {"is_live": False, "market": "CRYPTO"},
                {"is_live": None, "market": "KR"}]
        self.assertEqual(len(db_client.filter_trades_by_mode(rows, "live")), 1)
        self.assertEqual(len(db_client.filter_trades_by_mode(rows, "virtual")), 2)
        self.assertEqual(len(db_client.filter_trades_by_mode(rows, "virtual", market="KR")), 1)

    def test_apply_live_caps(self):
        cap = bot_crypto.apply_live_caps
        self.assertEqual(cap(500_000, 0, None, None), (500_000, None))
        self.assertEqual(cap(500_000, 0, 50_000, None), (50_000, None))
        amt, why = cap(500_000, 0, 3_000, None)
        self.assertIn("최소 주문", why)
        amt, why = cap(500_000, 180_000, 50_000, 200_000)
        self.assertEqual(amt, 50_000)
        self.assertIn("총 노출 캡", why)
        self.assertEqual(cap(500_000, 150_000, 50_000, 200_000), (50_000, None))


CAND = {"market": "KRW-SOL", "name": "SOL", "price": 100.0, "score": 20, "internal_reason": "t",
        "ratio": 1.0, "atr": 5.0, "rsi": 55.0, "macd_hist": 1.0, "ema20": 95.0, "gain_7d_pct": 0.01}


class TestCryptoModeAndCaps(unittest.TestCase):
    def setUp(self):
        _bootstrap.reset_safety()
        bot_crypto._alerted_today.clear()
        self.sent = []
        sink = lambda msg, bot_type="stock": self.sent.append(msg)  # noqa: E731
        self.settings = {"global_pause": False, "paused_tickers": []}
        self.active = []
        m = [
            mock.patch.object(bot_crypto, "send_telegram_message", side_effect=sink),
            mock.patch.object(telegram_ui, "send_telegram_message", side_effect=sink),
            mock.patch.object(bot_crypto, "translate_to_beginner", return_value="쉬운 설명"),
            mock.patch("market.crypto_market.get_btc_trend_multiplier", return_value=1.0),
            mock.patch("market.crypto_market.get_current_crypto_price", return_value=100.0),
            mock.patch.object(bot_crypto, "get_crypto_candidates", side_effect=lambda: [dict(CAND)]),
            mock.patch.object(db_client, "get_bot_settings", side_effect=lambda: self.settings),
            mock.patch.object(db_client, "set_global_pause", return_value=True),
            mock.patch.object(db_client, "get_realized_pnl_since", return_value=0.0),
            mock.patch.object(db_client, "get_cooldown_tickers", return_value=set()),
            mock.patch.object(db_client, "get_recent_sold_tickers", return_value={}),
            mock.patch.object(db_client, "count_new_crypto_entries_today", return_value=0),
            mock.patch.object(db_client, "get_active_trades", side_effect=lambda: list(self.active)),
            mock.patch.object(db_client, "get_portfolio_value", return_value=10_000_000),
            mock.patch.object(upbit_api, "get_total_krw_value", return_value=10_000_000),
            mock.patch("ai.ai_engine.get_ai_score", return_value=(8, "good", 1.0)),
        ]
        for p in m:
            p.start()
        self.addCleanup(mock.patch.stopall)
        self.buy = mock.patch.object(upbit_api, "buy_market_order", return_value=(True, 100.0, 0.5, "ok")).start()
        self.insert = mock.patch.object(db_client, "insert_trade", return_value=11).start()
        self.gate = mock.patch.object(db_client, "update_ai_log_gate", return_value=True).start()
        mock.patch("ai.ai_engine.pop_last_log_id", return_value=555, create=True).start()

    def test_live_off_virtual_on_records_virtual_without_order(self):
        self.settings.update(crypto_live_enabled=False, crypto_virtual_enabled=True)
        with mock.patch.object(config, "LIVE_CRYPTO", True):
            bot_crypto.run_crypto_bot()
        self.buy.assert_not_called()
        upbit_api.get_total_krw_value.assert_not_called()
        db_client.get_portfolio_value.assert_called_with(is_live=False)
        self.assertIs(self.insert.call_args.kwargs["is_live"], False)
        self.assertEqual(self.insert.call_args.kwargs["entry_atr"], 5.0)
        self.gate.assert_called_with(555, "ENTERED", trade_id=11, final_score=28)
        self.assertTrue(any(m.startswith(bot_crypto.VIRTUAL_TAG) for m in self.sent))

    def test_virtual_entries_ignore_live_positions_for_slots(self):
        self.settings.update(crypto_live_enabled=False, crypto_virtual_enabled=True)
        self.active = [{"id": i, "market": "CRYPTO", "ticker": f"L{i}", "is_live": True, "investment_amount": 1}
                       for i in range(5)]
        with mock.patch.object(config, "LIVE_CRYPTO", True):
            bot_crypto.run_crypto_bot()
        self.insert.assert_called_once()

    def test_both_off_skips_everything(self):
        self.settings.update(crypto_live_enabled=False, crypto_virtual_enabled=False)
        with mock.patch.object(config, "LIVE_CRYPTO", True):
            bot_crypto.run_crypto_bot()
        bot_crypto.get_crypto_candidates.assert_not_called()
        self.insert.assert_not_called()

    def test_live_order_cap_shrinks_amount(self):
        self.settings.update(live_crypto_max_order_krw=50_000)
        with mock.patch.object(config, "LIVE_CRYPTO", True):
            bot_crypto.run_crypto_bot()
        self.assertEqual(self.buy.call_args[0][1], 50_000)
        self.assertIs(self.insert.call_args.kwargs["is_live"], True)
        self.assertTrue(any(m.startswith(bot_crypto.LIVE_TAG) for m in self.sent))

    def test_live_exposure_cap_blocks(self):
        self.settings.update(live_crypto_max_order_krw=50_000, live_crypto_max_exposure_krw=100_000)
        self.active = [{"id": 1, "market": "CRYPTO", "ticker": "BTC", "is_live": True, "investment_amount": 80_000,
                        "quantity": 1, "buy_price": 80_000}]
        with mock.patch.object(config, "LIVE_CRYPTO", True):
            bot_crypto.run_crypto_bot()
        self.buy.assert_not_called()
        self.insert.assert_not_called()
        self.gate.assert_called_with(555, "REJECTED_LIVE_CAP", trade_id=None, final_score=28)

    def test_caps_do_not_apply_to_virtual_mode(self):
        self.settings.update(live_crypto_max_order_krw=50_000, live_crypto_max_exposure_krw=0)
        with mock.patch.object(config, "LIVE_CRYPTO", False):
            bot_crypto.run_crypto_bot()
        self.insert.assert_called_once()
        self.assertGreater(self.insert.call_args.kwargs["investment_amount"], 50_000)

    def test_order_failure_logged(self):
        self.buy.return_value = (False, 0, 0, "err")
        with mock.patch.object(config, "LIVE_CRYPTO", True):
            bot_crypto.run_crypto_bot()
        self.insert.assert_not_called()
        self.gate.assert_called_with(555, "ORDER_FAILED", trade_id=None, final_score=28)


class TestAiLogs(unittest.TestCase):
    def test_insert_ai_log_extended(self):
        fake = FakeSupabase({"ai_logs": [{"id": 9}]})
        with mock.patch.object(db_client, "get_supabase", return_value=fake):
            self.assertEqual(db_client.insert_ai_log("SOL", "r", 7, "BUY", "CRYPTO", tech_score=12, ai_ratio=0.8,
                                                     exit_profile="d", is_live=False), 9)
        p = fake.payloads("ai_logs", "insert")[0]
        self.assertEqual((p["decision"], p["tech_score"], p["exit_profile"], p["is_live"]), ("BUY", 12, "d", False))

    def test_insert_ai_log_fallback(self):
        fake = PGRST204Supabase(db_client.V8_AI_LOG_COLUMNS, returning=[{"id": 3}])
        with mock.patch.object(db_client, "get_supabase", return_value=fake):
            self.assertEqual(db_client.insert_ai_log("SOL", "r", 7, "BUY"), 3)
        legacy = fake.payloads("ai_logs", "insert")[1]
        self.assertEqual(set(legacy), {"ticker", "message", "score", "is_live", "timestamp"})

    def test_update_gate(self):
        fake = FakeSupabase()
        with mock.patch.object(db_client, "get_supabase", return_value=fake):
            self.assertFalse(db_client.update_ai_log_gate(None, "ENTERED"))
            self.assertTrue(db_client.update_ai_log_gate(5, "ENTERED", trade_id=True, final_score=20))
            self.assertTrue(db_client.update_ai_log_gate(5, "ENTERED", trade_id=11))
        ups = fake.payloads("ai_logs", "update")
        self.assertEqual(ups[0], {"gate_result": "ENTERED", "final_score": 20})   # trade_id=True(id 미반환)는 생략
        self.assertEqual(ups[1]["trade_id"], 11)
        with mock.patch.object(db_client, "get_supabase", return_value=PGRST204Supabase({"gate_result"})):
            self.assertFalse(db_client.update_ai_log_gate(5, "ENTERED"))              # 예외를 밖으로 던지지 않음

    def test_real_ai_engine_logging(self):
        """실제 ai/ai_engine.py 를 google.genai 스텁과 함께 따로 로드해 decision·exit_profile 기록과 id 전달을 확인."""
        google = types.ModuleType("google")
        google.genai = types.ModuleType("google.genai")
        google.genai.Client = lambda *a, **k: None
        path = os.path.join(_bootstrap.ROOT, "ai", "ai_engine.py")
        spec = importlib.util.spec_from_file_location("ai_engine_real_for_test", path)
        mod = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"google": google, "google.genai": google.genai}):
            spec.loader.exec_module(mod)
        self.assertEqual([mod.decision_from_score(s) for s in (8, 7, 5, 4, 3)], ["BUY", "BUY", "HOLD", "HOLD", "SKIP"])
        with mock.patch.object(db_client, "insert_ai_log", return_value=77) as ins, \
             mock.patch.object(config, "EXIT_PROFILE", "d"):
            self.assertEqual(mod.log_ai_decision({"score": 12}, "SOL", "r", 8, 0.7, "CRYPTO"), 77)
        self.assertEqual(ins.call_args.kwargs["exit_profile"], "d")
        self.assertEqual(ins.call_args.kwargs["tech_score"], 12)
        self.assertEqual(ins.call_args[0][3], "BUY")
        self.assertEqual(mod.pop_last_log_id("SOL"), 77)
        self.assertIsNone(mod.pop_last_log_id("SOL"))


class TestPositionStats(unittest.TestCase):
    ROWS = [
        # 포지션 1: 분할 익절 +10% 30% → 잔량 본전 청산 → 포지션 수익 +3% (행 단위: 승 1 + 본전 1)
        {"position_id": "p1", "market": "KR", "ticker": "A", "buy_time": "t1", "buy_price": 100, "sell_price": 110,
         "quantity": 3, "initial_stop": 95},
        {"position_id": "p1", "market": "KR", "ticker": "A", "buy_time": "t1", "buy_price": 100, "sell_price": 100,
         "quantity": 7, "initial_stop": 95},
        # 포지션 2: v8 이전 행 (position_id 없음) → market|ticker|buy_time 으로 묶음, -5% 손절
        {"market": "US", "ticker": "B", "buy_time": "t2", "buy_price": 10, "sell_price": 9.5, "quantity": 10},
        # 포지션 3: 본전 밴드 안 (+0.2%)
        {"position_id": "p3", "market": "CRYPTO", "ticker": "C", "buy_time": "t3", "buy_price": 1000,
         "sell_price": 1002, "quantity": 1, "initial_stop": 950},
    ]

    def test_grouping_and_stats(self):
        s = weekly_briefing.compute_position_stats(self.ROWS, fx=1300)
        self.assertEqual((s["count"], s["wins"], s["losses"], s["breakeven"]), (3, 1, 1, 1))
        self.assertAlmostEqual(s["win_rate"], 0.5)
        self.assertAlmostEqual(s["breakeven_ratio"], 1 / 3)
        self.assertAlmostEqual(s["profit_factor"], (30 + 2) / (5 * 1300))
        self.assertEqual(s["r_count"], 2)                         # 포지션 2는 initial_stop 이 없어 R 제외
        self.assertAlmostEqual(s["expectancy_R"], (3 / 5 + 0.2 / 5) / 2)
        self.assertEqual(set(s["by_market"]), {"KR", "US", "CRYPTO"})

    def test_message_shows_position_and_row_level(self):
        from datetime import datetime, timezone
        rec = weekly_briefing.build_weekly_briefing(datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc),
                                                    self.ROWS, [], {}, 1300)
        msg = rec["message"]
        self.assertEqual(rec["stats"]["position_level"]["count"], 3)
        self.assertEqual(rec["stats"]["count"], 4)                 # 행 단위는 분할 행을 따로 센다
        self.assertIn("포지션 단위</b> 3건: 승 1 / 패 1 / 본전 1", msg)
        self.assertIn("행 단위(분할 익절 각 1건) 4건", msg)


if __name__ == "__main__":
    unittest.main()
