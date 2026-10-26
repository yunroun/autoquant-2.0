"""주식 가중 슬롯 및 시장 레짐 필터 단위 테스트 (DB/네트워크 없이 실행)."""
import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import pandas as pd
import config
from infra import db_client
from market import stock_market


def test_weighted_slots():
    trades = [
        {"market": "KR", "partial_sold": True, "stop_loss": 21780, "buy_price": 21300},    # risk-free
        {"market": "KR", "partial_sold": True, "stop_loss": 176900, "buy_price": 176900},  # risk-free (본전 락)
        {"market": "US", "partial_sold": False, "stop_loss": 106.37, "buy_price": 108.26}, # 일반
        {"market": "KR", "partial_sold": False, "stop_loss": 185732, "buy_price": 192100}, # 일반
        {"market": "CRYPTO", "partial_sold": False, "stop_loss": 1, "buy_price": 2},       # 주식 아님
        {"market": "US", "partial_sold": True, "stop_loss": 90, "buy_price": 100},         # 익절했지만 스탑이 본전 아래 → 일반
    ]
    raw, weighted = db_client.count_stock_slots(trades)
    assert raw == 5, raw
    assert weighted == 0.5 + 0.5 + 1 + 1 + 1, weighted
    assert db_client.count_stock_slots([]) == (0, 0.0)
    print("weighted slots OK:", raw, weighted)


def _fake_history(gap):
    """마지막 종가가 EMA20 대비 대략 gap 만큼 벗어나도록 만든 가짜 지수 시계열."""
    base = [100.0] * 120
    df = pd.DataFrame({"Close": base + [100.0 * (1 + gap)]})
    return df


class _FakeTicker:
    gaps = {}

    def __init__(self, sym):
        self.sym = sym

    def history(self, **kwargs):
        return _fake_history(_FakeTicker.gaps[self.sym])


def test_regime_thresholds():
    orig = stock_market.yf.Ticker
    stock_market.yf.Ticker = _FakeTicker
    try:
        # 두 지수 모두 상승 → 1.0
        _FakeTicker.gaps = {"^KS11": 0.05, "^KQ11": 0.03}
        assert stock_market.get_stock_regime_multiplier("KR") == 1.0
        # 약한 지수가 EMA20 아래 소폭(-1% 안팎) → 축소
        _FakeTicker.gaps = {"^KS11": 0.05, "^KQ11": -0.01}
        assert stock_market.get_stock_regime_multiplier("KR") == config.STOCK_REGIME_REDUCED_MULT
        # 약한 지수가 크게 하회(-10%) → 차단
        _FakeTicker.gaps = {"^GSPC": 0.0, "^IXIC": -0.10}
        assert stock_market.get_stock_regime_multiplier("US") == 0.0
    finally:
        stock_market.yf.Ticker = orig

    # 데이터 조회 실패 시 fail-open (1.0)
    class _Boom:
        def __init__(self, sym):
            raise RuntimeError("network down")
    stock_market.yf.Ticker = _Boom
    try:
        assert stock_market.get_stock_regime_multiplier("KR") == 1.0
    finally:
        stock_market.yf.Ticker = orig
    print("regime thresholds OK")


if __name__ == "__main__":
    test_weighted_slots()
    test_regime_thresholds()
    print("ALL PASSED")
