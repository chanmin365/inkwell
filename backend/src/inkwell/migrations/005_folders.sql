-- 2026-12-07: 폴더를 자료 한 건으로 보관(폴더 카드). 안의 파일은 독립 자료가 아니라 폴더의 항목이다.
CREATE TABLE folder_entries (
  folder_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,  -- kind='folder' 문서
  path TEXT NOT NULL,                       -- 폴더 안 상대 경로(루트 폴더 이름 제외): 수업/1주차.pdf
  parent TEXT NOT NULL,                     -- 들어 있는 하위 폴더 경로(맨 위는 '')
  name TEXT NOT NULL,                       -- 파일 이름
  blob_id TEXT NOT NULL REFERENCES blobs(id),
  size INTEGER NOT NULL,
  mime TEXT NOT NULL,
  last_modified TEXT,
  source_document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,  -- 예전에 낱개 자료로 들어온 것을 묶은 경우 그 자료(메모 보존)
  added_at TEXT NOT NULL,
  PRIMARY KEY (folder_id, path)
);
CREATE INDEX ix_folder_entries_dir ON folder_entries(folder_id, parent, name);
CREATE INDEX ix_folder_entries_blob ON folder_entries(blob_id);
