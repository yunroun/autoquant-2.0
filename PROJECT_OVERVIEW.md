# AutoQuant 2.0 - 프로젝트 오버뷰 리포트

본 문서는 외부 AI 어시스턴트가 `AutoQuant` 프로젝트의 전체 맥락, 시스템 아키텍처 및 데이터 흐름을 단번에 파악할 수 있도록 작성된 종합 요약 가이드입니다.

---

## 0. 에이전트 체계: 키루 (KIRU)

AutoQuant 2.0의 공식 에이전트 코드네임은 **키루 (KIRU)**입니다 (PD 확정 2026-12-10). 작업 규칙의 원본은 [AGENTS.md](AGENTS.md)입니다.

- **소속**: 총괄 비서 **피루 (PIRU, `C:\Project\AI-secretary`)** 산하의 1호 하위 에이전트입니다. 하위 에이전트는 '루'자 돌림 이름을 씁니다.
- **실행 방식**: 상주형(Daemon)입니다. AWS EC2 + PM2로 24/7 가동하며, 이벤트(체결·손절·긴급 정지)는 텔레그램으로, 주기 성과는 `weekly_briefings`로 보고합니다.
- **허브 경유**: PD와의 대화 창구는 피루입니다. 피루는 Supabase를 읽기 전용으로 조회해 키루 상태를 브리핑합니다 (`autoquant_brief`). 키루는 다른 하위 에이전트를 직접 호출하지 않습니다.
- **호환성**: 피루가 읽는 테이블과 컬럼은 이름·의미를 바꾸지 않고, 컬럼을 추가하는 방식으로만 확장합니다. 키루 → 피루 표준 JSON 보고 포맷은 정의 예정입니다.

---

## 1. 시스템 전체 아키텍처 및 파이프라인

### 🖥️ 프론트엔드 (대시보드)
- **기술 스택:** React + Vite (Vanilla CSS)
- **배포 및 실행:** AWS EC2 서버 내부 또는 로컬에서 정적 빌드(`npm run build`) 후 제공되거나 개발 서버로 구동됩니다.
- **주요 기능:** Supabase 실시간 데이터를 구독하여 투자 현황, 포트폴리오 비중(파이 차트), 누적 수익률, 승률 및 매매 내역(History)을 시각적으로 렌더링합니다.

### ⚙️ 백엔드 및 퀀트 엔진 (자동매매 코어)
- **실행 환경:** AWS EC2 (Ubuntu) 환경에서 **PM2**를 사용하여 24시간 백그라운드 무중단 데몬으로 구동됩니다. (`bot-scheduler`, `bot-monitor`, `health-checker` 프로세스)
- **사용 언어:** Python 3
- **주요 기능:** 스케줄러 기반으로 주기적으로 주식 및 코인 시장 데이터를 수집하고, 기술적 지표 계산 후 AI의 최종 승인을 거쳐 매매를 집행합니다.

### 🗄️ 데이터베이스 및 인증 (Supabase)
- **플랫폼:** Supabase (PostgreSQL 기반 BaaS)
- **주요 테이블 스키마:**
  - `trades`: 종목명, 매수/매도 단가, 수량, PnL, 매매 상태(`active` / `sold`), 시장(`US`, `KR`, `CRYPTO`) 기록. (분할 매도 시 부분 매도 플래그와 함께 새로운 행 생성)
  - `ai_logs`: AI가 매매 판단을 내린 원문 이유, 점수, 판단 시각 기록.
  - `bot_settings`: 봇 일시정지, 특정 종목 블랙리스트 등 동적 설정 제어.

### 💹 외부 연동 (거래소 및 AI)
- **암호화폐(코인):** `Upbit API`를 사용하여 실시간 호가 조회 및 시장가 매수/매도 체결.
- **주식(미국/한국):** `yfinance` 라이브러리를 통해 시세를 수집. (현재 단계에서는 텔레그램 알림 형태의 종이 결제로 구동 중이나, 추후 증권사 Open API 연동을 통한 실전 자동 매매 집행 예정)
- **AI 면접관:** `Google Gemini API` (2.5 Flash) - 퀀트 데이터를 바탕으로 1~10점 스코어링 및 초보자용 요약 생성.
- **메신저:** `Telegram Bot API` - 매수/매도 체결, 익절/손절 시 실시간 알림 전송.

---

## 2. 핵심 디렉터리 및 주요 파일 역할

```text
C:\Project\AutoQuant\
├── ai/
│   ├── ai_engine.py       # Gemini API를 호출하여 기술적 지표를 분석하고 1~10점 매력도 점수를 산출 (Rate Limit 방어용 File Lock 탑재)
│   └── ai_translator.py   # AI 분석 결과를 텔레그램 알림용 '초보자 요약' 문구로 쉽게 번역
├── bots/
│   ├── bot_crypto.py      # 암호화폐(업비트) 퀀트 로직 및 실전 매수/추가 매수(물타기) 실행 모듈
│   ├── bot_stock.py       # 주식(KR/US) 퀀트 로직 평가 및 텔레그램 시그널 발송 모듈 (향후 실전 매매 연동을 위한 인터페이스 포함)
│   ├── bot_monitor.py     # 보유 중인 종목(active_trades)의 현재가를 실시간 감시하여 트레일링 스탑, 익절/손절 조건을 판단 및 매도 집행
│   └── run_scheduler.py   # PM2에 의해 실행되는 메인 루프. 주기적으로 bot_crypto와 bot_stock을 호출
├── infra/
│   ├── db_client.py       # Supabase REST API 통신 전담 (CRUD, 분할 매도 로직 등)
│   └── telegram_ui.py     # 텔레그램 메시지 포맷팅(이모지, 굵은 글씨 등 UX 일관성 유지) 및 발송 모듈
├── market/
│   ├── crypto_market.py   # 업비트 종목 필터링, 현재가 조회 모듈
│   ├── stock_market.py    # yfinance 주식 데이터 수집 및 개장 시간 판별 모듈
│   ├── technical_indicators.py # RSI, MACD, EMA, ATR 등 보조지표 수학적 계산
│   └── upbit_api.py       # 업비트 실전 투자 API 래퍼 (JWT 인증, 매수/매도 주문 실행)
├── dashboard/
│   ├── src/App.jsx        # 프론트엔드 메인 로직 (다중 매도 내역 그룹화, 승률 계산 및 테이블 렌더링)
│   └── src/index.css      # 대시보드 UI 스타일링 (Glassmorphism, Dark mode)
├── .env                   # 환경 변수 (Github에 절대 올라가지 않음)
└── .gitignore             # 깃 추적 제외 목록 (임시 Lock 파일, 빌드 폴더 등)
```

---

## 3. 실제 동작 흐름 (Data & Execution Flow)

1. **[데이터 수집]** `run_scheduler.py`가 주기적으로 작동하여 `market/crypto_market.py` 등을 통해 거래대금 상위 유망 종목 후보군을 추출.
2. **[기술적 분석]** `technical_indicators.py`를 통해 각 후보 종목의 RSI, MACD, EMA 정배열 상태, ATR(변동성)을 계산하고 자체 퀀트 스코어 산출.
3. **[AI 교차 검증]** 퀀트 점수가 높은 종목에 한해 `ai_engine.py`로 데이터를 넘겨 Gemini AI에게 최종 승인(매력도 점수)을 요청.
4. **[주문 체결]** 퀀트와 AI 모두 합격점을 주면 `bot_crypto.py`가 `upbit_api.py`를 호출하여 실제 시장가 매수(또는 물타기) 실행 (슬리피지 방어 로직 통과 후).
5. **[DB 저장 & 알림]** 체결된 데이터를 `db_client.py`를 통해 Supabase에 `active` 상태로 저장하고, `telegram_ui.py`를 거쳐 사용자 폰으로 알림 발송.
6. **[실시간 감시 & 매도]** 백그라운드의 `bot_monitor.py`가 Supabase의 `active` 종목을 감시하다가, 익절 목표가나 트레일링 스탑에 도달하면 업비트에 전량(또는 50%) 매도 주문을 넣고 DB를 `sold`로 업데이트.
7. **[프론트엔드 렌더링]** 사용자가 `dashboard/` 페이지 접속 시, DB에서 데이터를 긁어와 1차/2차 분할 매도 기록을 하나의 행으로 병합(Grouping)하여 승률과 수익률을 깔끔하게 표시.

---

## 4. 환경 변수 및 보안 구성 개요

보안을 위해 깃허브에 올라가지 않는 `.env` 파일에 모든 시크릿 키가 통합 관리됩니다.

- `GEMINI_API_KEY`: Google AI Studio (Gemini 2.5 Flash) 연동 키 (`ai_engine.py`에서 사용)
- `SUPABASE_URL` / `SUPABASE_KEY`: Supabase DB 호스트 주소 및 익명 인증 키 (`db_client.py`에서 사용)
- `TELEGRAM_STOCK_BOT_TOKEN` / `TELEGRAM_CRYPTO_BOT_TOKEN`: 주식 및 코인 알림 전용 텔레그램 봇 토큰
- `STOCK_TELEGRAM_CHAT_ID` / `CRYPTO_TELEGRAM_CHAT_ID`: 사용자의 텔레그램 고유 채팅방 ID
- `UPBIT_ACCESS_KEY` / `UPBIT_SECRET_KEY`: 업비트 실전 투자를 위한 Open API 인증 키 (`upbit_api.py`에서 JWT 토큰 서명에 사용)
- `LIVE_CRYPTO`: `True`일 경우 코인 실전 매매 집행, `False`일 경우 모의/알림 모드로만 동작 (`bot_crypto.py` 분기 처리에 사용)
- `LIVE_STOCK`: `True`일 경우 주식 실전 매매 집행(현재 API 연동 준비 중), `False`일 경우 모의/알림 모드로 동작 (`bot_stock.py` 분기 처리에 사용)
