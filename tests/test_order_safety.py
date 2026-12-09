"""P0 실거래 주문 안전장치 단위 테스트 (네트워크·DB·거래소 호출은 전부 mock)."""
import importlib
import os
import unittest
from unittest import mock

from tests import _bootstrap
from tests._bootstrap import FakeSupabase

import config
from infra import db_client, safety, telegram_ui
import market.upbit_api as upbit_api
from bots import bot_monitor, bot_crypto


def make_trade(**over):
    t = {
        "id": 1, "market": "CRYPTO", "ticker": "BTC", "name": "BTC",
        "buy_price": 100.0, "target_price": 150.0, "stop_loss": 90.0, "peak_price": 0,
        "quantity": 1.0, "investment_amount": 100.0, "partial_sold": False,
        "is_live": True, "status": "active", "buy_time": "2026-12-01T00:00:00+00:00",
    }
    t.update(over)
    return t


class MonitorTestBase(unittest.TestCase):
    def setUp(self):
        _bootstrap.reset_safety()
        bot_monitor._pending_next_try.clear()
        bot_monitor._last_alert_at.clear()
        self.sent = []
        patches = [
            mock.patch.object(config, "LIVE_CRYPTO", True),
            mock.patch.object(telegram_ui, "send_telegram_message",
                              side_effect=lambda msg, bot_type="stock": self.sent.append(msg)),
            mock.patch.object(telegram_ui, "get_exchange_rate", return_value=1300.0),
            mock.patch.object(db_client, "get_bot_settings", return_value={"global_pause": False, "paused_tickers": []}),
            mock.patch.object(db_client, "update_active_trade_current_price"),
            mock.patch.object(db_client, "update_trade_stop_loss", return_value=None),
            mock.patch.object(db_client, "update_peak_price", return_value=None),
            mock.patch.object(db_client, "set_global_pause", return_value=True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.sell = mock.patch.object(upbit_api, "sell_market_order", return_value=(True, 95.0, "매도 성공")).start()
        self.addCleanup(mock.patch.stopall)

    def run_active(self, trade, price, balance):
        with mock.patch.object(db_client, "get_active_trades", return_value=[trade]), \
             mock.patch.object(bot_monitor, "_prefetch_prices", return_value={trade["ticker"]: price}), \
             mock.patch.object(upbit_api, "get_coin_balance", return_value=balance):
            bot_monitor.check_active_trades()


class TestFinalSellQuantity(MonitorTestBase):
    """[결함 A] 분할 익절 후 최종 매도는 잔여 수량 100% (업비트 보유 수량으로 클램핑)."""

    def test_trailing_stop_after_partial_sells_full_remaining_qty(self):
        trade = make_trade(partial_sold=True, quantity=0.7, investment_amount=70.0, stop_loss=100.0, peak_price=140.0)
        with mock.patch.object(db_client, "update_trade_sold", return_value=True) as sold:
            self.run_active(trade, price=95.0, balance=0.7)
        self.sell.assert_called_once()
        self.assertAlmostEqual(self.sell.call_args[0][1], 0.7)   # 과거 버그: 0.35 (= 0.7 × 0.5)
        sold.assert_called_once()
        self.assertEqual(sold.call_args[0][1], 95.0)

    def test_final_profit_after_partial_sells_full_remaining_qty(self):
        trade = make_trade(partial_sold=True, quantity=0.75, target_price=150.0, stop_loss=100.0)
        with mock.patch.object(db_client, "update_trade_sold", return_value=True):
            self.run_active(trade, price=151.0, balance=10.0)   # 다른 보유분이 있어도 DB 수량만 매도
        self.assertAlmostEqual(self.sell.call_args[0][1], 0.75)

    def test_sell_qty_clamped_to_exchange_balance_with_warning(self):
        trade = make_trade(partial_sold=True, quantity=0.7, stop_loss=100.0)
        with mock.patch.object(db_client, "update_trade_sold", return_value=True):
            self.run_active(trade, price=95.0, balance=0.5)
        self.assertAlmostEqual(self.sell.call_args[0][1], 0.5)
        self.assertTrue(any("수량 불일치" in m for m in self.sent))

    def test_balance_lookup_failure_does_not_sell_or_mark_sold(self):
        trade = make_trade(stop_loss=100.0)
        with mock.patch.object(db_client, "update_trade_sold", return_value=True) as sold:
            self.run_active(trade, price=95.0, balance=None)
        self.sell.assert_not_called()
        sold.assert_not_called()
        self.assertTrue(any("실주문 매도 실패" in m for m in self.sent))

    def test_virtual_record_never_hits_exchange_even_in_live_mode(self):
        trade = make_trade(is_live=False, stop_loss=100.0)
        with mock.patch.object(db_client, "update_trade_sold", return_value=True) as sold:
            self.run_active(trade, price=95.0, balance=5.0)
        self.sell.assert_not_called()
        sold.assert_called_once()

    def test_live_record_while_live_disabled_is_not_marked_sold(self):
        trade = make_trade(is_live=True, stop_loss=100.0)
        with mock.patch.object(config, "LIVE_CRYPTO", False), \
             mock.patch.object(db_client, "update_trade_sold", return_value=True) as sold:
            self.run_active(trade, price=95.0, balance=1.0)
        self.sell.assert_not_called()
        sold.assert_not_called()
        self.assertTrue(any("실전 코인 매도 보류" in m for m in self.sent))


class TestPartialSell(MonitorTestBase):
    def test_first_take_profit_sells_30pct_and_keeps_70pct(self):
        trade = make_trade(quantity=1.0, investment_amount=100.0, target_price=110.0)
        with mock.patch.object(db_client, "update_trade_partial_sell", return_value=True) as partial, \
             mock.patch.object(db_client, "update_trade_add_position", return_value=True) as add_pos:
            self.run_active(trade, price=111.0, balance=1.0)
        self.assertAlmostEqual(self.sell.call_args[0][1], 0.3)
        self.assertAlmostEqual(partial.call_args.kwargs["sold_ratio"], 0.3)
        self.assertAlmostEqual(add_pos.call_args[0][1], 0.7)     # 잔여 수량
        self.assertAlmostEqual(add_pos.call_args[0][2], 70.0)    # 잔여 투자금

    def test_partial_sell_db_failure_triggers_emergency_halt_and_quarantine(self):
        trade = make_trade(quantity=1.0, target_price=110.0)
        with mock.patch.object(db_client, "update_trade_partial_sell", return_value=False):
            self.run_active(trade, price=111.0, balance=1.0)
            self.run_active(trade, price=111.0, balance=1.0)   # 다음 주기: 같은 건 재매도 금지
        self.assertEqual(self.sell.call_count, 1)
        db_client.set_global_pause.assert_called_once()
        self.assertTrue(db_client.set_global_pause.call_args[0][0])
        self.assertTrue(safety.is_halted())
        self.assertTrue(safety.is_quarantined(1))
        self.assertTrue(any("긴급 매매 정지" in m for m in self.sent))


class TestDbFailureAfterOrder(MonitorTestBase):
    """[결함 B] 실주문 체결 후 DB 갱신 실패 → 텔레그램 경보 + global_pause + 격리."""

    def test_final_sell_db_failure_halts(self):
        trade = make_trade(stop_loss=100.0)
        with mock.patch.object(db_client, "update_trade_sold", return_value=False):
            self.run_active(trade, price=95.0, balance=1.0)
            self.run_active(trade, price=95.0, balance=1.0)
        self.assertEqual(self.sell.call_count, 1)
        db_client.set_global_pause.assert_called_once_with(True, reason=mock.ANY)
        self.assertTrue(safety.is_halted())

    def test_halt_file_written_even_if_db_pause_fails(self):
        with mock.patch.object(db_client, "set_global_pause", return_value=False):
            safety.emergency_halt("테스트", trade_id=7)
        self.assertTrue(safety.is_halted())
        self.assertTrue(any("로컬 정지 파일" in m for m in self.sent))


class TestPendingSell(MonitorTestBase):
    """대시보드 긴급 매도(pending_sell) → 실제 업비트 시장가 매도."""

    def run_pending(self, trade, balance, sold_ok=True, now=1000.0):
        with mock.patch.object(db_client, "get_pending_sells", return_value=[trade]), \
             mock.patch.object(upbit_api, "get_coin_balance", return_value=balance), \
             mock.patch.object(bot_monitor.crypto_market, "get_current_crypto_price", return_value=97.0), \
             mock.patch.object(db_client, "update_trade_sold", return_value=sold_ok) as sold:
            bot_monitor.check_pending_sells(now=now)
        return sold

    def test_live_pending_sell_places_market_order_then_marks_sold(self):
        trade = make_trade(status="pending_sell", quantity=0.42)
        sold = self.run_pending(trade, balance=0.42)
        self.sell.assert_called_once()
        self.assertAlmostEqual(self.sell.call_args[0][1], 0.42)
        sold.assert_called_once_with(1, 95.0, bot_monitor.PANIC_SELL_REASON)

    def test_live_pending_sell_clamps_to_balance(self):
        trade = make_trade(status="pending_sell", quantity=1.0)
        self.run_pending(trade, balance=0.6)
        self.assertAlmostEqual(self.sell.call_args[0][1], 0.6)

    def test_order_failure_keeps_pending_alerts_and_backs_off(self):
        self.sell.return_value = (False, 0.0, "insufficient_funds_ask")
        trade = make_trade(status="pending_sell")
        sold = self.run_pending(trade, balance=1.0, now=1000.0)
        sold.assert_not_called()
        self.assertEqual(sum("긴급 매도 실패" in m for m in self.sent), 1)

        self.run_pending(trade, balance=1.0, now=1010.0)       # 재시도 간격(60초) 이내 → 주문 시도 안 함
        self.assertEqual(self.sell.call_count, 1)

        self.run_pending(trade, balance=1.0, now=1061.0)       # 재시도
        self.assertEqual(self.sell.call_count, 2)
        self.assertEqual(sum("긴급 매도 실패" in m for m in self.sent), 1)   # 경고는 10분에 1회

    def test_zero_balance_keeps_pending(self):
        trade = make_trade(status="pending_sell")
        sold = self.run_pending(trade, balance=0.0)
        self.sell.assert_not_called()
        sold.assert_not_called()

    def test_db_failure_after_panic_sell_halts(self):
        trade = make_trade(status="pending_sell")
        self.run_pending(trade, balance=1.0, sold_ok=False)
        self.assertTrue(safety.is_halted())
        db_client.set_global_pause.assert_called_once()
        self.run_pending(trade, balance=1.0, sold_ok=False, now=5000.0)
        self.assertEqual(self.sell.call_count, 1)

    def test_virtual_pending_sell_db_only(self):
        trade = make_trade(status="pending_sell", is_live=False)
        sold = self.run_pending(trade, balance=1.0)
        self.sell.assert_not_called()
        sold.assert_called_once_with(1, 97.0, bot_monitor.PANIC_SELL_REASON)

    def test_stock_pending_sell_db_only(self):
        trade = make_trade(status="pending_sell", market="KR", ticker="005930", is_live=False)
        with mock.patch.object(bot_monitor.stock_market, "get_current_stock_price", return_value=70000.0):
            sold = self.run_pending(trade, balance=None)
        self.sell.assert_not_called()
        self.assertEqual(sold.call_args[0][1], 70000.0)


class TestCryptoBuyGuards(unittest.TestCase):
    """[결함 C] 자산 조회 실패 시 매수 차단, 일일 손실 킬스위치, 매수 후 DB 실패 정지."""

    def setUp(self):
        _bootstrap.reset_safety()
        bot_crypto._alerted_today.clear()
        self.sent = []
        mock.patch.object(bot_crypto, "send_telegram_message",
                          side_effect=lambda msg, bot_type="stock": self.sent.append(msg)).start()
        mock.patch.object(telegram_ui, "send_telegram_message",
                          side_effect=lambda msg, bot_type="stock": self.sent.append(msg)).start()
        mock.patch("market.crypto_market.get_btc_trend_multiplier", return_value=1.0).start()
        self.candidates = mock.patch.object(bot_crypto, "get_crypto_candidates", return_value=[]).start()
        self.buy = mock.patch.object(upbit_api, "buy_market_order", return_value=(True, 100.0, 1.0, "매수 성공")).start()
        mock.patch.object(db_client, "set_global_pause", return_value=True).start()
        # v8: run_crypto_bot 이 bot_settings(시장·모드 ON/OFF)를 직접 읽는다. 컬럼 없는 설정 = 기존 동작(모두 ON)
        self.settings = mock.patch.object(db_client, "get_bot_settings",
                                          return_value={"global_pause": False, "paused_tickers": []}).start()
        self.addCleanup(mock.patch.stopall)

    def test_settings_fetch_failure_blocks_new_entries(self):
        self.settings.return_value = {"global_pause": True, "paused_tickers": [], "_fetch_failed": True}
        with mock.patch.object(config, "LIVE_CRYPTO", True), \
             mock.patch.object(upbit_api, "get_total_krw_value", return_value=10_000_000) as cap:
            bot_crypto.run_crypto_bot()
        cap.assert_not_called()
        self.candidates.assert_not_called()

    def test_live_mode_upbit_capital_failure_blocks_buy(self):
        with mock.patch.object(config, "LIVE_CRYPTO", True), \
             mock.patch.object(upbit_api, "get_total_krw_value", return_value=0.0), \
             mock.patch.object(db_client, "get_portfolio_value", return_value=10_000_000) as virtual:
            self.assertIsNone(bot_crypto.resolve_portfolio_value())
            bot_crypto.run_crypto_bot()
        virtual.assert_not_called()           # 가상 자산 1,000만 원 폴백 금지
        self.candidates.assert_not_called()
        self.buy.assert_not_called()
        self.assertTrue(any("실전 매수 차단" in m for m in self.sent))

    def test_virtual_mode_uses_db_portfolio(self):
        with mock.patch.object(config, "LIVE_CRYPTO", False), \
             mock.patch.object(db_client, "get_portfolio_value", return_value=9_000_000):
            self.assertEqual(bot_crypto.resolve_portfolio_value(), 9_000_000)

    def test_daily_loss_kill_switch_blocks_buy(self):
        with mock.patch.object(config, "LIVE_CRYPTO", True), \
             mock.patch.object(upbit_api, "get_total_krw_value", return_value=10_000_000), \
             mock.patch.object(db_client, "get_realized_pnl_since", return_value=-600_000):
            bot_crypto.run_crypto_bot()
        self.candidates.assert_not_called()
        self.assertTrue(any("일일 손실 킬스위치" in m for m in self.sent))

    def test_halt_file_blocks_buy(self):
        with open(safety.HALT_FILE, "w") as f:
            f.write("x")
        with mock.patch.object(config, "LIVE_CRYPTO", True), \
             mock.patch.object(upbit_api, "get_total_krw_value", return_value=10_000_000) as cap:
            bot_crypto.run_crypto_bot()
        cap.assert_not_called()
        self.candidates.assert_not_called()

    def test_db_failure_after_live_buy_triggers_halt(self):
        cand = {"market": "KRW-SOL", "name": "SOL", "price": 100.0, "score": 20, "internal_reason": "t",
                "ratio": 1.0, "atr": 5.0, "rsi": 55.0, "macd_hist": 1.0, "ema20": 95.0, "gain_7d_pct": 0.01}
        self.candidates.return_value = [cand]
        with mock.patch.object(config, "LIVE_CRYPTO", True), \
             mock.patch.object(upbit_api, "get_total_krw_value", return_value=10_000_000), \
             mock.patch.object(db_client, "get_realized_pnl_since", return_value=0.0), \
             mock.patch.object(db_client, "get_cooldown_tickers", return_value=set()), \
             mock.patch.object(db_client, "get_recent_sold_tickers", return_value={}), \
             mock.patch.object(db_client, "count_new_crypto_entries_today", return_value=0), \
             mock.patch.object(db_client, "get_active_trades", return_value=[]), \
             mock.patch("ai.ai_engine.get_ai_score", return_value=(8, "good", 1.0)), \
             mock.patch("market.crypto_market.get_current_crypto_price", return_value=100.0), \
             mock.patch.object(db_client, "insert_trade", return_value=False):
            bot_crypto.run_crypto_bot()
        self.buy.assert_called_once()
        db_client.set_global_pause.assert_called_once()
        self.assertTrue(safety.is_halted())


class TestDailyLossLimit(unittest.TestCase):
    def test_thresholds_and_fail_closed(self):
        with mock.patch.object(db_client, "get_realized_pnl_since", return_value=-500_001):
            self.assertTrue(db_client.check_daily_loss_limit(10_000_000, ("CRYPTO",), limit_pct=0.05)[0])
        with mock.patch.object(db_client, "get_realized_pnl_since", return_value=-400_000):
            self.assertFalse(db_client.check_daily_loss_limit(10_000_000, ("CRYPTO",), limit_pct=0.05)[0])
        with mock.patch.object(db_client, "get_realized_pnl_since", return_value=None):
            self.assertTrue(db_client.check_daily_loss_limit(10_000_000, ("CRYPTO",))[0])
        self.assertTrue(db_client.check_daily_loss_limit(0, ("CRYPTO",))[0])

    def test_realized_pnl_converts_usd(self):
        fake = FakeSupabase({"trades": [
            {"market": "US", "buy_price": 10, "sell_price": 9, "quantity": 10},        # -10$ → -13,500원
            {"market": "KR", "buy_price": 1000, "sell_price": 1100, "quantity": 5},   # +500원
        ]})
        from datetime import datetime, timezone
        with mock.patch.object(db_client, "get_supabase", return_value=fake), \
             mock.patch.object(config, "USD_KRW_FALLBACK", 1350):
            pnl = db_client.get_realized_pnl_since(datetime(2026, 12, 9, tzinfo=timezone.utc), ("KR", "US"))
        self.assertAlmostEqual(pnl, -13_000.0)

    def test_kst_day_start(self):
        from datetime import datetime, timezone
        start = db_client.kst_day_start_utc(datetime(2026, 12, 9, 16, 30, tzinfo=timezone.utc))  # KST 12/10 01:30
        self.assertEqual(start, datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc))


class TestDbClientSafety(unittest.TestCase):
    def test_capital_breakdown_updates_heartbeat(self):
        fake = FakeSupabase()
        with mock.patch.object(db_client, "get_supabase", return_value=fake):
            self.assertTrue(db_client.update_live_capital_breakdown(1.0, 1.0, 0.0))
        payload = fake.payloads("bot_settings", "update")[0]
        self.assertIn("updated_at", payload)
        self.assertEqual(payload["live_capital"], 1.0)

    def test_bot_settings_fail_closed(self):
        with mock.patch.object(db_client, "get_supabase", return_value=FakeSupabase(fail_tables={"bot_settings"})):
            s = db_client.get_bot_settings()
        self.assertTrue(s["global_pause"])
        self.assertTrue(s["_fetch_failed"])

    def test_write_functions_report_failure(self):
        bad = FakeSupabase(fail_tables={"trades"})
        with mock.patch.object(db_client, "get_supabase", return_value=bad):
            self.assertFalse(db_client.update_trade_sold(1, 1.0, "r"))
            self.assertFalse(db_client.insert_trade("CRYPTO", "BTC", "BTC", 1, 2, 0.5, 1, 1))
            self.assertFalse(db_client.update_trade_partial_sell(make_trade(), 1.0, "r", 0.3))
            self.assertFalse(db_client.update_trade_add_position(1, 1, 1, 1, 1, 1))
        with mock.patch.object(db_client, "get_supabase", return_value=FakeSupabase()):
            self.assertTrue(db_client.update_trade_sold(1, 1.0, "r"))

    def test_set_global_pause(self):
        fake = FakeSupabase()
        with mock.patch.object(db_client, "get_supabase", return_value=fake):
            self.assertTrue(db_client.set_global_pause(True, reason="x"))
        self.assertTrue(fake.payloads("bot_settings", "update")[0]["global_pause"])


class TestUpbitHelpers(unittest.TestCase):
    def test_format_volume_no_exponent_and_rounds_down(self):
        self.assertEqual(upbit_api.format_volume(1e-05), "0.00001000")
        self.assertEqual(upbit_api.format_volume(0.123456789), "0.12345678")
        self.assertEqual(upbit_api.format_volume(0.7), "0.70000000")

    def test_zero_volume_rejected_before_request(self):
        with mock.patch.object(config, "LIVE_CRYPTO", True), \
             mock.patch.object(upbit_api.requests, "post") as post:
            ok, _price, _msg = upbit_api.sell_market_order("BTC", 1e-10)
        self.assertFalse(ok)
        post.assert_not_called()

    def test_balance_none_without_keys(self):
        with mock.patch.object(config, "UPBIT_ACCESS_KEY", ""), mock.patch.object(config, "UPBIT_SECRET_KEY", ""):
            self.assertIsNone(upbit_api.get_coin_balance("BTC"))


class TestLiveStockGuard(unittest.TestCase):
    def test_live_stock_forced_off_until_kis_orders_exist(self):
        os.environ["LIVE_STOCK"] = "True"
        try:
            reloaded = importlib.reload(config)
            self.assertTrue(reloaded.LIVE_STOCK_REQUESTED)
            self.assertFalse(reloaded.KIS_ORDER_IMPLEMENTED)
            self.assertFalse(reloaded.LIVE_STOCK)
        finally:
            os.environ.pop("LIVE_STOCK", None)
            importlib.reload(config)

    def test_stock_trade_recorded_as_virtual(self):
        fake = FakeSupabase()
        with mock.patch.object(config, "LIVE_STOCK", False), \
             mock.patch.object(db_client, "get_supabase", return_value=fake):
            db_client.insert_trade("KR", "005930", "삼성전자", 1, 2, 0.5, 1, 1)
        self.assertFalse(fake.payloads("trades", "insert")[0]["is_live"])


if __name__ == "__main__":
    unittest.main()
