import requests
import pandas as pd
import time
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from market.technical_indicators import (
    calculate_ema,
    calculate_rsi,
    calculate_macd,
    calculate_atr,
    evaluate_score,
)


def get_top_volume_coins():
    market_url = f"{config.UPBIT_API_URL}/market/all"
    try:
        res = requests.get(market_url, timeout=10)
        if not res.ok:
            return []
        krw_markets = [m["market"] for m in res.json() if m["market"].startswith("KRW-")]

        t_url = f"{config.UPBIT_API_URL}/ticker?markets={','.join(krw_markets)}"
        t_res = requests.get(t_url, timeout=10)
        if not t_res.ok:
            return []
    except Exception as e:
        print(f"[Crypto API Error] get_top_volume_coins failed: {e}")
        return []

    tickers = t_res.json()
    tickers.sort(key=lambda x: x["acc_trade_price_24h"], reverse=True)
    return [t["market"] for t in tickers[: config.MAX_CRYPTO_CANDIDATES]]


def get_current_crypto_price(ticker):
    if not ticker.startswith("KRW-"):
        ticker = f"KRW-{ticker}"
    try:
        url = f"{config.UPBIT_API_URL}/ticker?markets={ticker}"
        res = requests.get(url, timeout=5)
        if res.ok and len(res.json()) > 0:
            return float(res.json()[0]["trade_price"])
    except Exception as e:
        print(f"[Crypto API Error] get_current_crypto_price failed for {ticker}: {e}")
    return 0.0


def get_current_crypto_prices(tickers):
    """여러 코인 현재가를 업비트 /ticker?markets=A,B,C 한 번의 호출로 조회. {입력 ticker: 가격} 반환."""
    result = {}
    if not tickers:
        return result
    mapping = {(t if t.startswith("KRW-") else f"KRW-{t}"): t for t in tickers}
    try:
        url = f"{config.UPBIT_API_URL}/ticker?markets={','.join(mapping.keys())}"
        res = requests.get(url, timeout=5)
        if res.ok:
            for item in res.json():
                orig = mapping.get(item.get("market"))
                if orig is not None:
                    result[orig] = float(item["trade_price"])
    except Exception as e:
        print(f"[Crypto API Error] get_current_crypto_prices failed: {e}")
    # 일괄 조회에서 누락된 종목(상장폐지 등 부분 실패)은 개별 조회로 보완
    for t in tickers:
        if t not in result:
            result[t] = get_current_crypto_price(t)
    return result

def get_btc_trend_multiplier():
    """비트코인의 현재 일봉(EMA20) 추세를 파악하여 코인 투자 배율을 반환 (상승장 1.0, 하락장 0.3)"""
    try:
        url = f"{config.UPBIT_API_URL}/candles/days?market=KRW-BTC&count=30"
        res = requests.get(url, timeout=5)
        if not res.ok:
            return 1.0
        
        data = res.json()
        df = pd.DataFrame(data)
        df = df.iloc[::-1].reset_index(drop=True)
        df['close'] = pd.to_numeric(df['trade_price'])
        
        # EMA 20 계산
        ema20 = df['close'].ewm(span=20, adjust=False).mean().iloc[-1]
        current_price = df['close'].iloc[-1]
        
        if current_price > ema20 * (1 + getattr(config, 'BTC_REGIME_BUFFER', 0.015)):
            return 1.0  # 상승장: EMA20 대비 +1.5% 이상 이탈 지지 확인 시에만 100% 투자
        else:
            return 0.0  # 하락장 또는 경계선 구간: 신규 매수 전면 차단
    except Exception as e:
        print(f"[Crypto BTC Trend Error] {e}")
        return 1.0

def get_crypto_candidates():
    markets = get_top_volume_coins()
    candidates = []

    for market in markets:
        time.sleep(0.1)  # Rate Limit 방지
        try:
            url = f"{config.UPBIT_API_URL}/candles/days?market={market}&count={config.CRYPTO_CANDLE_COUNT}"
            res = requests.get(url, timeout=10)
            if not res.ok:
                continue
            data = res.json()
        except Exception as e:
            print(f"[Crypto API Error] get_crypto_candidates failed for {market}: {e}")
            continue

        data.reverse()  # chronologically

        df = pd.DataFrame(data)
        if len(df) < 120:
            continue

        df["ema20"] = calculate_ema(df["trade_price"], 20)
        df["ema50"] = calculate_ema(df["trade_price"], 50)
        df["ema120"] = calculate_ema(df["trade_price"], 120)
        df["rsi"] = calculate_rsi(df["trade_price"], 14)

        macd, macd_signal, macd_hist = calculate_macd(df["trade_price"])
        df["macd_hist"] = macd_hist
        df["atr"] = calculate_atr(
            df["high_price"], df["low_price"], df["trade_price"], 14
        )

        last = df.iloc[-1]

        score, internal_reason, ratio, atr = evaluate_score(
            last["trade_price"],
            last["ema20"],
            last["ema50"],
            last["ema120"],
            last["rsi"],
            last["macd_hist"],
            last["atr"],
        )

        # 최근 7일 누적 상승률 계산 (FOMO 방지용)
        # df는 역순(오래된 순)이므로 -1이 최근, -8이 7일 전 종가
        try:
            price_7d_ago = df.iloc[-8]["trade_price"]
            gain_7d_pct = (last["trade_price"] - price_7d_ago) / price_7d_ago
        except:
            gain_7d_pct = 0.0

        candidates.append(
            {
                "market": market,
                "name": market.split("-")[1],
                "price": float(last["trade_price"]),
                "score": score,
                "internal_reason": internal_reason,
                "ratio": ratio,
                "atr": float(atr),
                "rsi": float(last["rsi"]),
                "macd_hist": float(last["macd_hist"]),
                "ema20": float(last["ema20"]),
                "gain_7d_pct": float(gain_7d_pct)
            }
        )

    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates
