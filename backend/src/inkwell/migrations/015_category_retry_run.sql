-- 2026-12-10 CAT21-01: 재시도 실행 식별자. 다시 분류 요청(또는 열린 실행이 없을 때의 첫 실패)마다 새 실행을 열고,
-- 재시도 작업 지문을 실행마다 다르게 만들어(cat-retry:{run}:{n}) 예전 실행의 끝난 작업과 충돌해 예약이 빠지지 않게 한다.
ALTER TABLE category_decisions ADD COLUMN retry_run TEXT;
