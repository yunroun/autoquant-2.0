import pandas as pd


def calculate_ema(series, period):
    return series.ewm(span=period, adjust=False).mean()


def calculate_rsi(series, period=14):
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    rs = gain / loss
    rsi = 100 - (100 / (1 + rs))
    return rsi


def calculate_macd(series, fast=12, slow=26, signal=9):
    ema_fast = calculate_ema(series, fast)
    ema_slow = calculate_ema(series, slow)
    macd = ema_fast - ema_slow
    macd_signal = calculate_ema(macd, signal)
    macd_hist = macd - macd_signal
    return macd, macd_signal, macd_hist


def calculate_atr(high, low, close, period=14):
    """
    ATR(Average True Range) 변동성 지표 계산
    """
    prev_close = close.shift(1)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()

    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.rolling(window=period).mean()
    return atr


def evaluate_score(current_price, ema20, ema50, ema120, rsi, macd_hist, atr):
    """
    유연한 가중치(Scoring) 시스템.
    무조건 배제하는 것이 아니라, 상황에 맞게 점수를 매깁니다.
    반환값: (최종 점수, 설명, 투자 비중(0.1 ~ 1.0), ATR(변동성))
    """
    score = 0
    reasons = []

    # 1. 이동평균선 (추세)
    if current_price > ema20 > ema50 > ema120:
        score += 5
        reasons.append("강력한 상승 추세(정배열)")
        # 눌림목 보너스 / 과열 패널티
        distance_from_ema20 = (current_price - ema20) / ema20
        if distance_from_ema20 <= 0.03:
            score += 3
            reasons.append("★ 눌림목 진입 적기 (EMA20 근접)")
        elif distance_from_ema20 > 0.08:
            score -= 2
            reasons.append("⚠️ EMA20 대비 과열 (고점 추격 위험)")
    elif current_price > ema50:
        score += 2
        reasons.append("단기 반등 추세")
    elif current_price < ema120:
        score -= 2
        reasons.append("장기 하락 추세 (역배열)")

    # 2. RSI (과매수/과매도)
    if 40 <= rsi <= 65:
        score += 3
        reasons.append("상승 여력 충분")
    elif rsi < 35:
        score += 4
        reasons.append("과매도 구간(반등 확률 높음)")
    elif rsi > 70:
        score -= 3
        reasons.append("과매수 구간(조정 주의)")

    # 3. MACD (모멘텀)
    if macd_hist > 0:
        score += 3
        reasons.append("매수세(모멘텀) 강화 중")
    else:
        score -= 1
        reasons.append("매수세 둔화 중")

    # 4. 동적 비중 조절 (점수에 따라)
    # 점수 범위 대략 -6 ~ 15
    ratio = 0.0
    if score >= 8:
        ratio = 1.0  # 100% 비중
    elif score >= 5:
        ratio = 0.5  # 50% 비중
    elif score >= 2:
        ratio = 0.2  # 20% 비중 (정찰병)
    else:
        ratio = 0.0  # 매수 보류

    return score, ", ".join(reasons), ratio, atr
