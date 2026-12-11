-- JOB-QA-02: 자동 추천을 끄면 대기 중이던 자동 실행을 '취소'로 남긴다(실패와 구분, 다시 시도 대상 아님). SQLite는 CHECK를 바꾸려면 표를 다시 만든다.
-- rec_runs를 참조하는 표는 없다(rec_results.first_run/last_run은 참조 제약 없는 글자).
CREATE TABLE rec_runs_new (
  id TEXT PRIMARY KEY,
  roll_id TEXT NOT NULL REFERENCES rolls(id) ON DELETE CASCADE,
  trigger TEXT NOT NULL,                -- manual / auto / retry
  status TEXT NOT NULL CHECK(status IN ('queued','running','done','failed','cancelled')),
  summary TEXT NOT NULL DEFAULT '{}',
  error TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
INSERT INTO rec_runs_new SELECT id, roll_id, trigger, status, summary, error, created_at, started_at, finished_at FROM rec_runs;
DROP TABLE rec_runs;
ALTER TABLE rec_runs_new RENAME TO rec_runs;
CREATE INDEX ix_rec_runs_roll ON rec_runs(roll_id, created_at);
