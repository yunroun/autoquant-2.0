# AutoQuant 2.0 (키루 KIRU) — Claude Code 지침

이 레포의 지침 원본은 `AGENTS.md` 하나입니다 (Claude Code · Codex · Antigravity 공용). 내용을 고칠 때는 AGENTS.md만 수정하세요.

## 빠른 요약
- 이 프로젝트의 에이전트 코드네임은 **키루(KIRU)**입니다. 총괄 비서 **피루(PIRU, `C:\Project\AI-secretary`)** 산하의 **상주형 투자·퀀트 하위 에이전트**(AWS EC2 24/7)이며, 다른 하위 에이전트와는 피루를 경유해서만 연결합니다.
- 피루 연동 경로(Supabase `trades`·`ai_logs`·`bot_settings` 읽기, 하트비트, `weekly_briefings`)는 **하위 호환 유지**가 원칙입니다. 컬럼은 추가만 하세요 (AGENTS.md 2장).
- 로컬 봇 실행 금지, EC2 배포·SQL 실행·push는 PD 승인 후에만 합니다.

@AGENTS.md
