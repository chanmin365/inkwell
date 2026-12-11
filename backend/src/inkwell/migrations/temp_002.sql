-- 2026-12-07 공고 링크·이미지 공고: 입력 출처, 가져오기 상태, 근거 구간, 공고 이미지 사본(임시), 폴더 추천 범위
ALTER TABLE posting_sessions ADD COLUMN source TEXT;    -- {"kind":"url|text|file","url":...}
ALTER TABLE posting_sessions ADD COLUMN fetch TEXT;     -- 가져오기 진행·결과({stage,status:ok|partial|failed,notes,stats,title})
ALTER TABLE posting_sessions ADD COLUMN segments TEXT;  -- 공고 구간[{id,text,loc}] (근거 열기용)
ALTER TABLE posting_sessions ADD COLUMN scope TEXT;     -- 추천 범위로 고른 폴더 카드 id 목록
CREATE TABLE posting_assets (
  session_id TEXT NOT NULL,
  id TEXT NOT NULL,
  kind TEXT NOT NULL,           -- image(본문 이미지) / render(화면 캡처) / upload(첨부)
  url TEXT,
  mime TEXT,
  width INTEGER,
  height INTEGER,
  temp_path TEXT NOT NULL,
  PRIMARY KEY (session_id, id)
);
