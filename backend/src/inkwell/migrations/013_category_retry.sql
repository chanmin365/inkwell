-- 2026-12-10 재분류 실패 보존: 다시 판단하다 실패하면 마지막 성공 판단(이유·근거·자동 소속)은 그대로 두고 이번 실패만 기록한다.
ALTER TABLE category_decisions ADD COLUMN retry_error TEXT;  -- 이번 다시 판단의 실패 사유(성공하면 NULL)
