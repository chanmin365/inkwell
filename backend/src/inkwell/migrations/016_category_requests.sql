-- 2026-12-10 CAT22-01: 자료(버전)별 현재 분류 요청. ‘이 자료만 다시 분류’·‘모든 자료 다시 분류’를 접수할 때마다 새 id로 바꾼다.
-- 모델 호출은 시작할 때의 요청 id를 기억하고, 결과를 쓰는 트랜잭션에서 id가 그대로인지 확인한다.
-- 그 사이 새 요청이 접수됐으면 늦게 도착한 응답(성공·실패·연결 오류)은 버린다(새 요청의 판단·실패 횟수·후속 작업을 바꾸지 않음).
-- 행이 있으면 입력 지문이 같아도 모델에 다시 묻는다. 요청이 성공하거나 재시도 한도로 끝나면 행을 지운다.
CREATE TABLE category_requests (
  version_id TEXT PRIMARY KEY REFERENCES versions(id) ON DELETE CASCADE,
  request_id TEXT NOT NULL,
  created_at TEXT NOT NULL
);
