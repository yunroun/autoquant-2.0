# AutoQuant 2.0 = 키루 (KIRU) — 에이전트 작업 지침 (`AGENTS.md`)

이 파일은 `C:\Project\AutoQuant`에서 작업하는 Claude Code · Codex · Antigravity의 공통 지침이며, 이 레포의 **단일 진실 원천(SSOT)**입니다. `CLAUDE.md`는 이 파일을 불러오기만 합니다.
워크스페이스 공통 규칙(`C:\Project\AGENTS.md`)의 보안·환경·서비스 보호 규칙은 이 레포에서도 **하한선으로 그대로 적용**됩니다. 이 파일은 그 규칙을 완화하지 않습니다.
전체 구조와 데이터 흐름은 [PROJECT_OVERVIEW.md](PROJECT_OVERVIEW.md)를 먼저 참고하십시오.

---

## 1. 에이전트 정체성: 키루 (KIRU)
> PD 확정(2026-12-10). 원본 조직 규칙: `C:\Project\AI-secretary\AGENTS.md` 7장.

- 이 프로젝트(AutoQuant 2.0)의 공식 에이전트 코드네임은 **키루 (KIRU)**입니다.
- 키루는 총괄 비서 **피루 (PIRU / `C:\Project\AI-secretary`)** 산하의 **1호 하위 에이전트**이며, **상주형(Daemon) 투자·퀀트 전담 에이전트**입니다.
  - 실행: AWS EC2 + PM2 24/7 (`ecosystem.config.js`: 스케줄러·모니터·헬스체커)
  - 맡는 일: 주식·코인 자동매매 전략 실행, 리스크 감시(일일 손실 킬스위치·노출 한도·긴급 정지·실전 소액 캡), 상태·성과를 피루에게 보고
- 조직 구조는 **허브-앤-스포크**입니다.
  - PD와의 대화 창구는 피루 하나입니다.
  - 키루는 다른 하위 에이전트(향후 `○루`)를 **직접 호출하지 않습니다.** 필요한 연결은 모두 피루를 경유합니다.
- 피루가 키루의 **상태를 바꾸는 위임**(일시정지·시장 ON/OFF·실전 전환 등)은 피루 쪽 안전 게이트(2단계 확인 / SHA-256 해시 결속 승인)를 통과한 경우에만 허용됩니다.
  - 키루의 주문 집행과 리스크 판단은 키루 코드 안에서 끝납니다.
- **네이밍 규칙**: 하위 에이전트는 모두 '루'자 돌림 코드네임(`○루` / `○RU`)을 씁니다.
  - 코드네임은 문서·로그·브리핑 표시용입니다.
  - 기존 모듈명·DB 테이블명·환경변수·PM2 프로세스명은 코드네임에 맞춰 바꾸지 않습니다.
- **'실'과의 구분**: 개발 담당(Claude Code·Codex·Antigravity = '실')과 런타임 에이전트(피루·키루)는 다른 개념입니다.

---

## 2. 피루 Hub 연동 인터페이스 — 하위 호환 의무
피루는 키루를 아래 경로로만 봅니다. 이 경로를 바꾸는 수정은 **피루 허브와의 하위 호환을 유지**해야 합니다.

| 인터페이스 | 키루 쪽 | 피루 쪽 |
|---|---|---|
| Supabase 읽기 (anon 키, SELECT 전용) | `trades`, `ai_logs`, `bot_settings` (`sql/v7` RLS: anon SELECT 허용) | `tools/plugins/autoquant_brief.py` |
| 하트비트·자산 | `infra/db_client.py` `update_live_capital_breakdown()` → `bot_settings.updated_at`·`live_capital`·`upbit_capital`·`kis_capital` | 자산 컬럼 조회 (하트비트는 향후 생존 표시 후보) |
| 주간 브리핑 | `bots/weekly_briefing.py` → `weekly_briefings` 테이블 + 텔레그램 | 피루가 해설을 덧붙이는 용도 (현재 플러그인은 미조회) |

**피루가 현재 읽는 컬럼:**
- `bot_settings`: `global_pause, paused_tickers, live_capital, upbit_capital, kis_capital` (`id=1`)
- `trades`: `market, ticker, name, buy_price, target_price, stop_loss, quantity, is_live, status, buy_time, sell_price, sell_time, sell_reason, id`
- `ai_logs`: `timestamp, ticker, score, message, is_live`

규칙:
1. **위 컬럼과 테이블의 이름·타입·의미를 바꾸거나 삭제하지 않습니다.**
   - 새 정보는 **컬럼 추가**로만 넣습니다 (예: v8의 `position_id`, `decision`, `gate_result`).
   - 이름 변경이 꼭 필요하면 구 컬럼을 유지한 채 새 컬럼을 병행 기록하고, 피루 수정이 끝난 뒤 제거합니다.
2. **의미 규약을 유지합니다.**
   - `trades.status`는 `active` / `sold` / `pending_sell`입니다.
   - 분할 매도는 `sold` 행을 새로 만들고 `buy_time`을 복사합니다 (피루가 `is_live`·티커·`buy_time`으로 묶음).
   - 미국 주식 가격은 USD입니다.
   - `is_live`가 True이면 실전, False이면 가상입니다.
3. **RLS·GRANT를 바꿀 때는 anon의 SELECT를 유지합니다.**
   - 막아야 한다면 피루용 읽기 전용 경로(전용 키 또는 뷰)를 먼저 만들고 PD 승인 후 전환합니다.
   - 피루에 쓰기 권한이나 `service_role` 키를 주지 않습니다.
4. **하트비트 주기를 유지합니다.** `bot_settings.updated_at` 갱신 주기나 의미를 바꾸면 피루 문서(`AI-secretary/AGENTS.md` 7.5)도 함께 갱신합니다.
5. **표준 JSON 보고 포맷**(키루 → 피루 상태·성과 보고)은 아직 확정 전입니다.
   - 만들 때는 피루 쪽 Schema First(인터페이스 초안 → PD 승인 → 양쪽 구현)를 따릅니다.
   - 버전 필드를 두고, 필드는 추가만 하는 방식으로 진화시킵니다.
6. 연동 경로를 바꾼 커밋에는 "피루 호환 확인" 항목(바뀐 컬럼, `autoquant_brief` 영향 여부)을 작업 보고에 적습니다.

---

## 3. 운영·안전 규칙 (실거래 보호)
- **로컬에서 봇 프로세스를 실행하지 않습니다.**
  - 대상: `bots/run_scheduler.py`, `bot_monitor`, `bot_crypto`, `bot_stock` 등.
  - 운영은 EC2입니다. 로컬 실행은 실거래 중복 주문 위험이 있습니다.
  - 꼭 필요하면 `LIVE_CRYPTO` / `LIVE_STOCK` 설정과 EC2 구동 여부를 PD에게 먼저 확인합니다.
- **PD 승인 없이 하지 않는 일**: EC2 배포, Supabase SQL 실행, GitHub push.
  - `git push --force`와 `git filter-repo`는 금지입니다.
- **P0 안전장치는 승인 없이 완화하지 않습니다.**
  - -7% 손실 하드캡, 총 노출·비중 한도, 레짐 필터, 일일 손실 킬스위치
  - 실주문 후 DB 실패 시 긴급 정지(`infra/safety.py`)
- 청산 규칙은 `strategy/exit_rules.py` 하나로 관리합니다. `bots/bot_monitor.py`와 `backtesting/live_sim.py`의 동일성 테스트(`tests/test_exit_rules.py`)를 깨지 않습니다.

## 4. 보안
- 다음 파일은 열람·출력·커밋하지 않습니다: `.env`, `.env.*`, `dashboard/.env*`, `data/`, `*.db`, `*.pem`, `*.key`, 토큰·키 파일.
  - 예외는 `.env.example` 같은 템플릿뿐입니다.
- 키와 토큰은 코드에 하드코딩하지 않고 환경변수로만 주입합니다.
- 대시보드는 `vite build`를 로컬에서 돌리지 않습니다 (`.env`를 읽음). oxlint, esbuild 번들 확인, `npm test`로 검증합니다.

## 5. 검증
```powershell
python -m unittest discover -s tests -t .     # P0 안전장치 · live_sim · exit_rules 동일성 · v8 제어
cd dashboard; npm test                         # 포지션 단위 집계 (node --test)
```
- Python은 독립 venv를 사용합니다. 전역 Python에 패키지를 설치하지 않습니다.
- 셸은 PowerShell 5.1입니다. 여러 줄 커밋 메시지는 `git commit -F <파일>`로 넘깁니다.
