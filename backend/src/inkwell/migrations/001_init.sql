-- INKWELL 영구 스키마 v1 (SRS §2 논리 스키마의 SQLite 구현)
-- 시간은 ISO-8601 UTC 문자열(시간대 포함)로 저장하고 화면에서 사용자 시간대로 표시한다.

CREATE TABLE blobs (
  id TEXT PRIMARY KEY,
  sha256 TEXT NOT NULL UNIQUE,              -- 같은 바이트는 Blob 하나
  size INTEGER NOT NULL,
  mime TEXT NOT NULL,
  storage_key TEXT NOT NULL,                -- 내용 해시 주소
  created_at TEXT NOT NULL
);

CREATE TABLE documents (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  kind TEXT NOT NULL,                       -- file / memo / text / url
  current_version_id TEXT,
  visibility TEXT NOT NULL DEFAULT 'active',-- active / trash
  revision INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  trashed_at TEXT,
  title_override TEXT,                      -- 사용자 제목 교정
  summary_override TEXT
);
CREATE INDEX ix_documents_vis ON documents(visibility);

CREATE TABLE versions (
  id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  blob_id TEXT REFERENCES blobs(id),
  source_id TEXT,                           -- 정규화 URL, 드라이브 파일 ID 등 안정 소스 ID
  predecessor_id TEXT,
  issued_at TEXT,
  effective_at TEXT,
  order_basis TEXT,                         -- explicit / user / capture_order
  created_at TEXT NOT NULL,
  ext TEXT,
  mime TEXT,
  original_name TEXT,
  format TEXT,                              -- pdf / docx / pptx / xlsx / csv / hwp / hwpx / image / text / md / code / url / subtitle / unknown
  text_status TEXT NOT NULL DEFAULT 'queued',
  ai_status TEXT NOT NULL DEFAULT 'queued',
  coverage TEXT,                            -- 부분 추출 범위·사유(JSON)
  body_text TEXT,                           -- 메모·텍스트 원문(자유 메모 버전 본문)
  index_generation INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX ix_versions_doc ON versions(document_id);

CREATE TABLE captures (
  id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  document_id TEXT NOT NULL,
  captured_at TEXT NOT NULL,
  channel TEXT NOT NULL,                    -- drop / clipboard / kakao / browser / url / text / camera / promote
  original_name TEXT,
  url TEXT,
  canonical_url TEXT,
  sender TEXT,
  note TEXT,
  client_request_id TEXT NOT NULL,
  item_key TEXT NOT NULL,
  item_fingerprint TEXT NOT NULL,
  UNIQUE(client_request_id, item_key)       -- 동일 요청의 재전송 = 같은 Capture
);
CREATE INDEX ix_captures_doc ON captures(document_id);

CREATE TABLE segments (
  id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  stable_key TEXT NOT NULL,
  kind TEXT NOT NULL,                       -- para / heading / row / cell / page / slide / line / block / ocr / cue / meta
  ordinal INTEGER NOT NULL,
  raw_text TEXT NOT NULL,
  norm_text TEXT NOT NULL,
  compact_text TEXT NOT NULL,               -- 정확 검색(띄어쓰기·천 단위 쉼표 흡수)
  parent_context TEXT,
  locator TEXT NOT NULL,                    -- JSON
  cells TEXT,                               -- 표 행: 헤더·셀 좌표·원시값·표시값(JSON)
  generation INTEGER NOT NULL DEFAULT 0,
  UNIQUE(version_id, generation, stable_key)
);
CREATE INDEX ix_segments_ver ON segments(version_id, generation);

CREATE TABLE seg_vectors (
  segment_id TEXT PRIMARY KEY REFERENCES segments(id) ON DELETE CASCADE,
  model TEXT NOT NULL,
  dim INTEGER NOT NULL,
  vec BLOB NOT NULL
);

CREATE TABLE image_features (
  id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  locator TEXT NOT NULL,
  dhash TEXT NOT NULL,
  hist BLOB NOT NULL,
  colors TEXT NOT NULL,                     -- 대표 색 이름(JSON)
  has_text INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX ix_imgfeat_ver ON image_features(version_id);

CREATE TABLE version_profiles (           -- 로컬 AI 요약·태그·참여·기술(버전별, 원문 근거 포함)
  version_id TEXT PRIMARY KEY REFERENCES versions(id) ON DELETE CASCADE,
  title TEXT,
  summary TEXT,
  summary_evidence TEXT,                    -- JSON segment id 목록
  topics TEXT NOT NULL DEFAULT '[]',
  tags TEXT NOT NULL DEFAULT '[]',
  ownership TEXT,
  ownership_segment_id TEXT,
  ownership_quote TEXT,
  skills TEXT NOT NULL DEFAULT '[]',
  roles TEXT NOT NULL DEFAULT '[]',
  entity TEXT,
  entity_segment_id TEXT,
  model TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE annotations (                -- 원본에 단 메모: 작성한 버전에 고정
  id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  segment_id TEXT,
  locator TEXT,
  quote TEXT,
  body TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE annotation_history (
  annotation_id TEXT NOT NULL REFERENCES annotations(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL,
  body TEXT NOT NULL,
  at TEXT NOT NULL,
  PRIMARY KEY(annotation_id, revision)
);

CREATE TABLE overrides (                  -- OCR·요약·태그·제목 교정(원문과 분리)
  id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  target TEXT NOT NULL,                     -- segment / summary / tags / title
  stable_key TEXT,
  original TEXT,
  value TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1,
  history TEXT NOT NULL DEFAULT '[]',
  needs_relocation INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL,
  UNIQUE(version_id, target, stable_key)
);

CREATE TABLE aliases (                    -- 사용자가 고른 자료에만 붙는 개인 검색어
  id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  term TEXT NOT NULL,
  compact_term TEXT NOT NULL,
  created_at TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE facets (
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  facet TEXT NOT NULL,                      -- type / tag / color / project / entity
  value TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'parser',    -- parser / ai / user
  PRIMARY KEY(document_id, facet, value)
);

CREATE TABLE rolls (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  norm_name TEXT NOT NULL,
  kind TEXT NOT NULL,                       -- topic / purpose / system
  user_named INTEGER NOT NULL DEFAULT 0,
  reason TEXT,
  keywords TEXT NOT NULL DEFAULT '[]',
  example TEXT,                             -- 근거 예시(JSON Evidence)
  revision INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  deleted_at TEXT,
  created_by_run_id TEXT,
  edited_since_create INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE memberships (
  id TEXT PRIMARY KEY,
  roll_id TEXT NOT NULL REFERENCES rolls(id) ON DELETE CASCADE,
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  state TEXT NOT NULL CHECK(state IN ('auto','confirmed','excluded')),
  origin TEXT NOT NULL CHECK(origin IN ('classifier','user','request')),
  origin_run_id TEXT,
  revision INTEGER NOT NULL DEFAULT 1,
  reason TEXT,                              -- 포함 사유·근거(JSON)
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(roll_id, document_id)              -- (통, 문서) 쌍은 한 건
);
CREATE INDEX ix_mem_doc ON memberships(document_id);

CREATE TABLE relations (
  id TEXT PRIMARY KEY,
  source_version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  target_version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  relation_type TEXT NOT NULL,
  origin TEXT NOT NULL,                     -- explicit / inferred / user
  review_state TEXT NOT NULL DEFAULT 'suggested', -- suggested / confirmed / hidden
  source_evidence TEXT NOT NULL,
  target_evidence TEXT NOT NULL,
  fingerprint TEXT NOT NULL UNIQUE,         -- 같은 근거로 숨긴 관계를 부활시키지 않기 위한 키
  history TEXT NOT NULL DEFAULT '[]',
  revision INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);

CREATE TABLE version_candidates (
  id TEXT PRIMARY KEY,
  new_version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  old_document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  clues TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',    -- pending / accepted / separated / deferred
  created_at TEXT NOT NULL,
  decided_at TEXT,
  UNIQUE(new_version_id, old_document_id)
);

CREATE TABLE jobs (
  id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  stage TEXT NOT NULL,                      -- extract / index / embed / visual / profile / classify / relations / url
  fingerprint TEXT NOT NULL,
  status TEXT NOT NULL,                     -- queued/running/partial/succeeded/needs_input/paused/retryable_error/unsupported
  attempts INTEGER NOT NULL DEFAULT 0,
  lease_until TEXT,
  error_code TEXT,
  detail TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(version_id, stage, fingerprint)    -- 같은 단계·입력 지문은 중복 효과 없이 재시도
);
CREATE INDEX ix_jobs_status ON jobs(status, stage);

CREATE TABLE participations (            -- 사용자 참여 확인(버전별, 새 버전에 승계하지 않음)
  version_id TEXT PRIMARY KEY REFERENCES versions(id) ON DELETE CASCADE,
  confirmed INTEGER NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  segment_id TEXT,
  quote TEXT NOT NULL DEFAULT '',
  revoked INTEGER NOT NULL DEFAULT 0,
  revision INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL
);

CREATE TABLE settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE saved_requests (
  id TEXT PRIMARY KEY,
  current_revision INTEGER NOT NULL,
  bound_roll_id TEXT,
  deleted INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE saved_request_revisions (    -- 바꿀 수 없는 revision 행
  saved_request_id TEXT NOT NULL REFERENCES saved_requests(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL,
  name TEXT NOT NULL,
  text TEXT NOT NULL,
  conditions TEXT NOT NULL,                 -- RequestIntent JSON(공고·결과·점수는 넣지 않음)
  default_roll_id TEXT,
  needs_posting INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  PRIMARY KEY(saved_request_id, revision)
);

CREATE TABLE request_runs (
  id TEXT PRIMARY KEY,
  request_key TEXT NOT NULL UNIQUE,
  text TEXT,
  saved_request_id TEXT,
  saved_request_revision INTEGER,
  intent TEXT,
  conditions TEXT,                          -- 고정 조건 스냅샷(JSON)
  posting_session_id TEXT,
  threshold INTEGER,
  source_run_id TEXT,
  candidate_snapshot TEXT,                  -- 결과에서 고른 모으기의 (document_id, version_id) 전체
  target_roll_id TEXT,
  status TEXT NOT NULL,
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  needs TEXT,
  result TEXT,
  created_roll_id TEXT,
  undo TEXT,
  error TEXT,
  lease_until TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE run_changes (
  run_id TEXT NOT NULL REFERENCES request_runs(id) ON DELETE CASCADE,
  membership_id TEXT NOT NULL,
  roll_id TEXT NOT NULL,
  document_id TEXT NOT NULL,
  created_revision INTEGER NOT NULL,
  PRIMARY KEY(run_id, membership_id)
);

-- 불변식(§9.4): 요청 실행이 만드는 소속은 연결된 실행이 running일 때만 삽입할 수 있다.
CREATE TRIGGER trg_membership_run_running
BEFORE INSERT ON memberships
WHEN NEW.origin = 'request'
BEGIN
  SELECT RAISE(ABORT, 'run_not_running')
  WHERE COALESCE((SELECT status FROM request_runs WHERE id = NEW.origin_run_id), '') <> 'running'
     OR COALESCE((SELECT cancel_requested FROM request_runs WHERE id = NEW.origin_run_id), 1) <> 0;
END;

CREATE TABLE ai_state (
  id INTEGER PRIMARY KEY CHECK(id = 1),
  paused INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'not_ready', -- not_ready / ready / paused / failed
  detail TEXT,
  checked_at TEXT
);
INSERT INTO ai_state(id, paused, status) VALUES (1, 0, 'not_ready');

INSERT INTO settings(key, value) VALUES ('recommend_threshold', '50');
INSERT INTO rolls(id, name, norm_name, kind, reason, created_at) VALUES ('roll_unsorted', '미분류', '미분류', 'system', '자동·확정 소속이 없는 자료와 처리 대기 자료', '2026-01-01T00:00:00+00:00');
