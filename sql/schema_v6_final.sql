-- 1. AI 봇의 상태(가동 중지 여부 등)와 설정을 저장할 테이블
CREATE TABLE IF NOT EXISTS bot_settings (
    id SERIAL PRIMARY KEY,
    global_pause BOOLEAN DEFAULT FALSE,
    paused_tickers JSONB DEFAULT '[]'::jsonb,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now())
);

-- 초기 설정값 1개만 미리 넣어둡니다.
INSERT INTO bot_settings (id, global_pause, paused_tickers)
VALUES (1, false, '[]'::jsonb)
ON CONFLICT (id) DO NOTHING;

-- 2. trades 테이블에 current_price 컬럼 추가 (수익률 실시간 모니터링용)
ALTER TABLE trades 
ADD COLUMN IF NOT EXISTS current_price NUMERIC DEFAULT 0;

-- 3. trades 테이블에 is_learned 컬럼 추가 (자가 학습용)
ALTER TABLE trades 
ADD COLUMN IF NOT EXISTS is_learned BOOLEAN DEFAULT FALSE;

-- 4. AI의 실시간 사고 과정 및 로그를 저장할 테이블
CREATE TABLE IF NOT EXISTS ai_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    ticker TEXT NOT NULL,
    message TEXT NOT NULL,
    score INTEGER
);

-- 5. trades 테이블에 상태 변경 제약조건 제거 (pending_sell 등 자유로운 상태값 사용을 위해)
ALTER TABLE trades 
DROP CONSTRAINT IF EXISTS trades_status_check;

-- 6. 실시간 통신을 위한 Supabase Realtime 기능 활성화
alter publication supabase_realtime add table bot_settings;
alter publication supabase_realtime add table ai_logs;
alter publication supabase_realtime add table trades;
