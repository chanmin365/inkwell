-- 2026-12-09 ChatGPT 구독 연동: 실행을 시작할 때 고른 AI 방식·모델을 그 실행에 고정, 클라우드 오류 종류
ALTER TABLE request_runs ADD COLUMN ai_provider TEXT;  -- local / chatgpt (NULL = 예전 실행 = local)
ALTER TABLE request_runs ADD COLUMN ai_model TEXT;
ALTER TABLE request_runs ADD COLUMN ai_error TEXT;     -- {"kind","message","detail","retryable"}
