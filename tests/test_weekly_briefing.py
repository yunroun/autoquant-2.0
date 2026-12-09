"""주간 브리핑 집계·저장·스케줄 단위 테스트 (DB·텔레그램·시세는 mock)."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests import _bootstrap  # noqa: F401  (.env/DB 차단 스텁)

from infra import db_client, telegram_ui
from bots import weekly_briefing as wb

KST = timezone(timedelta(hours=9))
FX = 1300.0

SOLD = [
    # 국내 익절: (110-100)×100 = +1,000원
    {"market": "KR", "ticker": "033780", "name": "KT&G", "buy_price": 100, "sell_price": 110, "quantity": 100,
     "sell_time": "2026-12-08T01:00:00+00:00", "sell_reason": "1차 목표가", "is_live": False},
    # 미국 손절: (9-10)×10 = -10$ → -13,000원
    {"market": "US", "ticker": "PG", "name": "P&G", "buy_price": 10, "sell_price": 9, "quantity": 10,
     "sell_time": "2026-12-09T15:00:00+00:00", "sell_reason": "안전 손절", "is_live": False},
    # 코인 본전 (손익 0)
    {"market": "CRYPTO", "ticker": "ETH", "name": "ETH", "buy_price": 5000, "sell_price": 5000, "quantity": 1,
     "sell_time": "2026-12-10T00:00:00+00:00", "sell_reason": "본전 스탑", "is_live": True},
    # 코인 익절: (3000-1000)×1 = +2,000원
    {"market": "CRYPTO", "ticker": "SOL", "name": "SOL", "buy_price": 1000, "sell_price": 3000, "quantity": 1,
     "sell_time": "2026-12-11T00:00:00+00:00", "sell_reason": "트레일링", "is_live": True},
]

ACTIVE = [
    {"market": "US", "ticker": "DIS", "name": "디즈니", "buy_price": 100, "current_price": 110, "quantity": 2,
     "stop_loss": 95, "target_price": 120, "partial_sold": True, "is_live": False},      # +20$ → +26,000원
    {"market": "KR", "ticker": "068270", "name": "셀트리온", "buy_price": 200000, "current_price": 190000,
     "quantity": 3, "stop_loss": 185000, "target_price": 210000, "is_live": False},     # -30,000원
    {"market": "KR", "ticker": "011200", "name": "HMM", "buy_price": 21000, "current_price": 0, "quantity": 10},  # 시세 없음
]

REGIME = {"CRYPTO": {"multiplier": 0.0, "label": "신규 매수 차단"},
          "KR": {"multiplier": 0.5, "label": "매수금 50% 축소"},
          "US": {"multiplier": 1.0, "label": "정상 매수"}}


class TestClosedStats(unittest.TestCase):
    def test_counts_winrate_pf(self):
        s = wb.compute_closed_stats(SOLD, FX)
        self.assertEqual((s["count"], s["wins"], s["losses"], s["breakeven"]), (4, 2, 1, 1))
        self.assertAlmostEqual(s["win_rate"], 2 / 3)                 # 본전 제외
        self.assertAlmostEqual(s["gross_profit"], 3000.0)
        self.assertAlmostEqual(s["gross_loss"], -13000.0)
        self.assertAlmostEqual(s["net_pnl"], -10000.0)
        self.assertAlmostEqual(s["profit_factor"], 3000 / 13000)
        self.assertAlmostEqual(s["avg_win"], 1500.0)
        self.assertAlmostEqual(s["avg_loss"], -13000.0)
        self.assertEqual(s["live_count"], 2)
        self.assertEqual(s["by_market"]["CRYPTO"]["count"], 2)
        self.assertAlmostEqual(s["by_market"]["US"]["net_pnl"], -13000.0)
        self.assertEqual(s["by_market"]["US"]["win_rate"], 0.0)

    def test_no_loss_pf_none_and_empty(self):
        s = wb.compute_closed_stats(SOLD[:1], FX)
        self.assertIsNone(s["profit_factor"])
        empty = wb.compute_closed_stats([], FX)
        self.assertEqual(empty["count"], 0)
        self.assertIsNone(empty["win_rate"])
        self.assertEqual(wb._pf(empty), "-")
        self.assertEqual(wb._pf(s), "∞ (손실 없음)")


class TestOpenPositions(unittest.TestCase):
    def test_unrealized_with_fx_and_unpriced(self):
        p = wb.compute_open_positions(ACTIVE, FX)
        self.assertEqual(p["count"], 3)
        self.assertEqual(p["priced_count"], 2)
        self.assertEqual(p["unpriced_tickers"], ["011200"])
        self.assertAlmostEqual(p["total_unrealized_krw"], 26000 - 30000)
        self.assertEqual(p["positions"][0]["ticker"], "DIS")           # 미실현 큰 순
        self.assertAlmostEqual(p["positions"][0]["pnl_pct"], 10.0)


class TestBuildAndMessage(unittest.TestCase):
    NOW = datetime(2026, 12, 13, 21, 0, tzinfo=KST)

    def test_record_period_and_week_key(self):
        r = wb.build_weekly_briefing(self.NOW, SOLD, ACTIVE, REGIME, FX)
        self.assertEqual(r["week_key"], wb.iso_week_key(self.NOW))
        end = datetime.fromisoformat(r["period_end"])
        start = datetime.fromisoformat(r["period_start"])
        self.assertEqual(end - start, timedelta(days=7))
        self.assertEqual(end, self.NOW.astimezone(timezone.utc))

    def test_message_contents_and_escaping(self):
        r = wb.build_weekly_briefing(self.NOW, SOLD, ACTIVE, REGIME, FX)
        msg = r["message"]
        # v8: 포지션 단위(분할 행 묶음) + 행 단위를 함께 표시. 이 픽스처는 분할 행이 없어 두 값이 같다
        self.assertIn("포지션 단위</b> 4건: 승 2 / 패 1 / 본전 1", msg)
        self.assertIn("행 단위(분할 익절 각 1건) 4건: 승 2 / 패 1 / 본전 1", msg)
        self.assertIn("66.7%", msg)
        self.assertIn("-10,000원", msg)
        self.assertIn("미실현 손익 합계: -4,000원", msg)
        self.assertIn("신규 매수 차단", msg)
        self.assertIn("현재가 없음: 011200", msg)
        self.assertIn("<b>[가상 투자]</b>", msg)          # telegram_ui 가 헤더를 중복으로 붙이지 않도록

    def test_html_escaping_of_names(self):
        active = ACTIVE + [{"market": "US", "ticker": "T", "name": "AT&T <x>", "buy_price": 10, "current_price": 11, "quantity": 1}]
        msg = wb.build_weekly_briefing(self.NOW, SOLD, active, REGIME, FX)["message"]
        self.assertIn("AT&amp;T &lt;x&gt;", msg)
        self.assertNotIn("<x>", msg)

    def test_week_key_monday_to_sunday(self):
        mon = datetime(2026, 12, 7, 0, 30, tzinfo=KST)
        sun = datetime(2026, 12, 13, 23, 59, tzinfo=KST)
        next_mon = datetime(2026, 12, 14, 0, 0, tzinfo=KST)
        self.assertEqual(wb.iso_week_key(mon), wb.iso_week_key(sun))
        self.assertNotEqual(wb.iso_week_key(sun), wb.iso_week_key(next_mon))
        # UTC 로 넘겨도 KST 기준 (UTC 일요일 15:30 = KST 월요일 00:30)
        self.assertEqual(wb.iso_week_key(datetime(2026, 12, 13, 15, 30, tzinfo=timezone.utc)), wb.iso_week_key(next_mon))


class TestRunWeeklyBriefing(unittest.TestCase):
    NOW = datetime(2026, 12, 13, 21, 0, tzinfo=KST)

    def setUp(self):
        self.sent = []
        mock.patch.object(telegram_ui, "send_telegram_message",
                          side_effect=lambda msg, bot_type="stock": self.sent.append(msg)).start()
        mock.patch.object(telegram_ui, "get_exchange_rate", return_value=FX).start()
        mock.patch.object(wb, "collect_regime", return_value=REGIME).start()
        mock.patch.object(db_client, "get_active_trades", return_value=ACTIVE).start()
        self.addCleanup(mock.patch.stopall)

    def test_stores_and_sends(self):
        with mock.patch.object(db_client, "weekly_briefing_exists", return_value=False), \
             mock.patch.object(db_client, "get_trades_sold_between", return_value=SOLD) as q, \
             mock.patch.object(db_client, "insert_weekly_briefing", return_value=True) as ins:
            rec = wb.run_weekly_briefing(now=self.NOW)
        start, end = q.call_args[0]
        self.assertEqual(end - start, timedelta(days=7))
        stored = ins.call_args[0][0]
        self.assertEqual(stored["week_key"], rec["week_key"])
        self.assertNotIn("_stored", stored)
        self.assertEqual(stored["stats"]["count"], 4)
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("저장 실패", self.sent[0])

    def test_skip_when_already_stored(self):
        with mock.patch.object(db_client, "weekly_briefing_exists", return_value=True), \
             mock.patch.object(db_client, "get_trades_sold_between") as q:
            self.assertIsNone(wb.run_weekly_briefing(now=self.NOW))
        q.assert_not_called()
        self.assertEqual(self.sent, [])

    def test_store_failure_still_sends_with_warning(self):
        with mock.patch.object(db_client, "weekly_briefing_exists", return_value=None), \
             mock.patch.object(db_client, "get_trades_sold_between", return_value=SOLD), \
             mock.patch.object(db_client, "insert_weekly_briefing", return_value=False):
            wb.run_weekly_briefing(now=self.NOW)
        self.assertIn("저장 실패", self.sent[0])

    def test_query_failure_alerts_without_insert(self):
        with mock.patch.object(db_client, "weekly_briefing_exists", return_value=False), \
             mock.patch.object(db_client, "get_trades_sold_between", return_value=None), \
             mock.patch.object(db_client, "insert_weekly_briefing") as ins:
            self.assertIsNone(wb.run_weekly_briefing(now=self.NOW))
        ins.assert_not_called()
        self.assertIn("주간 브리핑 실패", self.sent[0])


class TestSchedulerTick(unittest.TestCase):
    def setUp(self):
        from bots import run_scheduler
        self.sched = run_scheduler
        self.sched._last_weekly_key = None
        self.run = mock.patch.object(wb, "run_weekly_briefing", return_value={}).start()
        self.addCleanup(mock.patch.stopall)

    def test_fires_once_on_sunday_21_kst(self):
        sun_2105_utc = datetime(2026, 12, 13, 12, 5, tzinfo=timezone.utc)    # = KST 일 21:05
        self.assertTrue(self.sched.job_weekly_briefing_tick(sun_2105_utc))
        self.assertFalse(self.sched.job_weekly_briefing_tick(sun_2105_utc + timedelta(minutes=10)))
        self.assertEqual(self.run.call_count, 1)

    def test_does_not_fire_other_times(self):
        self.assertFalse(self.sched.job_weekly_briefing_tick(datetime(2026, 12, 13, 20, 55, tzinfo=KST)))
        self.assertFalse(self.sched.job_weekly_briefing_tick(datetime(2026, 12, 12, 21, 5, tzinfo=KST)))  # 토요일
        self.assertFalse(self.sched.job_weekly_briefing_tick(datetime(2026, 12, 13, 21, 5, tzinfo=timezone.utc)))  # KST 월 06:05
        self.run.assert_not_called()

    def test_next_week_fires_again(self):
        self.sched.job_weekly_briefing_tick(datetime(2026, 12, 13, 21, 1, tzinfo=KST))
        self.sched.job_weekly_briefing_tick(datetime(2026, 12, 20, 21, 1, tzinfo=KST))
        self.assertEqual(self.run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
