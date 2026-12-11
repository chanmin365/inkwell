-- 2026-12-10 자동 추천(R15): 내 작업 근거가 있는 모음·주제 통을 프로젝트로 자동 등록. 사용자가 직접 고친 조건(manual)은 자동 동기화가 덮지 않는다.
ALTER TABLE rec_profiles ADD COLUMN origin TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual','auto'));
