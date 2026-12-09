-- =====================================================================
-- AutoQuant 2.0  v7: 보안(RLS) + 긴급 매도 RPC + 주간 브리핑 테이블
-- =====================================================================
-- ⚠️ 적용 전 필수 확인 (순서 중요)
--   1) EC2 의 SUPABASE_KEY 가 service_role 키인지 확인한다.
--      anon 키라면 RLS 활성화 순간 봇의 모든 DB 쓰기가 거부된다.
--      (봇은 DB 실패 시 이제 emergency_halt 로 매매를 정지하지만, 그 상태로 운영할 수는 없다.)
--   2) Supabase Auth 에 PD 계정을 만들고(Authentication > Users > Add user, 회원가입 비활성화 권장)
--      아래 [STEP 0] 의 dashboard_admins 에 해당 user id(uuid)를 넣는다.
--   3) 새 대시보드 빌드(로그인 + request_panic_sell RPC 사용)를 Vercel 에 배포한다.
--   4) SQL Editor 에서 이 파일을 실행한다. (재실행해도 안전하도록 IF NOT EXISTS / DROP POLICY IF EXISTS 사용)
--
-- 결과 권한
--   anon           : 읽기(SELECT) 전용  - 대시보드 비로그인 조회, 피루 autoquant_brief 플러그인
--   authenticated  : 읽기 + (관리자만) bot_settings.global_pause / paused_tickers 수정 + request_panic_sell 호출
--   service_role   : 전체 (RLS 우회) - EC2 봇
-- =====================================================================

BEGIN;

-- ---------------------------------------------------------------------
-- [STEP 0] 대시보드 관리자 목록 (PD 계정)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.dashboard_admins (
    user_id    UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    note       TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- 예) INSERT INTO public.dashboard_admins (user_id, note) VALUES ('<PD auth.users.id>', 'PD') ON CONFLICT DO NOTHING;

CREATE OR REPLACE FUNCTION public.is_dashboard_admin()
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT EXISTS (SELECT 1 FROM public.dashboard_admins WHERE user_id = auth.uid());
$$;
REVOKE ALL ON FUNCTION public.is_dashboard_admin() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.is_dashboard_admin() TO authenticated;

-- ---------------------------------------------------------------------
-- [STEP 1] 봇이 사용하는 컬럼 보강 (하위 호환: 이미 있으면 무시)
-- ---------------------------------------------------------------------
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now();
ALTER TABLE public.bot_settings ADD COLUMN IF NOT EXISTS last_error TEXT;
ALTER TABLE public.trades       ADD COLUMN IF NOT EXISTS sell_requested_at TIMESTAMPTZ;
ALTER TABLE public.trades       ADD COLUMN IF NOT EXISTS sell_requested_by UUID;

-- ---------------------------------------------------------------------
-- [STEP 2] 주간 브리핑 테이블 (bots/weekly_briefing.py 가 service_role 로 INSERT)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.weekly_briefings (
    id           BIGSERIAL PRIMARY KEY,
    week_key     TEXT NOT NULL UNIQUE,          -- 예: '2026-W50' (KST ISO 주차)
    period_start TIMESTAMPTZ NOT NULL,
    period_end   TIMESTAMPTZ NOT NULL,
    fx_usd_krw   NUMERIC,
    stats        JSONB NOT NULL,                -- 청산 손익·승률·PF·시장별·청산 목록
    positions    JSONB NOT NULL,                -- 보유 포지션 미실현 손익
    regime       JSONB,                         -- BTC / KR / US 레짐 배율
    message      TEXT,                          -- 텔레그램 발송 본문(HTML)
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS weekly_briefings_period_end_idx ON public.weekly_briefings (period_end DESC);

-- ---------------------------------------------------------------------
-- [STEP 3] 긴급 매도 요청 RPC
--   대시보드는 trades 를 직접 수정하지 않고 이 함수만 호출한다.
--   함수는 status 를 'active' → 'pending_sell' 로만 바꾼다. 실제 시장가 매도와 'sold' 전환은 EC2 bot_monitor 가 한다.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.request_panic_sell(p_trade_id public.trades.id%TYPE)
RETURNS TABLE (id public.trades.id%TYPE, ticker TEXT, status TEXT)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
#variable_conflict use_column
BEGIN
    IF NOT public.is_dashboard_admin() THEN
        RAISE EXCEPTION '권한 없음: 대시보드 관리자 계정으로 로그인해야 합니다.' USING ERRCODE = '42501';
    END IF;

    RETURN QUERY
    UPDATE public.trades t
       SET status = 'pending_sell',
           sell_requested_at = now(),
           sell_requested_by = auth.uid()
     WHERE t.id = p_trade_id
       AND t.status = 'active'
    RETURNING t.id, t.ticker::TEXT, t.status::TEXT;

    IF NOT FOUND THEN
        RAISE EXCEPTION '활성(active) 상태의 거래가 아닙니다: %', p_trade_id USING ERRCODE = 'P0002';
    END IF;
END;
$$;
-- (인자 타입은 trades.id 실제 타입으로 고정되므로 이름만으로 지정)
REVOKE ALL ON FUNCTION public.request_panic_sell FROM PUBLIC;
REVOKE ALL ON FUNCTION public.request_panic_sell FROM anon;
GRANT EXECUTE ON FUNCTION public.request_panic_sell TO authenticated;

-- ---------------------------------------------------------------------
-- [STEP 4] 테이블 권한 (GRANT) - RLS 와 별개로 anon/authenticated 의 쓰기 권한 자체를 회수
-- ---------------------------------------------------------------------
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.trades, public.ai_logs, public.bot_settings,
    public.backtest_results, public.training_logs, public.weekly_briefings, public.dashboard_admins
    FROM anon, authenticated;

GRANT SELECT ON public.trades, public.ai_logs, public.bot_settings,
    public.backtest_results, public.training_logs, public.weekly_briefings
    TO anon, authenticated;

-- 관리자 일시정지 토글: 두 컬럼만 UPDATE 허용 (행 조건은 아래 RLS 정책)
GRANT UPDATE (global_pause, paused_tickers, updated_at) ON public.bot_settings TO authenticated;

-- 관리자 목록은 아무에게도 노출하지 않음 (SQL Editor / service_role 만)
REVOKE ALL ON public.dashboard_admins FROM anon, authenticated;

-- ---------------------------------------------------------------------
-- [STEP 5] RLS 활성화 + 정책
-- ---------------------------------------------------------------------
ALTER TABLE public.trades            ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_logs           ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bot_settings      ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.backtest_results  ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.training_logs     ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.weekly_briefings  ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.dashboard_admins  ENABLE ROW LEVEL SECURITY;   -- 정책 없음 = anon/authenticated 접근 불가

-- 읽기 정책 (anon + authenticated)
DROP POLICY IF EXISTS "read_all_trades"           ON public.trades;
DROP POLICY IF EXISTS "read_all_ai_logs"          ON public.ai_logs;
DROP POLICY IF EXISTS "read_all_bot_settings"     ON public.bot_settings;
DROP POLICY IF EXISTS "read_all_backtest_results" ON public.backtest_results;
DROP POLICY IF EXISTS "read_all_training_logs"    ON public.training_logs;
DROP POLICY IF EXISTS "read_all_weekly_briefings" ON public.weekly_briefings;

CREATE POLICY "read_all_trades"           ON public.trades           FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY "read_all_ai_logs"          ON public.ai_logs          FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY "read_all_bot_settings"     ON public.bot_settings     FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY "read_all_backtest_results" ON public.backtest_results FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY "read_all_training_logs"    ON public.training_logs    FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY "read_all_weekly_briefings" ON public.weekly_briefings FOR SELECT TO anon, authenticated USING (true);

-- 관리자만 bot_settings 수정 (컬럼은 STEP 4 GRANT 로 global_pause / paused_tickers / updated_at 만)
DROP POLICY IF EXISTS "admin_update_bot_settings" ON public.bot_settings;
CREATE POLICY "admin_update_bot_settings" ON public.bot_settings
    FOR UPDATE TO authenticated
    USING (public.is_dashboard_admin())
    WITH CHECK (public.is_dashboard_admin());

-- trades 쓰기 정책은 만들지 않는다: 대시보드는 request_panic_sell RPC(SECURITY DEFINER)로만 상태를 바꾼다.
-- service_role 은 RLS 를 우회하므로 EC2 봇은 영향 없음.

COMMIT;

-- =====================================================================
-- 적용 후 검증 (SQL Editor)
--   SELECT relname, relrowsecurity FROM pg_class
--    WHERE relname IN ('trades','ai_logs','bot_settings','backtest_results','training_logs','weekly_briefings','dashboard_admins');
--   SELECT * FROM pg_policies WHERE schemaname = 'public' ORDER BY tablename;
-- anon 키로 쓰기 거부 확인 (로컬 터미널, 키는 환경변수로만):
--   curl -X PATCH "$URL/rest/v1/bot_settings?id=eq.1" -H "apikey: $ANON" -H "Authorization: Bearer $ANON" \
--        -H "Content-Type: application/json" -d '{"global_pause": true}'   → 401/403 또는 0행 변경이어야 함
--
-- 되돌리기 (긴급 시)
--   ALTER TABLE public.trades DISABLE ROW LEVEL SECURITY;  (다른 테이블도 동일)
--   GRANT INSERT, UPDATE, DELETE ON public.trades, public.bot_settings TO anon;  -- 구 대시보드 동작 복구용, 임시로만
-- =====================================================================
