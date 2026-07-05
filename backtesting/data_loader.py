import requests
import pandas as pd
import yfinance as yf
import time

def fetch_crypto_history(ticker, count=200, end_date=None):
    """업비트 과거 일봉 데이터 수집"""
    if not ticker.startswith("KRW-"):
        ticker = f"KRW-{ticker}"
        
    url = f"https://api.upbit.com/v1/candles/days?market={ticker}&count={count}"
    if end_date:
        url += f"&to={end_date}"
        
    try:
        res = requests.get(url, timeout=10)
        if not res.ok:
            return None
        data = res.json()
        data.reverse() # 오래된 순부터
        
        df = pd.DataFrame(data)
        # 필요한 컬럼만 추출 후 yfinance 형태(Close, High, Low, Open, Volume)로 통일
        df.rename(columns={
            'trade_price': 'Close',
            'opening_price': 'Open',
            'high_price': 'High',
            'low_price': 'Low',
            'candle_acc_trade_volume': 'Volume',
            'candle_date_time_kst': 'Date'
        }, inplace=True)
        return df[['Date', 'Open', 'High', 'Low', 'Close', 'Volume']]
    except Exception as e:
        print(f"[DataLoader] Failed to fetch crypto {ticker}: {e}")
        return None

def fetch_stock_history(ticker, is_korea=False, period="1y", end_date=None):
    """yfinance 과거 일봉 데이터 수집"""
    try:
        if is_korea and ticker.isdigit():
            yf_ticker = f"{ticker}.KS"
        else:
            yf_ticker = ticker
            
        kwargs = {"period": period, "interval": "1d", "progress": False}
        if end_date:
            # end_date가 지정되면 yf는 period 대신 start, end 사용 권장하지만, period를 지원하기도 함.
            # 하지만 더 명확하게 하기 위해 yfinance 파라미터 전달
            kwargs["end"] = end_date
            
        df = yf.download(yf_ticker, **kwargs)
        if df.empty:
            return None
            
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
            
        df.reset_index(inplace=True)
        return df[['Date', 'Open', 'High', 'Low', 'Close', 'Volume']]
    except Exception as e:
        print(f"[DataLoader] Failed to fetch stock {ticker}: {e}")
        return None
