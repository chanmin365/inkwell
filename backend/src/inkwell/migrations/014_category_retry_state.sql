-- 2026-12-10 재분류 재시도 상태: 연결 대기(waiting) / 재시도 예정(retrying) / 재시도 종료(failed)를 구별하고 시도 횟수를 남긴다.
ALTER TABLE category_decisions ADD COLUMN retry_kind TEXT;                         -- NULL(정상) · waiting · retrying · failed
ALTER TABLE category_decisions ADD COLUMN retry_attempts INTEGER NOT NULL DEFAULT 0; -- 같은 입력(지문)으로 실패한 횟수(성공·개별 재시도 때 0)
