-- 2026-12-08: 세부 태그가 겹치는 두 자료의 ‘같은 중심 내용’ 판단(모델)을 버전 쌍마다 저장. 다시 분류해도 같은 답을 쓴다.
CREATE TABLE topic_pairs (
  a_version TEXT NOT NULL,          -- 정렬한 버전 ID 쌍(작은 쪽)
  b_version TEXT NOT NULL,
  same INTEGER NOT NULL,            -- 1 = 같은 중심 내용
  name TEXT,                        -- 공통 주제 이름(same=1일 때)
  model TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (a_version, b_version)
);
