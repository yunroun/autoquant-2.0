-- ai_logs 테이블 생성 (decision, reasoning 컬럼 포함)
-- Supabase SQL Editor에서 실행: https://supabase.com/dashboard/project/pvoloirmemhmngzavvwf/sql/new

CREATE TABLE IF NOT EXISTS ai_logs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    timestamp TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()),
    ticker TEXT NOT NULL,
    message TEXT,
    reasoning TEXT,
    decision TEXT DEFAULT 'AI_ANALYSIS',
    score INTEGER
);

-- Realtime 활성화
ALTER PUBLICATION supabase_realtime ADD TABLE ai_logs;
