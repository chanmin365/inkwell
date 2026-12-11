-- v2.2: 메인 화면 사진 카드 위치(파일별). x·y는 화면 너비·높이에 대한 비율(0~1)이라 창 크기가 바뀌어도 같은 자리.
-- 자료를 영구 삭제하면 함께 지운다. 휴지통에 있는 동안에는 남겨 두어 되돌리면 같은 자리로 돌아온다.
CREATE TABLE card_positions (
  document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
  x REAL NOT NULL,
  y REAL NOT NULL,
  updated_at TEXT NOT NULL
);
