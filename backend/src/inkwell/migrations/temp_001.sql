-- 임시 영역(temp 볼륨, 백업 제외): 캡처 검색 입력과 공고 분석 세션. TTL 1시간(R08, R12).
CREATE TABLE query_inputs (
  id TEXT PRIMARY KEY,
  purpose TEXT NOT NULL,          -- search
  kind TEXT NOT NULL,             -- image / table / text / file
  file_name TEXT,
  mime TEXT,
  temp_path TEXT,
  sha256 TEXT,
  text TEXT,                      -- 붙여넣은 문장·표 또는 OCR 결과
  ocr TEXT,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  closed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE posting_sessions (
  id TEXT PRIMARY KEY,
  request_key TEXT NOT NULL UNIQUE,
  text TEXT NOT NULL,             -- 붙여넣은 공고 원문(저장 대상은 항상 이 원문)
  text_sha256 TEXT NOT NULL,
  status TEXT NOT NULL,           -- processing / partial / complete / needs_input / failed
  requirements TEXT,              -- req·pref·role과 추출 근거(JSON), 사용자 수정 반영
  user_edited INTEGER NOT NULL DEFAULT 0,
  evaluations TEXT,               -- 파일별 평가(고정 version_id, 점수 분해, 근거)
  coverage TEXT,
  model TEXT,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  closed INTEGER NOT NULL DEFAULT 0
);
