-- 2026-12-09 ChatGPT 구독 연동: 공고 분석의 AI 방식·모델 고정, 오류 종류, 시도 번호(늦게 온 응답 폐기용)
ALTER TABLE posting_sessions ADD COLUMN ai_provider TEXT;
ALTER TABLE posting_sessions ADD COLUMN ai_model TEXT;
ALTER TABLE posting_sessions ADD COLUMN ai_error TEXT;
ALTER TABLE posting_sessions ADD COLUMN ai_attempt INTEGER NOT NULL DEFAULT 0;
