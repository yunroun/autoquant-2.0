-- 자가 학습 시스템 (Self-Learning AI) 도입을 위한 스키마 업데이트

-- 1. 기존 trades 테이블에 is_learned 컬럼 추가
-- 이 컬럼은 딥러닝 모델이 해당 매도 기록을 학습(파인튜닝)에 사용했는지를 나타냅니다.
ALTER TABLE trades 
ADD COLUMN IF NOT EXISTS is_learned BOOLEAN DEFAULT FALSE;

-- 2. 이미 과거에 매도된 내역들은 학습할 필요 없거나, 추후 일괄로 할 수 있도록 일단 FALSE로 둡니다.
-- (위 구문 실행 시 기존 데이터에도 모두 FALSE로 채워집니다.)
