-- 2026-12-08: 주제 색(같은 주제의 통은 같은 색, 한 번 정하면 유지)과 사용자가 직접 담은 폴더 항목 표시
ALTER TABLE rolls ADD COLUMN color_key TEXT;             -- 이 통의 주제 키(topic_colors.key). 처음 배정할 때 정하고 이름이 바뀌어도 유지
CREATE TABLE topic_colors (
  key TEXT PRIMARY KEY,           -- 주제 키(정규화한 이름 또는 사용자가 같은 주제로 지정한 통의 키)
  color INTEGER NOT NULL,         -- 팔레트 번호 0~7
  created_at TEXT NOT NULL
);
ALTER TABLE folder_entries ADD COLUMN by_user INTEGER NOT NULL DEFAULT 0;  -- ‘이동…’·‘추가로 담기’로 사용자가 직접 연결한 자료
