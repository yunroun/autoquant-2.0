import yfinance as yf
import pandas as pd
import time
import sys
import os
from datetime import datetime
import pytz
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from market.technical_indicators import (
    calculate_ema,
    calculate_rsi,
    calculate_macd,
    calculate_atr,
    evaluate_score,
)

def is_kr_market_open():
    """한국 주식 시장(KOSPI/KOSDAQ) 개장 시간 확인 (평일 09:00 ~ 15:30 KST)"""
    tz = pytz.timezone('Asia/Seoul')
    now = datetime.now(tz)
    if now.weekday() >= 5: # 5: 토요일, 6: 일요일
        return False
    # 09:00 ~ 15:30
    if (9 <= now.hour < 15) or (now.hour == 15 and now.minute <= 30):
        return True
    return False

def is_us_market_open():
    """미국 주식 시장 개장 시간 확인 (평일 09:30 ~ 16:00 EST/EDT)"""
    tz = pytz.timezone('America/New_York')
    now = datetime.now(tz)
    if now.weekday() >= 5:
        return False
    # 09:30 ~ 16:00
    if (now.hour == 9 and now.minute >= 30) or (10 <= now.hour < 16):
        return True
    return False


def fetch_stock_data(ticker):
    try:
        if ticker.isdigit():
            # 먼저 코스피(.KS)로 시도
            yf_ticker = f"{ticker}.KS"
            df = yf.download(yf_ticker, period="1y", interval="1d", progress=False)
            
            # 코스피 결과가 없거나 부족하면 코스닥(.KQ)으로 재시도
            if df.empty or len(df) < 120:
                yf_ticker = f"{ticker}.KQ"
                df = yf.download(yf_ticker, period="1y", interval="1d", progress=False)
        else:
            yf_ticker = ticker
            df = yf.download(yf_ticker, period="1y", interval="1d", progress=False)

        if df.empty or len(df) < 120:
            return None

        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        return df
    except Exception as e:
        print(f"Error fetching {ticker}: {e}")
        return None


_KR_SUFFIX_CACHE = {}  # {종목코드: ".KS" | ".KQ"} - 불필요한 2차 호출 방지
PRICE_HTTP_TIMEOUT = 5   # 현재가 조회 yfinance 타임아웃(초)


def get_current_stock_price(ticker):
    try:
        if ticker.isdigit():
            suffixes = [_KR_SUFFIX_CACHE[ticker]] if ticker in _KR_SUFFIX_CACHE else [".KS", ".KQ"]
            for suffix in suffixes:
                df = yf.Ticker(f"{ticker}{suffix}").history(period="1d", timeout=PRICE_HTTP_TIMEOUT)
                if not df.empty:
                    _KR_SUFFIX_CACHE[ticker] = suffix
                    return float(df["Close"].iloc[-1])
            return 0.0
        df = yf.Ticker(ticker).history(period="1d", timeout=PRICE_HTTP_TIMEOUT)

        if not df.empty:
            return float(df["Close"].iloc[-1])
        return 0.0
    except Exception:
        return 0.0


def get_stock_candidates(market="US"):
    ticker_dict = config.US_TICKERS if market == "US" else config.KR_TICKERS
    candidates = []

    for ticker, company_name in ticker_dict.items():
        time.sleep(1)
        df = fetch_stock_data(ticker)
        if df is None:
            continue

        df["ema20"] = calculate_ema(df["Close"], 20)
        df["ema50"] = calculate_ema(df["Close"], 50)
        df["ema120"] = calculate_ema(df["Close"], 120)
        df["rsi"] = calculate_rsi(df["Close"], 14)

        macd, macd_signal, macd_hist = calculate_macd(df["Close"])
        df["macd_hist"] = macd_hist

        # Handle cases where High/Low might be missing for some reason
        high = df["High"] if "High" in df.columns else df["Close"]
        low = df["Low"] if "Low" in df.columns else df["Close"]
        df["atr"] = calculate_atr(high, low, df["Close"], 14)

        last = df.iloc[-1]

        score, internal_reason, ratio, atr = evaluate_score(
            last["Close"],
            last["ema20"],
            last["ema50"],
            last["ema120"],
            last["rsi"],
            last["macd_hist"],
            last["atr"],
        )

        candidates.append(
            {
                "market": market,
                "name": f"{company_name} ({ticker})",
                "price": float(last["Close"]),
                "score": score,
                "internal_reason": internal_reason,
                "ratio": ratio,
                "atr": float(atr),
                "rsi": float(last["rsi"]),
                "macd_hist": float(last["macd_hist"]),
                "ema20": float(last["ema20"])
            }
        )

    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates
