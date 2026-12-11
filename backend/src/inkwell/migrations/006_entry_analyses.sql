-- 2026-12-07 폴더 안 이력서·포트폴리오 후보 파일 분석 캐시(원본 Blob별). 낱개 자료(documents)를 만들지 않는다.
CREATE TABLE entry_analyses (
  blob_id TEXT PRIMARY KEY REFERENCES blobs(id) ON DELETE CASCADE,
  status TEXT NOT NULL,          -- queued / done / failed
  segments TEXT,                 -- [{id,text,label,loc}]
  profile TEXT,                  -- 기술·역할·본인 참여(로컬 AI, 근거 구간 id)
  reason TEXT,
  updated_at TEXT NOT NULL
);
