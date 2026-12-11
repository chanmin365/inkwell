-- 2026-12-08: 수정본 후보의 결정 결과(재전송 시 같은 결과 반환)·출처, 이전 버전만 휴지통(보관용 문서)
ALTER TABLE version_candidates ADD COLUMN result TEXT;               -- 승인 결과(JSON). 같은 승인을 다시 보내면 이 값을 그대로 돌려준다
ALTER TABLE version_candidates ADD COLUMN source TEXT NOT NULL DEFAULT 'auto';  -- auto(내용·이름 단서) / user(‘수정본 추가’) / vendor(업체·문서번호)
ALTER TABLE documents ADD COLUMN version_of TEXT;                    -- 이전 버전만 휴지통으로 보낸 경우 원래 문서 id(복원하면 그 문서로 돌아감)
