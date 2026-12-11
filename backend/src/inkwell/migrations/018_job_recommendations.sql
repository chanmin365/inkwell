-- 2026-12-10 내 프로젝트에 맞는 공고(R15). 공고 분석 세션(temp DB, 1시간)과 별개로 오래 두는 로컬 추천 목록.
-- rec_profiles: 프로젝트(내 모음)마다 희망 조건·출처·자동 갱신. rec_postings: 출처에서 읽은 공고(출처·외부 id로 한 건, 내용이 바뀌면 갱신).
-- rec_results: 프로젝트 × 공고 평가와 사용자 표시(저장·숨김). rec_runs: ‘지금 공고 찾기’·자동 갱신 실행 기록(실패하면 다시 시도).
CREATE TABLE rec_profiles (
  roll_id TEXT PRIMARY KEY REFERENCES rolls(id) ON DELETE CASCADE,
  conditions TEXT NOT NULL DEFAULT '{}',
  sources TEXT NOT NULL DEFAULT '[]',
  auto_refresh TEXT NOT NULL DEFAULT 'off' CHECK(auto_refresh IN ('off','daily','weekly')),
  next_run_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE rec_postings (
  id TEXT PRIMARY KEY,
  source TEXT NOT NULL,                 -- greenhouse:{board} / work24
  external_id TEXT NOT NULL,
  url TEXT,
  title TEXT NOT NULL,
  company TEXT,
  location TEXT,
  body TEXT NOT NULL DEFAULT '',
  content_hash TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'job' CHECK(kind IN ('job','talent_pool')),
  facts TEXT NOT NULL DEFAULT '{}',     -- 마감일·경력·원격 등 원문에서 읽은 조건
  requirements TEXT,                    -- 필수·우대·역할(근거 줄 포함)
  extraction TEXT,                      -- dict(사전 추출) / ai:{방식}
  extracted_hash TEXT,                  -- 요건을 뽑은 본문 지문(바뀌면 다시 추출)
  posted_at TEXT,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  gone INTEGER NOT NULL DEFAULT 0,      -- 마지막 수집에서 출처 목록에 없음(마감·내려감)
  UNIQUE(source, external_id)
);

CREATE TABLE rec_results (
  roll_id TEXT NOT NULL REFERENCES rolls(id) ON DELETE CASCADE,
  posting_id TEXT NOT NULL REFERENCES rec_postings(id) ON DELETE CASCADE,
  total TEXT NOT NULL,
  recommended INTEGER NOT NULL DEFAULT 0,
  detail TEXT NOT NULL DEFAULT '{}',    -- 맞은 요건과 내 작업 근거, 지원 조건 확인
  mark TEXT NOT NULL DEFAULT 'none' CHECK(mark IN ('none','saved','hidden')),
  first_run TEXT,
  last_run TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(roll_id, posting_id)
);

CREATE TABLE rec_runs (
  id TEXT PRIMARY KEY,
  roll_id TEXT NOT NULL REFERENCES rolls(id) ON DELETE CASCADE,
  trigger TEXT NOT NULL,                -- manual / auto / retry
  status TEXT NOT NULL CHECK(status IN ('queued','running','done','failed')),
  summary TEXT NOT NULL DEFAULT '{}',
  error TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX ix_rec_runs_roll ON rec_runs(roll_id, created_at);
