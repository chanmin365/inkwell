-- v2: 빠른 요약 단계·작업 우선순위·폴더 업로드 경로·분류 상태
ALTER TABLE jobs ADD COLUMN priority INTEGER NOT NULL DEFAULT 5;      -- 5 = 단계 기본 순서, -1 = 열람 중인 자료 우선
ALTER TABLE jobs ADD COLUMN started_at TEXT;                         -- 임대 시각(대기·처리 시간 측정)
ALTER TABLE captures ADD COLUMN source_path TEXT;                    -- 폴더 업로드의 원래 상대 경로(참고 정보)
ALTER TABLE version_profiles ADD COLUMN summary_scope TEXT;          -- partial(빠른 요약·일부 구간) / full
ALTER TABLE version_profiles ADD COLUMN summary_at TEXT;
ALTER TABLE version_profiles ADD COLUMN profiled INTEGER NOT NULL DEFAULT 1;  -- 0 = 요약만 있고 주제·참여 분석은 아직
UPDATE version_profiles SET summary_scope='full' WHERE summary IS NOT NULL;
