-- 2026-12-10 고정 카테고리 7개 + 미분류. 자동 분류는 이 7개 중 하나 또는 미분류(roll_unsorted)만 쓴다(세부 주제 통을 새로 만들지 않음).
-- 카테고리는 kind='category' 통(고정 id·이름·색). 사용자 목적별 모음은 kind='purpose'(내 모음), 예전 자동 주제 통은 kind='topic'(전환 전까지만).
CREATE TABLE category_decisions (
  version_id TEXT PRIMARY KEY REFERENCES versions(id) ON DELETE CASCADE,
  category TEXT NOT NULL,          -- school/work/dev/career/life/finance/reference 또는 unsorted
  status TEXT NOT NULL,            -- decided(근거 있음) / unsorted(근거 부족) / failed(판단 실패 · 재시도)
  reason TEXT,                     -- 선택 이유(모델이 쓴 한 문장, 서버 검증 후)
  evidence TEXT,                   -- [{segment_id, quote, label}] 본문 근거
  basis TEXT,                      -- 판단에 쓴 요약·태그 지문(바뀌면 다시 판단)
  model TEXT,
  decided_at TEXT NOT NULL
);
INSERT OR IGNORE INTO topic_colors(key, color, created_at) VALUES
  ('cat:school', 3, '2026-12-10T00:00:00+00:00'), ('cat:work', 1, '2026-12-10T00:00:00+00:00'), ('cat:dev', 2, '2026-12-10T00:00:00+00:00'),
  ('cat:career', 4, '2026-12-10T00:00:00+00:00'), ('cat:life', 6, '2026-12-10T00:00:00+00:00'), ('cat:finance', 0, '2026-12-10T00:00:00+00:00'),
  ('cat:reference', 7, '2026-12-10T00:00:00+00:00');
INSERT OR IGNORE INTO rolls(id, name, norm_name, kind, user_named, reason, color_key, created_at) VALUES
  ('cat_school', '학업·학교', '학업학교', 'category', 1, '수업·과제·시험·학교 행정에 쓰는 자료', 'cat:school', '2026-12-10T00:00:01+00:00'),
  ('cat_work', '업무·프로젝트', '업무프로젝트', 'category', 1, '특정 일이나 프로젝트를 기획·제작·운영하는 자료', 'cat:work', '2026-12-10T00:00:02+00:00'),
  ('cat_dev', '개발·기술', '개발기술', 'category', 1, '여러 작업에서 다시 참고할 기술 지식', 'cat:dev', '2026-12-10T00:00:03+00:00'),
  ('cat_career', '취업·커리어', '취업커리어', 'category', 1, '지원과 경력 관리에 쓰는 자료', 'cat:career', '2026-12-10T00:00:04+00:00'),
  ('cat_life', '생활·취미', '생활취미', 'category', 1, '일상이나 취미에서 직접 쓰는 자료', 'cat:life', '2026-12-10T00:00:05+00:00'),
  ('cat_finance', '금융·행정', '금융행정', 'category', 1, '결제·정산·계약·행정처리가 주목적인 자료', 'cat:finance', '2026-12-10T00:00:06+00:00'),
  ('cat_reference', '레퍼런스·아이디어', '레퍼런스아이디어', 'category', 1, '참고하거나 아이디어를 얻으려고 모은 자료', 'cat:reference', '2026-12-10T00:00:07+00:00');
