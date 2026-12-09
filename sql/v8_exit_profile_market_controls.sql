-- =====================================================================
-- AutoQuant 2.0  v8 — 청산 프로필 데이터 · 포지션 단위 집계 · 시장/모드별 ON/OFF · 실전 소액 캡 · AI 게이트 기록
-- =====================================================================
-- 전제: sql/v7_security_rls_and_briefings.sql 이 먼저 적용돼 있어야 한다 (dashboard_admins / is_dashboard_admin()).
-- 성격: 컬럼·테이블·트리거 '추가'만 한다 (기존 데이터 삭제·타입 변경 없음). 여러 번 실행해도 안전(idempotent).
-- 하위 호환: 봇 코드는 이 마이그레이션 전에도 동작한다 (PGRST204 → 기존 컬럼만으로 재시도, 토글 컬럼 없으면 '모두 ON').
-- 적용 순서(PD 승인): v7 → v8 → EC2 봇 배포(EXIT_PROFILE=baseline) → 대시보드 배포.
-- 적용 후 PostgREST 스키마 캐시 갱신: NOTIFY pgrst, 'reload schema';  (맨 아래 포함)
-- =====================================================================

-- ---------------------------------------------------------------------
-- [STEP 0] v7 적용 여부 확인
-- ---------------------------------------------------------------------
DO $$
BEGIN
    IF to_regprocedure('public.is_dashboard_admin()') IS NULL THEN
        RAISE EXCEPTION 'v8 은 v7(sql/v7_security_rls_and_briefings.sql) 적용 후에 실행하세요 (is_dashboard_admin() 없음)';
    END IF;
END $$;

-- ---------------------------------------------------------------------
-- [STEP 1] trades: 진입 ATR · 최초 손절가 · 포지션 묶음 키
-- ---------------------------------------------------------------------
--  entry_atr    : 진입(물타기 포함) 시점 ATR. EXIT_PROFILE=d 의 '고점 - 2.0×ATR' 트레일링에 사용 (없으면 -10% 폴백)
--  initial_stop : 진입 시점 손절가. 포지션 단위 R(= 수익률 / 최초 손절 폭) 계산용 (stop_loss 는 이후 계속 바뀜)
--  position_id  : 같은 진입의 활성 행과 분할 청산 행을 묶는 키 (봇이 매수 시 uuid 생성, 분할 매도 행에 복사)
ALTER TABLE public.trades ADD COLUMN IF NOT EXISTS entry_atr    NUMERIC;
ALTER TABLE public.trades ADD COLUMN IF NOT EXISTS initial_stop NUMERIC;
ALTER TABLE public.trades ADD COLUMN IF NOT EXISTS position_id  UUID;

-- 기존 행 백필: 분할 익절 행은 buy_time 을 그대로 복사해 왔으므로 (시장, 티커, buy_time) 이 같은 행이 한 포지션이다.
-- 결정적 UUID(md5) 로 채워 활성 잔량 행과 이미 청산된 분할 행이 같은 position_id 를 갖게 한다.
UPDATE public.trades
   SET position_id = md5(coalesce(market, '') || '|' || coalesce(ticker, '') || '|' || coalesce(buy_time::text, ''))::uuid
 WHERE position_id IS NULL;

CREATE INDEX IF NOT EXISTS trades_position_id_idx ON public.trades (position_id);

-- ---------------------------------------------------------------------
-- [STEP 2] bot_settings: 시장 × 모드(실전/가상) 신규 진입 토글 + 실전 코인 소액 캡
-- ---------------------------------------------------------------------
--  *_live_enabled    : 실전(is_live=True) 신규 진입 허용. OFF + 가상 ON 이면 실주문 없이 가상 기록으로 진입(데이터 수집)
--  *_virtual_enabled : 가상(is_live=False) 신규 진입 허용
--  시장 OFF 는 '신규 매수·물타기'만 막는다. 보유 포지션 익절/손절 감시와 긴급 매도는 그대로 동작한다.
--  live_crypto_max_order_krw    : 실전 코인 1회 주문 상한 (NULL = 제한 없음 = 기존 사이징)
--  live_crypto_max_exposure_krw : 실전 코인 총 투자금 상한 (NULL = 제한 없음)
--  상한 1억 원은 config.LIVE_CRYPTO_CAP_CEILING_KRW 와 같다 (봇도 같은 값으로 클램프).
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS crypto_live_enabled    BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS crypto_virtual_enabled BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS kr_live_enabled        BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS kr_virtual_enabled     BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS us_live_enabled        BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS us_virtual_enabled     BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS live_crypto_max_order_krw    NUMERIC;
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS live_crypto_max_exposure_krw NUMERIC;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'bot_settings_live_crypto_caps_range') THEN
        ALTER TABLE public.bot_settings ADD CONSTRAINT bot_settings_live_crypto_caps_range CHECK (
            (live_crypto_max_order_krw    IS NULL OR (live_crypto_max_order_krw    >= 0 AND live_crypto_max_order_krw    <= 100000000)) AND
            (live_crypto_max_exposure_krw IS NULL OR (live_crypto_max_exposure_krw >= 0 AND live_crypto_max_exposure_krw <= 100000000))
        );
    END IF;
END $$;

-- 관리자(로그인 + dashboard_admins) 만 새 제어 컬럼을 수정할 수 있다.
-- (행 단위 제한은 v7 의 "admin_update_bot_settings" RLS 정책이 그대로 적용된다)
GRANT UPDATE (crypto_live_enabled, crypto_virtual_enabled, kr_live_enabled, kr_virtual_enabled,
              us_live_enabled, us_virtual_enabled, live_crypto_max_order_krw, live_crypto_max_exposure_krw)
    ON public.bot_settings TO authenticated;

-- ---------------------------------------------------------------------
-- [STEP 3] bot_settings 변경 감사 로그 (누가·언제·무엇을)
-- ---------------------------------------------------------------------
-- 봇이 5분마다 갱신하는 하트비트/자산 컬럼(updated_at, live_capital, upbit_capital, kis_capital, last_error)만
-- 바뀐 경우는 기록하지 않는다. 그 외 컬럼(일시정지·토글·캡 등)이 바뀌면 변경 전/후 값을 남긴다.
CREATE TABLE IF NOT EXISTS public.bot_settings_audit (
    id          BIGSERIAL PRIMARY KEY,
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor_id    UUID,                -- auth.uid() (대시보드 관리자). 봇(service_role)·SQL 편집기는 NULL
    actor_role  TEXT,                -- JWT role (authenticated / service_role / ...) 또는 DB 사용자
    changes     JSONB NOT NULL       -- {"컬럼": {"old": .., "new": ..}, ...}
);

CREATE OR REPLACE FUNCTION public.audit_bot_settings_change()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    old_j   JSONB := to_jsonb(OLD);
    new_j   JSONB := to_jsonb(NEW);
    diff    JSONB := '{}'::jsonb;
    k       TEXT;
    claims  JSONB;
BEGIN
    FOR k IN SELECT jsonb_object_keys(new_j) LOOP
        IF k IN ('updated_at', 'live_capital', 'upbit_capital', 'kis_capital', 'last_error') THEN
            CONTINUE;
        END IF;
        IF (old_j -> k) IS DISTINCT FROM (new_j -> k) THEN
            diff := diff || jsonb_build_object(k, jsonb_build_object('old', old_j -> k, 'new', new_j -> k));
        END IF;
    END LOOP;
    IF diff <> '{}'::jsonb THEN
        BEGIN
            claims := nullif(current_setting('request.jwt.claims', true), '')::jsonb;
        EXCEPTION WHEN others THEN
            claims := NULL;
        END;
        INSERT INTO public.bot_settings_audit (actor_id, actor_role, changes)
        VALUES (auth.uid(), coalesce(claims ->> 'role', current_user), diff);
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.audit_bot_settings_change() FROM PUBLIC;

DROP TRIGGER IF EXISTS bot_settings_audit_trg ON public.bot_settings;
CREATE TRIGGER bot_settings_audit_trg
    AFTER UPDATE ON public.bot_settings
    FOR EACH ROW EXECUTE FUNCTION public.audit_bot_settings_change();

-- 감사 로그: 관리자만 읽기, 쓰기는 트리거(SECURITY DEFINER)만
REVOKE ALL ON public.bot_settings_audit FROM anon, authenticated;
GRANT SELECT ON public.bot_settings_audit TO authenticated;
ALTER TABLE public.bot_settings_audit ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "admin_read_bot_settings_audit" ON public.bot_settings_audit;
CREATE POLICY "admin_read_bot_settings_audit" ON public.bot_settings_audit
    FOR SELECT TO authenticated USING (public.is_dashboard_admin());

-- ---------------------------------------------------------------------
-- [STEP 4] ai_logs: AI 판단(decision) · 진입 게이트 결과 · 연결된 거래
-- ---------------------------------------------------------------------
--  decision     : BUY / HOLD / SKIP (ai_engine 이 계산하던 값 — 과거에는 저장되지 않았음)
--  tech_score   : AI 평가 전 기술 점수,  final_score : 기술 + AI 합산 점수,  ai_ratio : AI 권장 비중
--  gate_result  : ENTERED / ENTERED_ADD / REJECTED_SCORE / REJECTED_EXPOSURE / REJECTED_ADD_RULE /
--                 REJECTED_CHASE / REJECTED_LIVE_CAP / ORDER_FAILED / DB_FAILED  (NULL = 판정 전 또는 구버전)
--  trade_id     : 진입한 거래 id (trades.id 와 같은 타입으로 생성)
--  exit_profile : 기록 시점 청산 프로필 (baseline / d)
ALTER TABLE public.ai_logs ADD COLUMN IF NOT EXISTS decision     TEXT;
ALTER TABLE public.ai_logs ADD COLUMN IF NOT EXISTS market       TEXT;
ALTER TABLE public.ai_logs ADD COLUMN IF NOT EXISTS tech_score   INTEGER;
ALTER TABLE public.ai_logs ADD COLUMN IF NOT EXISTS final_score  INTEGER;
ALTER TABLE public.ai_logs ADD COLUMN IF NOT EXISTS ai_ratio     NUMERIC;
ALTER TABLE public.ai_logs ADD COLUMN IF NOT EXISTS gate_result  TEXT;
ALTER TABLE public.ai_logs ADD COLUMN IF NOT EXISTS exit_profile TEXT;
ALTER TABLE public.ai_logs ADD COLUMN IF NOT EXISTS is_live      BOOLEAN DEFAULT FALSE;

DO $$
DECLARE
    id_type TEXT;
BEGIN
    SELECT format_type(a.atttypid, a.atttypmod) INTO id_type
      FROM pg_attribute a
     WHERE a.attrelid = 'public.trades'::regclass AND a.attname = 'id' AND NOT a.attisdropped;
    IF id_type IS NULL THEN
        RAISE EXCEPTION 'public.trades.id 컬럼을 찾을 수 없습니다';
    END IF;
    EXECUTE format('ALTER TABLE public.ai_logs ADD COLUMN IF NOT EXISTS trade_id %s', id_type);
END $$;

CREATE INDEX IF NOT EXISTS ai_logs_trade_id_idx ON public.ai_logs (trade_id);
CREATE INDEX IF NOT EXISTS ai_logs_gate_result_idx ON public.ai_logs (gate_result);

-- ---------------------------------------------------------------------
-- [STEP 5] PostgREST 스키마 캐시 갱신 (새 컬럼을 즉시 API 에 노출)
-- ---------------------------------------------------------------------
NOTIFY pgrst, 'reload schema';

-- ---------------------------------------------------------------------
-- [검증] 적용 후 확인용 (주석 해제해서 실행)
-- ---------------------------------------------------------------------
-- SELECT column_name, data_type, column_default FROM information_schema.columns
--  WHERE table_schema = 'public' AND table_name IN ('trades', 'bot_settings', 'ai_logs')
--    AND column_name IN ('entry_atr', 'initial_stop', 'position_id', 'crypto_live_enabled', 'crypto_virtual_enabled',
--                        'kr_live_enabled', 'kr_virtual_enabled', 'us_live_enabled', 'us_virtual_enabled',
--                        'live_crypto_max_order_krw', 'live_crypto_max_exposure_krw',
--                        'decision', 'gate_result', 'trade_id', 'final_score', 'exit_profile');
-- SELECT count(*) FILTER (WHERE position_id IS NULL) AS missing_position_id FROM public.trades;   -- 0 이어야 함
-- UPDATE public.bot_settings SET live_crypto_max_order_krw = 200000000 WHERE id = 1;          -- CHECK 위반으로 실패해야 함
-- SELECT * FROM public.bot_settings_audit ORDER BY id DESC LIMIT 5;

-- ---------------------------------------------------------------------
-- [롤백] (필요 시, PD 확인 후) — 새 컬럼은 남겨 두고 쓰기 권한·트리거만 회수하는 최소 롤백
-- ---------------------------------------------------------------------
-- REVOKE UPDATE (crypto_live_enabled, crypto_virtual_enabled, kr_live_enabled, kr_virtual_enabled,
--                us_live_enabled, us_virtual_enabled, live_crypto_max_order_krw, live_crypto_max_exposure_krw)
--     ON public.bot_settings FROM authenticated;
-- DROP TRIGGER IF EXISTS bot_settings_audit_trg ON public.bot_settings;
