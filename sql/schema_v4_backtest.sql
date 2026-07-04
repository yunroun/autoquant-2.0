-- AI 백테스팅 및 딥러닝 시스템을 위한 스키마

CREATE TABLE IF NOT EXISTS backtest_results (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now(),
    market_type TEXT NOT NULL,          -- 'CRYPTO', 'KR', 'US'
    strategy_name TEXT NOT NULL,
    params JSONB NOT NULL,              -- 파라미터 조합
    total_return NUMERIC,               -- 총 수익률 (%)
    win_rate NUMERIC,                   -- 승률 (%)
    max_drawdown NUMERIC,               -- 최대 낙폭 (%)
    sharpe_ratio NUMERIC,               -- 샤프 비율
    total_trades INTEGER,               -- 총 매매 횟수
    is_best BOOLEAN DEFAULT FALSE       -- 현재 최고 성과 전략 여부
);

CREATE TABLE IF NOT EXISTS training_logs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now(),
    market_type TEXT NOT NULL,
    epoch INTEGER,
    train_loss NUMERIC,
    val_loss NUMERIC,
    val_accuracy NUMERIC,
    model_version TEXT
);

-- Realtime 허용
alter publication supabase_realtime add table backtest_results;
alter publication supabase_realtime add table training_logs;
