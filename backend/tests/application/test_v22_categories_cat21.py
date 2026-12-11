"""2026-12-10 독립 재검수 CAT21-01~02. 임시 SQLite + 합성 자료 + 모의 모델(실제 구독 호출 없음)."""
from application.test_v16_categories import app, place, purpose_rule  # noqa: F401
from application.test_v20_categories_v18_followup import AiUnavailable
from application.test_v21_categories_cat20 import DUP, counting, invalid, vid
from inkwell.classification import placement

TITLE = "Java 추상클래스 개념 정리"
LIVE_CLASSIFY = "SELECT COUNT(*) FROM jobs WHERE version_id=? AND stage='classify' AND " + placement.LIVE


def state(app, did):
    d = place(app, did)["decision"]
    return d["retry_kind"], d["retry_attempts"], app.val(LIVE_CLASSIFY, vid(app, did))


def exhausted(app):
    """정상 분류 → 모델이 계속 검증 실패 → 전체 재분류의 최초 1 + 재시도 2 소진(failed)."""
    did = app.put_text(TITLE, key="J")["document_id"]
    app.settle()
    ok = place(app, did)
    assert ok["roll_id"] == "cat_dev"
    calls = counting(app, invalid)
    app.c.reclassify_all.execute()
    app.settle()
    for _ in range(4):
        app.clock.advance(seconds=31)
        app.settle()
    assert calls[TITLE] == placement.MAX_TRIES and state(app, did) == ("failed", 3, 0)
    return did, ok, calls


def run_request(app, did, calls, rounds=8):
    """‘이 자료만 다시 분류’(빠른 연속 클릭 2번) 뒤 31초씩 rounds번. 단계별 (호출 수, 상태, 시도 횟수, 실행 가능한 작업 수)."""
    calls.clear()
    first = app.c.reanalyze.execute(did, "category")
    second = app.c.reanalyze.execute(did, "category")  # 연속 클릭: 새 실행을 열지 않음
    assert "already" not in first and second.get("already")
    app.settle()
    log = [(calls[TITLE], *state(app, did))]
    for _ in range(rounds):
        app.clock.advance(seconds=31)
        app.settle()
        log.append((calls[TITLE], *state(app, did)))
    return log


def test_CAT21_01_같은_입력으로_소진한_뒤_개별_재시도도_실패하면_정확히_3회_뒤_종료(app, capsys):  # noqa: F811
    did, ok, calls = exhausted(app)
    log = run_request(app, did, calls)
    assert log[:3] == [(1, "retrying", 1, 1), (2, "retrying", 2, 1), (3, "failed", 3, 0)]
    assert log[-1] == (3, "failed", 3, 0)  # 31초×8 뒤에도 추가 호출·남은 작업 없음
    d = place(app, did)
    assert d["roll_id"] == "cat_dev" and d["decision"]["reason"] == ok["decision"]["reason"] and d["decision"]["evidence"] == ok["decision"]["evidence"]
    assert app.c.get_document.execute(did)["classify_state"] == "sorted"
    with capsys.disabled():
        print("\n[CAT21-01 같은 입력] (요청 호출 수, retry_kind, retry_attempts, 실행 가능한 classify 작업)", log)


def test_CAT21_01_요약이_바뀐_입력도_같은_실행에서_1_2_3으로_센다(app, capsys):  # noqa: F811
    did, ok, calls = exhausted(app)
    with app.c.deps.db.uow() as tx:  # 마지막 성공 뒤 입력 지문 변경
        tx.x("UPDATE version_profiles SET summary=summary || ' (요약 수정)' WHERE version_id=?", vid(app, did))
    log = run_request(app, did, calls)
    assert [x[2] for x in log[:3]] == [1, 2, 3] and log[-1] == (3, "failed", 3, 0)
    assert place(app, did)["roll_id"] == "cat_dev"
    with capsys.disabled():
        print("\n[CAT21-01 요약 변경] ", log)


def test_CAT21_01_두_번째_시도에서_성공하면_상태가_풀리고_남은_작업이_다시_부르지_않는다(app):  # noqa: F811
    did, ok, calls = exhausted(app)
    calls.clear()
    app.c.reanalyze.execute(did, "category")
    app.settle()
    assert state(app, did) == ("retrying", 1, 1)
    app.ai.categories = lambda doc: (calls.update([doc["title"]]), purpose_rule(doc))[1]
    for _ in range(6):
        app.clock.advance(seconds=31)
        app.settle()
    assert calls[TITLE] == 2 and state(app, did) == (None, 0, 0)
    d = place(app, did)["decision"]
    assert not d["retry_error"] and not d["refreshing"] and app.val(DUP) == 0


def test_CAT21_01_새_요청은_예전_실행의_재시도_작업을_거두고_관계없는_업로드는_부르지_않는다(app):  # noqa: F811
    did, ok, calls = exhausted(app)
    calls.clear()
    app.c.reanalyze.execute(did, "category")
    app.settle()  # 실행 A: 1회 실패, 재시도 작업 예약
    old = app.val("SELECT id FROM jobs WHERE version_id=? AND fingerprint LIKE 'cat-retry:%' AND " + placement.LIVE, vid(app, did))
    assert old
    app.c.reclassify_all.execute()  # 새 요청(실행 B): 예전 재시도 작업은 거둔다
    assert app.val("SELECT status FROM jobs WHERE id=?", old) == "succeeded" and "superseded" in app.val("SELECT detail FROM jobs WHERE id=?", old)
    for _ in range(8):
        app.clock.advance(seconds=31)
        app.settle()
    assert calls[TITLE] == 1 + placement.MAX_TRIES and state(app, did) == ("failed", 3, 0)  # A 1회 + B 3회, 그 뒤 없음
    calls.clear()
    app.put_text("몬스테라 물주기 기록", key="X")
    for _ in range(3):
        app.clock.advance(seconds=31)
        app.settle()
    assert calls[TITLE] == 0


def test_CAT21_02_처음_분류하는_자료도_연결_대기_이유가_보이고_복구되면_풀린다(app, capsys):  # noqa: F811
    def down(doc):
        raise AiUnavailable("인터넷 연결 끊김(모의)")
    app.ai.categories = down
    did = app.put_text("여행 일정 메모 제주", key="N")["document_id"]
    app.w.drain(50)
    doc = app.c.get_document.execute(did)
    dec = doc["category"]["decision"]
    assert dec["retry_kind"] == "waiting" and dec["retry_error"].startswith("연결 대기 · 모델에 연결할 수 없어요")
    assert dec["status"] == "failed" and not dec["reason"] and doc["category"]["roll_id"] is None  # 이전 판단 없음(유지할 것도 없음)
    assert doc["classify_state"] == "classifying"
    app.ai.categories = purpose_rule  # 연결 복구
    app.settle()
    doc2 = app.c.get_document.execute(did)
    d2 = doc2["category"]["decision"]
    assert d2["status"] == "decided" and d2["retry_kind"] is None and not d2["retry_error"] and doc2["category"]["roll_id"] == "cat_life"
    with capsys.disabled():
        print("\n[CAT21-02] 대기", {k: dec[k] for k in ("status", "retry_kind", "retry_error")}, doc["classify_state"], "→ 복구", d2["status"], doc2["category"]["name"], d2["retry_kind"])
