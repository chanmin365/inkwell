-- v2.1: 긴 문서 분석을 묶음 하나씩 나눠 실행(묶음 사이에 다른 자료의 빠른 요약이 끼어들 수 있게)
CREATE TABLE profile_parts (
  job_id TEXT NOT NULL,            -- 분석 작업 하나(다시 분류하면 새 작업이라 처음부터 다시 분석)
  idx INTEGER NOT NULL,            -- plan_chunks 묶음 순번
  part TEXT,                       -- 모델 분석 결과(JSON). NULL = 3번 실패해 건너뜀(coverage에 표시)
  created_at TEXT NOT NULL,
  PRIMARY KEY (job_id, idx)
);
