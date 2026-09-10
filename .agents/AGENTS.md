# AutoQuant Project Rules

This file defines the strict constraints and rules that must be followed whenever maintaining or extending the AutoQuant trading bot.

## 1. 리스크 관리 최우선 (Risk Management First)
- **무한 물타기 금지 (Concentration Risk 방어):** 어떠한 경우에도 단일 종목에 현금을 무한정 투입하는 로직을 짜지 않는다. 반드시 `config.MAX_ADDITIONAL_BUYS`와 같은 하드캡(Hard Cap)을 두어 포트폴리오의 블랙홀 현상을 방어해야 한다.
- **최후 방어선 존중:** 락(Lock)이 걸린 이후에는 봇이 무조건 동면(Hold) 상태에 들어가며, 익절가나 기계적 손절가(Trailing Stop)에 도달할 때까지 절대 추가 자금을 투입하지 않도록 설계한다.

## 2. AI 자가 반성 로직 (Self-Reflection Architecture)
- **표본 부족 방지 (Minimum Sample Size):** AI 승률을 계산할 때는 단 1~2건의 결과로 극단적인 판단(예: 손실률 100%)을 내리지 않도록, 최소 3건 이상의 데이터가 쌓였을 때만 승률 로직이 발동하도록 조건문을 반드시 포함한다.
- **시장 격리 (Market Isolation):** 주식(KR, US)과 코인(CRYPTO)은 완전히 독립된 생태계이므로, 과거 기록을 불러올 때는 반드시 각 시장에 맞는 데이터만 필터링하여 오염을 방지한다.

## 3. UI/UX 일관성 (Telegram UI)
- **통일된 디자인:** 텔레그램 알림은 항상 `telegram_ui.py`의 중앙 집중식 포맷(이모지, 굵은 글씨 등)을 따른다.
- **원화 직관성:** 미국 주식(USD) 관련 알림을 보낼 때는 사용자의 직관을 위해 반드시 `yfinance` 등을 이용해 실시간 원화(KRW) 환산 금액을 괄호 안에 병기한다.

## 4. 보고 및 브리핑 원칙 (Reporting & Briefing Principles)
- **개별 종목 팩트 체크 (Granular Fact-Checking):** 수익률이나 포트폴리오 상태를 브리핑할 때는 절대로 시장(Market) 단위의 단순 합산 수치(예: "미국 주식 총합 +3달러")에 의존하여 성급한 일반화를 하지 않는다. 반드시 데이터베이스나 대시보드의 **개별 종목 데이터를 하나하나 대조**하여, 손실 중인 종목과 수익 중인 종목을 투명하게 분리해서 보고한다.
- **객관적이고 신중한 태도 (Objective & Prudent Tone):** 확정 손실(Realized Loss)이 발생했거나 전체 자산 대비 유의미한 하락이 있을 경우, 맹목적인 낙관론(예: "손절 방어력 덕분에 치명적이지 않습니다")을 배제하고, 투자자의 리스크를 직시하는 매우 객관적이고 신중한 톤으로 브리핑한다.
