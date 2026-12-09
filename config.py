# AutoQuant 2.0 (From Scratch) Configuration

import os
from dotenv import load_dotenv
load_dotenv()

# ==========================================
# 0. 핵심 API 설정 (중요)
# ==========================================
# 구글 Gemini AI API 키
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

# Supabase 데이터베이스 설정
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "")

# 실전 투자(Real Trading) 스위치 - 자산군별 분리
LIVE_CRYPTO = os.environ.get("LIVE_CRYPTO", "False").lower() == "true"

# [LIVE_STOCK 가드] KIS 주문 API(매수/매도)가 아직 구현되지 않았으므로, .env 에서 LIVE_STOCK=True 를
# 요청하더라도 실제 주문 없이 '실전' 기록(is_live=True)이 남지 않도록 실효값을 False 로 강제한다.
# KIS 주문 모듈을 구현·검증한 뒤에만 KIS_ORDER_IMPLEMENTED 를 True 로 바꾼다.
LIVE_STOCK_REQUESTED = os.environ.get("LIVE_STOCK", "False").lower() == "true"
KIS_ORDER_IMPLEMENTED = False
LIVE_STOCK = LIVE_STOCK_REQUESTED and KIS_ORDER_IMPLEMENTED

# 업비트 실전 매매 API 키
UPBIT_ACCESS_KEY = os.environ.get("UPBIT_ACCESS_KEY", "")
UPBIT_SECRET_KEY = os.environ.get("UPBIT_SECRET_KEY", "")

# 한국투자증권 KIS Open API
KIS_APP_KEY = os.environ.get("KIS_APP_KEY", "")
KIS_APP_SECRET = os.environ.get("KIS_APP_SECRET", "")
KIS_CANO = os.environ.get("KIS_CANO", "")
KIS_ACNT_PRDT_CD = os.environ.get("KIS_ACNT_PRDT_CD", "01")
KIS_URL = os.environ.get("KIS_URL", "https://openapi.koreainvestment.com:9443")

# ==========================================
# 1. 텔레그램 봇 설정 (Telegram Bot Settings)
# ==========================================
# 텔레그램 봇 토큰 (BotFather에서 발급)
TELEGRAM_STOCK_BOT_TOKEN = os.environ.get("TELEGRAM_STOCK_BOT_TOKEN", "")
TELEGRAM_CRYPTO_BOT_TOKEN = os.environ.get("TELEGRAM_CRYPTO_BOT_TOKEN", "")

# 메시지를 받을 채팅방 ID (Chat ID)
STOCK_TELEGRAM_CHAT_ID = os.environ.get("STOCK_TELEGRAM_CHAT_ID", "")
CRYPTO_TELEGRAM_CHAT_ID = os.environ.get("CRYPTO_TELEGRAM_CHAT_ID", "")

# ==========================================
# 2. 가상 투자 기본 설정 (Virtual Investment Settings)
# ==========================================
# 가상 투자 초기 시드머니
INITIAL_VIRTUAL_BUDGET = 10000000  # 1,000만 원

# 1회 매수 시 투입 비율 (총 자산 대비 고정 비율 포지션 사이징)
# 총 자산이 920만 원이면 → 1회 기본 매수금 = 92만 원 (자동 방어: 자산이 줄면 금액도 비례 감소)
POSITION_SIZE_PCT = 0.10  # 총 자산의 10% (기존 3%)

# 언더사이징 방지: AI 비중/변동성 페널티가 적용돼도 1회 매수금은 아래 하한 이상 보장
# 하한 = max(총자산 × MIN_POSITION_PCT, MIN_POSITION_KRW), 단 1회 기본 매수금(POSITION_SIZE_PCT)을 넘지 않음
MIN_POSITION_PCT = 0.05      # 총 자산의 5% 이상
MIN_POSITION_KRW = 500000    # 또는 50만 원 이상 (둘 중 큰 값)

# 자산군별 동시 최대 보유 종목 수
# 주식은 '가중 슬롯' 방식: 이미 1차 익절 후 손절선이 본전 이상으로 잠긴(무손실) 종목은
# STOCK_RISKFREE_SLOT_WEIGHT 만큼만 슬롯을 차지한다. (가중 합계 < MAX_STOCK_POSITIONS 일 때 신규 매수 허용)
# 단, 물리적 보유 종목 수는 MAX_STOCK_POSITIONS_HARD 를 절대 넘지 않는다. (총 투자 비중 70% 상한도 별도 적용)
MAX_STOCK_POSITIONS = 5
STOCK_RISKFREE_SLOT_WEIGHT = 0.5
MAX_STOCK_POSITIONS_HARD = 7
MAX_CRYPTO_POSITIONS = 3

# 주식 시장 레짐 필터 (코인의 BTC EMA20 필터와 동일 철학)
# 시장별 대표 지수가 일봉 EMA20 대비 얼마나 위/아래에 있는지(gap)로 신규 매수 배율을 결정한다.
#  - gap >= STOCK_REGIME_FULL_GAP        : 배율 1.0 (정상 매수)
#  - STOCK_REGIME_BLOCK_GAP <= gap < FULL : 배율 STOCK_REGIME_REDUCED_MULT (매수금 축소)
#  - gap < STOCK_REGIME_BLOCK_GAP        : 배율 0.0 (신규 매수/물타기 전면 차단)
# 지수가 여러 개면 가장 약한(gap 최소) 지수를 기준으로 한다.
STOCK_REGIME_INDEXES = {
    "KR": ["^KS11", "^KQ11"],   # KOSPI, KOSDAQ
    "US": ["^GSPC", "^IXIC"],   # S&P500, NASDAQ
}
STOCK_REGIME_FULL_GAP = 0.0
STOCK_REGIME_BLOCK_GAP = -0.03
STOCK_REGIME_REDUCED_MULT = 0.5

# 전체 포트폴리오 총 투자 비중 상한 (신규 매수/물타기 모두 적용, 현금 최소 30% 보존)
MAX_TOTAL_EXPOSURE_PCT = 0.70
USD_KRW_FALLBACK = 1350  # 포트폴리오 환산용 고정 환율(배분 판단 전용)

# 레거시 (물타기 한도 계산용 폴백)
INVEST_AMOUNT_KRW = 1000000  # 100만 원
INVEST_AMOUNT_USD = 1000     # 1,000 달러

# 단일 종목 최대 물타기 허용 횟수 (블랙홀 방어)
MAX_ADDITIONAL_BUYS = 3

# ATR 기반 목표가/손절가 배수
ATR_TAKE_PROFIT_MULT = 3.0   # 목표가 = 매수가 + ATR × 3.0
ATR_STOP_LOSS_MULT = 1.0     # 손절가 = 매수가 - ATR × 1.0 (기존 1.5에서 축소)

# 손절 퍼센티지 하드캡 (ATR이 아무리 크더라도 절대 이 이상 잃지 않음)
MAX_LOSS_PCT = 0.07  # 최대 -7%

# 손절 후 재진입 금지 기간 (이 기간 내 같은 종목 재매수 차단)
COOLDOWN_DAYS = 7  # 7일

# 익절/손절 후 동일 종목 재진입 금지 기간 (추세 끝물 재진입 방지)
RE_ENTRY_COOLDOWN_HOURS = 24

# 7일 누적 상승률 차단 필터 (FOMO 방지)
ENTRY_BLOCK_7D_GAIN_PCT = 0.25

# 조기 중간 익절 (Early Take-Profit): +9% 도달 시 25% 선제 익절, 잔여 물량 손절선을 본전 이상으로 고정
EARLY_TP_PCT = 9.0
EARLY_TP_RATIO = 0.25

# [청산 프로필] 판정 규칙은 strategy/exit_rules.py (오프라인 live_sim 과 단일 소스)
#  - baseline (기본값): 현행 규칙 (+7% 본전 스탑, +9% 25% 조기 익절, 3×ATR 30% 분할, 고점 -10% 트레일링)
#  - d               : P2 채택 후보 (본전 스탑은 1차 분할 익절 이후에만, 조기 익절 없음, 고점 - 2.0×ATR 트레일링)
#                      진입 ATR(trades.entry_atr, sql/v8)이 없는 기존 포지션은 고점 -10% 트레일링으로 폴백
# .env 의 EXIT_PROFILE 로 전체, EXIT_PROFILE_KR / EXIT_PROFILE_US / EXIT_PROFILE_CRYPTO 로 시장별 지정.
# 알 수 없는 값은 baseline 으로 처리한다. 손절가를 낮추는 경우는 없다 (하드캡 -7% 는 진입 시 그대로).
EXIT_PROFILE = os.environ.get("EXIT_PROFILE", "baseline").strip().lower() or "baseline"
EXIT_PROFILE_BY_MARKET = {
    m: (os.environ.get(f"EXIT_PROFILE_{m}", "").strip().lower() or None) for m in ("KR", "US", "CRYPTO")
}
EXIT_D_TRAILING_ATR_MULT = 2.0

# [실전 소액 캡 상한] 대시보드(bot_settings)의 live_crypto_max_order_krw / live_crypto_max_exposure_krw 는
# 이 값을 넘을 수 없다(봇이 min 으로 클램프, SQL CHECK 도 동일 상한). NULL(미설정)이면 캡 없이 기존 사이징.
LIVE_CRYPTO_CAP_CEILING_KRW = 100_000_000
UPBIT_MIN_ORDER_KRW = 5000   # 업비트 최소 주문 금액 (캡 적용 후 이보다 작으면 주문하지 않음)

# BTC 레짐 필터 완충: BTC 현재가가 일봉 EMA20 x (1 + 버퍼) 를 초과해야만 신규 코인 매수 허용
BTC_REGIME_BUFFER = 0.015

# 일일(UTC 기준) 신규 코인 진입 종목 수 상한 (알트 동시 진입 쏠림 방지)
MAX_NEW_CRYPTO_PER_DAY = 2

# [일일 손실 킬스위치] 당일(KST 00:00 이후) 실현 손익이 기준 자산의 -N% 이하이면 당일 신규 매수/물타기 차단.
# 코인 봇은 CRYPTO 청산분, 주식 봇은 KR/US 청산분만 집계한다. 조회 실패 시에도 매수를 차단한다(fail-closed).
DAILY_LOSS_LIMIT_PCT = 0.05

# [긴급 매도] 실주문 실패 시 재시도 간격(초) 과 동일 건 텔레그램 경고 최소 간격(초)
PENDING_SELL_RETRY_SEC = 60
PENDING_SELL_ALERT_INTERVAL_SEC = 600

# [주간 브리핑] 매주 일요일 21시(KST) 발송 채널 ('crypto' 또는 'stock' 텔레그램 봇)
WEEKLY_BRIEFING_WEEKDAY = 6   # 0=월 ... 6=일
WEEKLY_BRIEFING_HOUR = 21
WEEKLY_BRIEFING_BOT_TYPE = "crypto"

# ==========================================
# 3. 투자 대상 종목 (Target Markets)
# ==========================================
# 미국 주식 (시총 상위 빅테크 + AI, 반도체, 레버리지, 바이오 등 50개)
US_TICKERS = {
    "AAPL": "애플", "MSFT": "마이크로소프트", "NVDA": "엔비디아", "GOOGL": "알파벳", "AMZN": "아마존",
    "META": "메타", "TSLA": "테슬라", "AVGO": "브로드컴", "LLY": "일라이릴리", "TSM": "TSMC",
    "JPM": "JP모건", "UNH": "유나이티드헬스", "V": "비자", "XOM": "엑슨모빌", "MA": "마스터카드",
    "JNJ": "존슨앤존슨", "PG": "P&G", "HD": "홈디포", "COST": "코스트코", "MRK": "머크",
    "PLTR": "팔란티어", "ARM": "ARM", "SMCI": "슈퍼마이크로", "CRWD": "크라우드스트라이크", "AMD": "AMD",
    "QCOM": "퀄컴", "INTC": "인텔", "NFLX": "넷플릭스", "ADBE": "어도비", "CRM": "세일즈포스",
    "ASML": "ASML", "NVO": "노보노디스크", "WMT": "월마트", "BAC": "뱅크오브아메리카", "KO": "코카콜라",
    "PEP": "펩시", "MCD": "맥도날드", "DIS": "디즈니", "CSCO": "시스코", "IBM": "IBM",
    "TQQQ": "나스닥3배(TQQQ)", "SOXL": "반도체3배(SOXL)", "UPRO": "S&P500 3배(UPRO)", "SPY": "S&P500(SPY)", "QQQ": "나스닥(QQQ)",
    "MSTR": "마이크로스트레티지", "COIN": "코인베이스", "UBER": "우버", "ABNB": "에어비앤비", "SNOW": "스노우플레이크"
}

# 한국 주식 (시총 상위 + 방산, K뷰티, K푸드, 전력설비, 바이오 주도주 50개)
KR_TICKERS = {
    "005930": "삼성전자", "000660": "SK하이닉스", "373220": "LG에너지솔루션", "207940": "삼성바이오로직스", "005380": "현대차",
    "000270": "기아", "068270": "셀트리온", "051910": "LG화학", "035420": "NAVER", "035720": "카카오",
    "105560": "KB금융", "055550": "신한지주", "012330": "현대모비스", "028260": "삼성물산", "032830": "삼성생명",
    "003550": "LG", "033780": "KT&G", "066570": "LG전자", "011200": "HMM", "009150": "삼성전기",
    "196170": "알테오젠", "247540": "에코프로비엠", "086520": "에코프로", "028300": "HLB", "091990": "셀트리온헬스케어",
    "259960": "크래프톤", "036570": "엔씨소프트", "251270": "넷마블", "042700": "한미반도체", "108320": "LX세미콘",
    "012450": "한화에어로스페이스", "079550": "LIG넥스원", "047810": "한국항공우주", "069080": "웹젠", "005490": "POSCO홀딩스",
    "267260": "HD현대일렉트릭", "010120": "LS일렉트릭", "004020": "현대제철", "010950": "S-Oil", "009540": "HD한국조선해양",
    "003230": "삼양식품", "097950": "CJ제일제당", "271560": "오리온", "252670": "KODEX 200선물인버스2X", "122630": "KODEX 레버리지",
    "252710": "TIGER 200선물인버스2X", "259960": "크래프톤", "090430": "아모레퍼시픽", "257720": "실리콘투", "041510": "에스엠"
}

# 업비트 코인
UPBIT_API_URL = "https://api.upbit.com/v1"
MAX_CRYPTO_CANDIDATES = 100  # 거래대금 상위 100개
CRYPTO_CANDLE_COUNT = 200
