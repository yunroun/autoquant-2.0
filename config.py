# AutoQuant 2.0 (From Scratch) Configuration

import os

# ==========================================
# 0. 핵심 API 설정 (중요)
# ==========================================
# 구글 Gemini AI API 키
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "AQ.Ab8RN6IommgMzfQDkfxE_j1zTldlaOsCu20IrqaEy0fOGwolTA")

# Supabase 데이터베이스 설정
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://pvoloirmemhmngzavvwf.supabase.co")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InB2b2xvaXJtZW1obW5nemF2dndmIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODMwMDY0OTgsImV4cCI6MjA5ODU4MjQ5OH0.Vl2yPd4LYu9874sA_76dzwNAR0n7lkH-ihQDL5GTfVo")

# ==========================================
# 1. 텔레그램 봇 설정 (Telegram Bot Settings)
# ==========================================
# 텔레그램 봇 토큰 (BotFather에서 새로 발급받은 키)
TELEGRAM_STOCK_BOT_TOKEN = os.environ.get("TELEGRAM_STOCK_BOT_TOKEN", "8784749281:AAELwjKcCr-Vr9xmsUb765aTau5ChD1wet8")
TELEGRAM_CRYPTO_BOT_TOKEN = os.environ.get("TELEGRAM_CRYPTO_BOT_TOKEN", "8668974147:AAHE2u9BuL-Wr7WXXTxjm6nOVxE-v2AxMbo")

# 메시지를 받을 채팅방 ID (Chat ID)
STOCK_TELEGRAM_CHAT_ID = os.environ.get("STOCK_TELEGRAM_CHAT_ID", "-5126724599")
CRYPTO_TELEGRAM_CHAT_ID = os.environ.get("CRYPTO_TELEGRAM_CHAT_ID", "8505339117")

# ==========================================
# 2. 가상 투자 기본 설정 (Virtual Investment Settings)
# ==========================================
# 1회 매수 시 투입할 가상 금액
INVEST_AMOUNT_KRW = 1000000  # 100만 원
INVEST_AMOUNT_USD = 1000     # 1,000 달러

# ==========================================
# 3. 투자 대상 종목 (Target Markets)
# ==========================================
# 미국 주식
US_TICKERS = {
    "AAPL": "애플", "MSFT": "마이크로소프트", "NVDA": "엔비디아", "GOOGL": "구글",
    "AMZN": "아마존", "META": "메타", "TSLA": "테슬라", "AVGO": "브로드컴",
    "LLY": "일라이릴리", "TSM": "TSMC", "JPM": "JP모건", "UNH": "유나이티드헬스",
    "V": "비자", "XOM": "엑슨모빌", "MA": "마스터카드", "JNJ": "존슨앤존슨",
    "PG": "P&G", "HD": "홈디포", "COST": "코스트코", "MRK": "머크"
}

# 한국 주식
KR_TICKERS = {
    "005930": "삼성전자", "000660": "SK하이닉스", "373220": "LG에너지솔루션",
    "207940": "삼성바이오로직스", "005380": "현대차", "000270": "기아",
    "068270": "셀트리온", "051910": "LG화학", "035420": "NAVER", "035720": "카카오"
}

# 업비트 코인
UPBIT_API_URL = "https://api.upbit.com/v1"
MAX_CRYPTO_CANDIDATES = 40  # 거래대금 상위 40개
CRYPTO_CANDLE_COUNT = 200

# ==========================================
# 3. 데이터 로드 설정
# ==========================================
# 파일 경로
HISTORY_STOCK = "history_stock.json"
HISTORY_CRYPTO = "history_crypto.json"
