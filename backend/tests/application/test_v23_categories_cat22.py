"""2026-12-10 CAT22-01: ‘이 자료만 다시 분류’(A)의 모델 응답을 기다리는 동안 ‘모든 자료 다시 분류’(B)가 접수되는 경우.
단일 워커에서 모의 모델이 A의 응답을 돌려주기 직전에 실제 전체 재분류 유스케이스로 B를 접수시켜 호출 순서를 재현한다.
임시 SQLite + 합성 자료 + 모의 모델(실제 구독 호출 없음)."""
from application.test_v16_categories import app, place, purpose_rule  # noqa: F401
from application.test_v20_categories_v18_followup import AiUnavailable
from application.test_v21_categories_cat20 import DUP, vid
from inkwell.classification import placement

TITLE = "Java 추상클래스 개념 정리"
LIVE_CLASSIFY = "SELECT COUNT(*) FROM jobs WHERE version_id=? AND stage='classify' AND " + placement.LIVE


def a_success(doc):
    return {"category": "dev", "confidence": "high", "reason": "A 판단: 개발 개념 정리", "segment_ids": [doc["segments"][0]["id"]]}


def a_invalid(doc):
    return "JSON이 아닌 답"


def a_down(doc):
    raise AiUnavailable("A 연결 끊김(모의)")


def b_life(doc):
    return {"category": "life", "confidence": "high", "reason": "B 판단: 생활 목적", "segment_ids": [doc["segments"][-1]["id"]]}


def overlap(app, a_result, b_results, rounds=8):
    """정상 분류(개발·기술) → A 요청 → A의 모델 호출 중 B(전체 재분류) 접수 → A 응답 반환 → 31초씩 rounds번.
    b_results: B의 n번째 호출에 쓸 응답 함수 목록(마지막 것을 계속 사용). 반환: 기록과 최종 상태."""
    did = app.put_text(TITLE, key="J")["document_id"]
    app.settle()
    ok = place(app, did)
    assert ok["roll_id"] == "cat_dev"
    with app.c.deps.db.uow() as tx:  # 내 모음(직접 담은 기록). 기본 필름통에 직접 담으면 자동 위치는 원래 바뀌지 않으므로 B 결과 확인을 위해 내 모음에 담는다
        tx.insert("rolls", {"id": "my_col", "name": "내 Java 모음", "norm_name": "내java모음", "kind": "purpose", "user_named": 1, "created_at": app.c.deps.now()})
    app.c.place.execute(did, {"kind": "roll", "id": "my_col"}, None, "add")
    app.c.set_membership.execute("cat_finance", did, "excluded")  # 통에서 뺀 기록
    calls = {"A": 0, "B": 0}

    def model(doc):
        if doc["title"] != TITLE:  # 관계없는 자료는 따로(A·B 호출 수에 넣지 않음)
            return purpose_rule(doc)
        if calls["A"] == 0:
            calls["A"] = 1
            app.c.reclassify_all.execute()  # B 접수: A의 응답이 돌아오기 전
            return a_result(doc)
        calls["B"] += 1
        return b_results[min(calls["B"], len(b_results)) - 1](doc)
    app.ai.categories = model
    app.c.reanalyze.execute(did, "category")  # A
    log = []

    def snap(tag):
        d = place(app, did)
        dec = d["decision"]
        auto = app.val("SELECT r.name FROM memberships m JOIN rolls r ON r.id=m.roll_id WHERE m.document_id=? AND r.kind='category' AND m.state='auto'", did)
        log.append((tag, calls["A"], calls["B"], dec["retry_kind"], dec["retry_attempts"], app.val(LIVE_CLASSIFY, vid(app, did)), auto, dec["reason"]))
    app.settle()
    snap("t0")
    for i in range(rounds):
        app.clock.advance(seconds=31)
        app.settle()
        snap(f"+{31 * (i + 1)}s")
    wait_jobs = app.val("SELECT COUNT(*) FROM jobs WHERE version_id=? AND fingerprint LIKE 'cat-wait:%'", vid(app, did))
    return did, ok, calls, log, wait_jobs


def manual_kept(app, did):
    return (app.val("SELECT state FROM memberships WHERE document_id=? AND roll_id='my_col'", did) == "confirmed"
            and app.val("SELECT state FROM memberships WHERE document_id=? AND roll_id='cat_finance'", did) == "excluded")


def report(capsys, name, calls, log, wait_jobs):
    with capsys.disabled():
        print(f"\n[CAT22 {name}] 호출 A={calls['A']} B={calls['B']} · 대기 작업(cat-wait)={wait_jobs}")
        for row in log[:4] + log[-1:]:
            print("   ", row)


def test_CAT22_B_접수_뒤_A가_성공해도_B가_직접_호출하고_B의_판단이_남는다(app, capsys):  # noqa: F811
    did, ok, calls, log, wait_jobs = overlap(app, a_success, [b_life])
    report(capsys, "A 성공 · B 성공", calls, log, wait_jobs)
    d = place(app, did)
    assert calls == {"A": 1, "B": 1}
    assert log[-1][6] == "생활·취미" and d["decision"]["reason"] == "B 판단: 생활 목적" and d["decision"]["retry_kind"] is None
    assert log[-1][5] == 0 and manual_kept(app, did) and app.val(DUP) == 0


def test_CAT22_B_접수_뒤_A가_실패하고_B도_실패하면_B가_독립적으로_1_2_3(app, capsys):  # noqa: F811
    did, ok, calls, log, wait_jobs = overlap(app, a_invalid, [a_invalid])
    report(capsys, "A 실패 · B 계속 실패", calls, log, wait_jobs)
    assert calls == {"A": 1, "B": 3}
    by_b = {}  # B 호출 수 → 그때의 (상태, 실패 횟수, 실행 가능한 작업)
    for _, a, b, kind, tries, live, *_ in log:
        by_b.setdefault(b, (kind, tries, live))
    assert by_b[1] == ("retrying", 1, 1) and by_b[2] == ("retrying", 2, 1) and by_b[3] == ("failed", 3, 0)
    d = place(app, did)
    assert log[-1][6] == "개발·기술" and d["decision"]["reason"] == ok["decision"]["reason"] and d["decision"]["evidence"] == ok["decision"]["evidence"]
    assert d["decision"]["retry_kind"] == "failed" and log[-1][5] == 0 and manual_kept(app, did)


def test_CAT22_B_접수_뒤_A의_늦은_연결_오류는_B를_대기로_바꾸지_않는다(app, capsys):  # noqa: F811
    did, ok, calls, log, wait_jobs = overlap(app, a_down, [b_life])
    report(capsys, "A 연결 실패 · B 성공", calls, log, wait_jobs)
    assert calls == {"A": 1, "B": 1} and wait_jobs == 0
    assert all(row[3] != "waiting" for row in log)
    d = place(app, did)
    assert log[-1][6] == "생활·취미" and d["decision"]["reason"] == "B 판단: 생활 목적" and log[-1][5] == 0


def test_CAT22_B가_두_번째_시도에서_성공하면_2회로_끝나고_남은_작업이_덮지_않는다(app, capsys):  # noqa: F811
    did, ok, calls, log, wait_jobs = overlap(app, a_success, [a_invalid, b_life])
    report(capsys, "A 성공 · B 2회째 성공", calls, log, wait_jobs)
    assert calls == {"A": 1, "B": 2}
    d = place(app, did)
    assert log[-1][6] == "생활·취미" and d["decision"]["reason"] == "B 판단: 생활 목적" and d["decision"]["retry_kind"] is None
    assert log[-1][5] == 0 and manual_kept(app, did) and app.val(DUP) == 0


def test_CAT22_B가_실패로_끝난_뒤_관계없는_업로드는_추가_호출_0(app):  # noqa: F811
    did, ok, calls, log, wait_jobs = overlap(app, a_invalid, [a_invalid])
    before = dict(calls)
    app.put_text("몬스테라 물주기 기록", key="X")
    for _ in range(3):
        app.clock.advance(seconds=31)
        app.settle()
    assert calls == before


# ─────────────── CAT22 재검수(2026-12-10): 큐에서 꺼낸 뒤·다시 분석해 분류·연결 오류 확인과 저장 사이 ───────────────
JOBS = "SELECT id, fingerprint, status, request_id FROM jobs WHERE version_id=? AND stage IN ('classify','profile') ORDER BY created_at, id"


def base(app):
    """정상 분류(개발·기술) + 내 모음 담기 + 금융·행정 제외. 모델 호출을 작업 id별로 센다."""
    did = app.put_text(TITLE, key="J")["document_id"]
    app.settle()
    ok = place(app, did)
    assert ok["roll_id"] == "cat_dev"
    with app.c.deps.db.uow() as tx:
        tx.insert("rolls", {"id": "my_col", "name": "내 Java 모음", "norm_name": "내java모음", "kind": "purpose", "user_named": 1, "created_at": app.c.deps.now()})
    app.c.place.execute(did, {"kind": "roll", "id": "my_col"}, None, "add")
    app.c.set_membership.execute("cat_finance", did, "excluded")
    return did, ok


def jobs(app, did):
    try:
        return [tuple(r.values()) for r in app.q(JOBS, vid(app, did))]
    except Exception:  # 수정 전 스키마: request_id 열 없음
        return [tuple(r.values()) for r in app.q(JOBS.replace(", request_id", ""), vid(app, did))]


def req_row(app, did):
    return app.val("SELECT request_id FROM category_requests WHERE version_id=?", vid(app, did))


def show(capsys, name, **kv):
    with capsys.disabled():
        print(f"\n[CAT22R {name}]")
        for k, v in kv.items():
            print(f"    {k}: {v}")


def test_CAT22R_1_큐에서_먼저_꺼낸_A_재시도는_B_접수_뒤_호출하지_않고_B가_1회_판단(app, capsys):  # noqa: F811
    did, ok = base(app)
    calls = {"A": 0, "B": 0}
    who = ["A"]

    def model(doc):
        if doc["title"] != TITLE:
            return purpose_rule(doc)
        calls[who[0]] += 1
        if who[0] == "A":
            return a_invalid(doc) if calls["A"] == 1 else a_success(doc)  # A: 첫 호출 실패, 재시도는 성공하도록(QA 관찰과 같은 조건)
        return b_life(doc)
    app.ai.categories = model
    app.c.reanalyze.execute(did, "category")  # A
    app.settle()  # A 첫 호출 실패 → cat-retry 예약
    assert calls["A"] == 1
    app.clock.advance(seconds=31)
    leased = app.c.queue.lease({"classify"})  # A 재시도를 큐에서 꺼냄(아직 실행 안 함)
    assert leased and leased["fingerprint"].startswith("cat-retry:")
    before_b = jobs(app, did)
    app.c.reclassify_all.execute()  # B
    req_b = req_row(app, did)
    assert any(j[1].startswith("reclass-all:") and j[2] == "queued" for j in jobs(app, did))  # B의 profile 대기
    app.c.stages.run(leased)  # 먼저 꺼낸 A 재시도 실행
    a_retry_calls = calls["A"] - 1
    req_after_a = req_row(app, did)
    who[0] = "B"
    app.settle()
    for _ in range(4):
        app.clock.advance(seconds=31)
        app.settle()
    d = place(app, did)
    live = app.val(LIVE_CLASSIFY, vid(app, did))
    show(capsys, "1 큐에서 꺼낸 A 재시도", A_재시도_작업=(leased["id"], leased["fingerprint"], leased.get("request_id")), B_요청=req_b,
         A_실행_뒤_요청행=req_after_a, 호출=dict(calls, A_재시도=a_retry_calls), B_전_작업=before_b, 최종_작업=jobs(app, did),
         최종=(d["name"], d["decision"]["reason"], d["decision"]["retry_kind"], d["decision"]["retry_attempts"]), 실행_가능=live)
    assert a_retry_calls == 0 and calls["B"] == 1
    assert req_after_a == req_b
    assert d["roll_id"] == "cat_life" and d["decision"]["reason"] == "B 판단: 생활 목적" and live == 0 and manual_kept(app, did)


def test_CAT22R_2_다시_분석해_분류는_이전_실패_횟수와_예약을_이어받지_않는다(app, capsys):  # noqa: F811
    did, ok = base(app)
    calls = {"A": 0, "B": 0}
    who = ["A"]

    def model(doc):
        if doc["title"] != TITLE:
            return purpose_rule(doc)
        calls[who[0]] += 1
        return a_invalid(doc)
    app.ai.categories = model
    app.c.reanalyze.execute(did, "category")  # A
    app.settle()
    assert calls["A"] == 1
    r = app.c.reanalyze.execute(did, "classify")  # B: A 재시도가 대기 중
    req_b = req_row(app, did)
    who[0] = "B"
    app.settle()  # B: profile → classify 첫 시도
    dec = place(app, did)["decision"]
    first = (calls["B"], dec["retry_kind"], dec["retry_attempts"], app.val(LIVE_CLASSIFY, vid(app, did)))
    trail = [first]
    for _ in range(8):
        app.clock.advance(seconds=31)
        app.settle()
        dec = place(app, did)["decision"]
        trail.append((calls["B"], dec["retry_kind"], dec["retry_attempts"], app.val(LIVE_CLASSIFY, vid(app, did))))
    d = place(app, did)
    show(capsys, "2 다시 분석해 분류", 접수=r, B_요청=req_b, B_첫_실패_직후=first, 진행=trail[:4] + trail[-1:], 호출=calls, 최종_작업=jobs(app, did),
         최종=(d["name"], d["decision"]["reason"], d["decision"]["retry_kind"], d["decision"]["retry_attempts"]))
    assert first == (1, "retrying", 1, 1)
    assert calls == {"A": 1, "B": 3}
    assert [t[:3] for t in trail if t[0] == 2][0] == (2, "retrying", 2) and trail[-1] == (3, "failed", 3, 0)
    assert d["roll_id"] == "cat_dev" and d["decision"]["reason"] == ok["decision"]["reason"] and d["decision"]["evidence"] == ok["decision"]["evidence"]
    assert manual_kept(app, did)


def test_CAT22R_3_연결_오류_확인과_저장_사이에_B가_접수돼도_B를_대기로_바꾸지_않는다(app, capsys, monkeypatch):  # noqa: F811
    did, ok = base(app)
    calls = {"A": 0, "B": 0}
    who = ["A"]
    sync = {"reached": False}

    def model(doc):
        if doc["title"] != TITLE:
            return purpose_rule(doc)
        calls[who[0]] += 1
        return a_down(doc) if who[0] == "A" else b_life(doc)
    app.ai.categories = model
    real = placement._waiting

    def paused_at_write(d, *a, **k):
        # 동기화 지점: A가 현재 요청을 확인하고 대기 기록을 쓰기 직전. 여기서 다른 흐름이 B를 접수한 뒤 A의 쓰기를 재개한다.
        if not sync["reached"] and who[0] == "A":
            sync["reached"] = True
            app.c.reclassify_all.execute()
            sync["req_b"] = req_row(app, did)
            who[0] = "B"
        return real(d, *a, **k)
    monkeypatch.setattr(placement, "_waiting", paused_at_write)
    app.c.reanalyze.execute(did, "category")  # A
    app.w.run_once()
    while app.val("SELECT COUNT(*) FROM jobs WHERE status='running'") or not sync["reached"]:
        if not app.w.run_once():
            break
    dec = place(app, did)["decision"]
    wait_after_a = app.val("SELECT COUNT(*) FROM jobs WHERE version_id=? AND fingerprint LIKE 'cat-wait:%'", vid(app, did))
    kind_after_a = dec["retry_kind"]
    app.settle()
    d = place(app, did)
    live = app.val(LIVE_CLASSIFY, vid(app, did))
    show(capsys, "3 연결 오류 확인과 저장 사이", 동기화_지점_도달=sync["reached"], B_요청=sync.get("req_b"), A_쓰기_직후_상태=kind_after_a,
         A가_만든_cat_wait=wait_after_a, 호출=calls, 최종_작업=jobs(app, did), 최종=(d["name"], d["decision"]["reason"], d["decision"]["retry_kind"]), 실행_가능=live)
    assert sync["reached"] and kind_after_a != "waiting" and wait_after_a == 0
    assert calls == {"A": 1, "B": 1}
    assert d["roll_id"] == "cat_life" and d["decision"]["reason"] == "B 판단: 생활 목적" and live == 0 and manual_kept(app, did)


def test_CAT22R_요청_id가_없는_예전_작업은_실행_시점의_최신_요청을_자기_것으로_삼지_않는다(app, capsys):  # noqa: F811
    did, ok = base(app)
    calls = {"n": 0}

    def model(doc):
        if doc["title"] != TITLE:
            return purpose_rule(doc)
        calls["n"] += 1
        return b_life(doc)
    app.ai.categories = model
    app.c.reclassify_all.execute()  # B 접수
    req_b = req_row(app, did)
    now = app.c.deps.now()
    with app.c.deps.db.uow() as tx:  # 마이그레이션 전부터 큐에 있던 작업(request_id NULL)
        tx.x("INSERT INTO jobs(id, version_id, stage, fingerprint, status, created_at, updated_at, priority) VALUES ('job_legacy',?,'classify','legacy:1','queued',?,?,-5)",
             vid(app, did), now, now)
    legacy = app.c.queue.lease({"classify"})
    assert legacy["id"] == "job_legacy" and legacy["request_id"] is None
    app.c.stages.run(legacy)
    legacy_calls, req_after = calls["n"], req_row(app, did)
    app.settle()
    d = place(app, did)
    show(capsys, "예전 작업(request_id 없음)", 예전_작업_호출=legacy_calls, 요청행=(req_b, req_after), B_호출=calls["n"] - legacy_calls, 최종=(d["name"], d["decision"]["reason"]))
    assert legacy_calls == 0 and req_after == req_b and calls["n"] == 1 and d["roll_id"] == "cat_life"
