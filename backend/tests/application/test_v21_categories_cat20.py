"""2026-12-10 고정 필름통 재검수 CAT20-01~03. 임시 SQLite + 합성 자료 + 모의 모델(실제 구독 호출 없음)."""
from collections import Counter

import pytest

from application.test_v16_categories import app, legacy, place, purpose_rule  # noqa: F401
from application.test_v18_categories_reqa import actual, prepare, snapshot
from application.test_v20_categories_v18_followup import AiUnavailable, manual
from inkwell.classification import placement
from inkwell.shared.kernel import Conflict

DUP = "SELECT COUNT(*) FROM (SELECT document_id, roll_id FROM memberships GROUP BY 1,2 HAVING COUNT(*)>1)"


def drain(app, rounds=6):
    """자동 재시도(30초 간격)까지 모두 돌린다."""
    for _ in range(rounds):
        app.clock.advance(seconds=31)
        app.settle()


def counting(app, rule):
    """자료 제목별 categorize 호출 횟수를 센다(모의 모델)."""
    calls = Counter()

    def f(doc):
        calls[doc["title"]] += 1
        return rule(doc)
    app.ai.categories = f
    return calls


def invalid(doc):
    return "JSON이 아닌 답"  # 서버 검증(validate_category)을 통과하지 못하는 응답


def vid(app, did):
    return app.val("SELECT current_version_id FROM documents WHERE id=?", did)


# ───────────── CAT20-01 요약 실패 파일 ─────────────
def test_요약·분석_재시도가_끝난_파일은_본문으로_판단해_전환을_막지_않고_처리_중은_대기(app, capsys):  # noqa: F811
    docs = legacy(app)
    empty = app.c.create_folder.execute("e", "빈 폴더")["document_id"]
    broken = app.put_file("깨진.docx", b"PK\x03\x04broken" * 20, key="d")["document_id"]
    app.settle()
    app.ai.fail_on = {"summarize", "profile", "fix"}  # 요약·전체 분석·요약 보정이 모두 실패 → 요약 없음(QA 재현)
    bad = app.put_text("정산 증빙 영수증 묶음 2025 상반기", key="S")["document_id"]
    app.settle()  # 요약 1회 실패 → 30초 뒤 자동 재시도 예정
    v = vid(app, bad)
    assert app.val("SELECT status FROM jobs WHERE version_id=? AND stage='summary'", v) == "retryable_error"
    pre = prepare(app)
    pre = prepare(app)
    assert pre["pending"] == 1  # 재시도가 실제로 예정된 자료는 대기(기존 규칙)
    drain(app)
    with app.c.deps.db.read() as tx:
        jobs = {r["stage"]: (r["status"], r["attempts"]) for r in tx.q("SELECT stage, status, attempts FROM jobs WHERE version_id=? AND stage IN ('summary','profile')", v)}
    assert jobs["summary"] == ("retryable_error", 3)  # 재시도 종료
    assert not app.val("SELECT summary FROM version_profiles WHERE version_id=?", v)  # 요약 없음
    pre1 = prepare(app)
    pre2 = prepare(app)
    assert pre1["pending"] == 0 and pre2["pending"] == 0 and pre1["signature"] == pre2["signature"]
    p = place(app, bad)
    assert p["decision"]["status"] == "decided" and "요약 없이 본문으로 판단" in p["decision"]["reason"]
    assert app.c.get_document.execute(bad)["classify_state"] == "sorted"
    assert app.val("SELECT status FROM jobs WHERE version_id=? AND stage='classify' ORDER BY updated_at DESC LIMIT 1", v) == "succeeded"
    assert place(app, empty)["decision"]["status"] == "unsorted" and place(app, broken)["decision"]["status"] == "unsorted"
    out = placement.apply_conversion(app.c.deps, pre2["signature"])  # 정상 자료와 함께 전환
    assert place(app, bad)["roll_id"] == "cat_finance" and place(app, docs[0])["roll_id"] == "cat_dev"
    assert out["after"]["pending"] == 0
    # 이 자료만 다시: 요약이 성공하면 요약 기반 판단으로 갱신되고 중복으로 담기지 않는다
    app.ai.fail_on = set()
    calls = counting(app, purpose_rule)
    app.c.reanalyze.execute(bad, "summary")
    app.c.reanalyze.execute(bad, "classify")
    drain(app, 2)
    p = place(app, bad)
    assert p["roll_id"] == "cat_finance" and "요약 없이" not in p["decision"]["reason"]
    assert app.val("SELECT COUNT(*) FROM memberships WHERE document_id=? AND state<>'excluded'", bad) == 1 and app.val(DUP) == 0
    assert set(calls) <= {"정산 증빙 영수증 묶음 2025 상반기"}  # 다른 자료는 다시 부르지 않음
    with capsys.disabled():
        print("\n[CAT20-01] 재시도 종료 작업", jobs, "· 미리보기 대기", pre1["pending"], "→ 전환 후 소속", place(app, bad)["name"], "· 개별 재시도 호출", dict(calls))


# ───────────── CAT20-02 재분류 실패 범위·횟수 ─────────────
FOUR = ["Java 추상클래스 개념 정리", "학교 축제 행사 진행 견적서", "여행 일정 메모 제주", "정산 증빙 영수증 묶음"]


def four(app):
    ids = [app.put_text(t, key=f"F{i}")["document_id"] for i, t in enumerate(FOUR)]
    app.settle()
    assert [place(app, x)["roll_id"] for x in ids] == ["cat_dev", "cat_work", "cat_life", "cat_finance"]
    return ids


def test_전체_재분류_실패는_자료당_한도_안에서_끝나고_관계없는_업로드가_다시_부르지_않는다(app, capsys):  # noqa: F811
    ids = four(app)
    app.c.place.execute(ids[1], {"kind": "roll", "id": "cat_school"}, None, "move")  # 수동 위치
    app.c.set_membership.execute("cat_life", ids[2], "excluded")  # 통에서 뺀 기록
    before = {x: place(app, x) for x in ids}
    snap = snapshot(app)
    calls = counting(app, invalid)
    app.c.reclassify_all.execute()
    app.settle()
    first = dict(calls)  # 최초 실행
    p = place(app, ids[0])["decision"]
    assert p["retry_kind"] == "retrying" and p["refreshing"] and "판단 실패" in p["retry_error"]
    drain(app)
    total = dict(calls)
    assert all(total[t] == placement.MAX_TRIES for t in FOUR)  # 자료당 최초 1 + 재시도 2, 그 뒤 종료
    for x in ids:
        d = place(app, x)
        assert d["decision"]["retry_kind"] == "failed" and not d["decision"]["refreshing"]
        assert d["roll_id"] == before[x]["roll_id"] and d["decision"]["reason"] == before[x]["decision"]["reason"] and d["decision"]["evidence"] == before[x]["decision"]["evidence"]
    assert place(app, ids[1])["by_user"] and app.val("SELECT state FROM memberships WHERE document_id=? AND roll_id='cat_life'", ids[2]) == "excluded"
    assert snapshot(app) == snap
    assert app.val("SELECT COUNT(*) FROM jobs WHERE stage='classify' AND " + placement.LIVE) == 0  # 남은 작업 없음(종료)
    # 관계없는 다섯 번째 문서: 기존 네 문서 추가 호출 0
    calls.clear()
    app.put_text("몬스테라 물주기 기록", key="F5")
    drain(app, 3)
    fifth = dict(calls)
    assert all(calls[t] == 0 for t in FOUR)
    # 하나만 명시적으로 재시도(성공): 그 한 건만 처리, 그 자료의 오류 표시만 해제
    calls.clear()
    app.ai.categories = lambda doc: (calls.update([doc["title"]]), purpose_rule(doc))[1]
    app.c.reanalyze.execute(ids[0], "category")
    app.settle()
    assert dict(calls) == {FOUR[0]: 1}
    d0 = place(app, ids[0])["decision"]
    assert d0["retry_kind"] is None and not d0["retry_error"] and place(app, ids[0])["roll_id"] == "cat_dev"
    assert place(app, ids[3])["decision"]["retry_kind"] == "failed"
    assert app.val(DUP) == 0
    with capsys.disabled():
        print("\n[CAT20-02] 최초 실행 호출", first, "· 재시도 포함 합계", total, "· 다섯 번째 업로드 때", fifth or "{}", "· 개별 재시도", {FOUR[0]: 1})


def test_연결_대기는_현재_이유를_남기고_연결되면_이어서_판단(app):  # noqa: F811
    ids = four(app)

    def down(doc):
        raise AiUnavailable("인터넷 연결 끊김(모의)")
    app.ai.categories = down
    app.c.reclassify_all.execute()
    app.w.drain(200)
    d = place(app, ids[0])
    assert d["decision"]["retry_kind"] == "waiting" and "인터넷 연결 끊김" in d["decision"]["retry_error"]
    assert d["roll_id"] == "cat_dev" and d["decision"]["refreshing"]  # 이전 판단 유지
    assert app.c.get_document.execute(ids[0])["classify_state"] == "sorted"
    app.ai.categories = purpose_rule  # 연결 복구
    app.settle()
    for x in ids:
        dd = place(app, x)["decision"]
        assert dd["retry_kind"] is None and not dd["retry_error"] and not dd["refreshing"]
    assert app.val(DUP) == 0


def test_재시도_종료된_새_자료는_사유와_함께_미분류(app):  # noqa: F811
    calls = counting(app, invalid)
    a = app.put_text("레퍼런스 모음 디자인", key="R")["document_id"]
    app.settle()
    assert place(app, a)["decision"]["retry_kind"] == "retrying" and app.c.get_document.execute(a)["classify_state"] == "classifying"
    assert prepare(app)["pending"] == 1  # 재시도 예정 → 대기
    drain(app)
    d = place(app, a)
    assert d["decision"]["status"] == "failed" and d["decision"]["retry_kind"] == "failed" and d["roll_id"] is None
    assert app.c.get_document.execute(a)["classify_state"] == "failed"
    pre = prepare(app)
    assert pre["pending"] == 0 and pre["new_totals"]["미분류(판단 실패)"] == 1
    assert calls["레퍼런스 모음 디자인"] == placement.MAX_TRIES


# ───────────── CAT20-03 자동 + 직접 추가 소속 ─────────────
def test_자동_소속에_직접_추가한_통이_있어도_예상_컷과_적용_후_선반이_같다(app, capsys):  # noqa: F811
    docs = legacy(app)
    both = app.put_text("Java 인터페이스 개념 정리 둘째", key="B")["document_id"]  # 예전 주제 통 소속 없음 → 개발·기술 자동 소속
    multi = app.put_text("몬스테라 물주기 메모", key="M")["document_id"]  # 자동 판단 없음(근거 부족)
    gone = app.put_text("정산 증빙 영수증 둘째", key="G")["document_id"]
    app.settle()
    assert place(app, both)["roll_id"] == "cat_dev"
    manual(app, both, "cat_life")  # ‘추가로 담기’: 자동 개발·기술 + 직접 생활·취미
    manual(app, multi, "cat_school")
    manual(app, multi, "cat_work")  # 여러 통에 직접 담음
    app.c.set_membership.execute("cat_finance", gone, "excluded")  # 통에서 뺌
    with pytest.raises(Conflict):
        placement.apply_conversion(app.c.deps)
    pre = prepare(app)
    assert pre["roll_cuts"]["개발·기술"] == 2 and pre["roll_cuts"]["생활·취미"] == 1  # QA 데이터: 개발·기술 2컷, 생활·취미 1컷
    assert sum(pre["new_totals"].values()) == pre["documents"]  # 기본 위치는 문서당 한 번
    placement.apply_conversion(app.c.deps, pre["signature"])
    after = actual(app)
    assert {k: v for k, v in after.items() if k != "미분류"} == pre["roll_cuts"]
    assert app.val("SELECT state FROM memberships WHERE document_id=? AND roll_id='cat_dev'", both) == "auto"
    assert app.val("SELECT state FROM memberships WHERE document_id=? AND roll_id='cat_finance'", gone) == "excluded"
    again = placement.conversion_preview(app.c.deps)
    placement.apply_conversion(app.c.deps, again["signature"])  # 새 미리보기로 재적용
    assert actual(app) == after and app.val(DUP) == 0
    with capsys.disabled():
        print("\n[CAT20-03] 기본 위치별", {k: v for k, v in pre["new_totals"].items() if v}, "· 통별 예상 컷", {k: v for k, v in pre["roll_cuts"].items() if v},
              "· 적용 후 선반", {k: v for k, v in after.items() if v}, "· 예전 통", docs and "legacy 3")


def test_미리보기_이후_추가로_담으면_적용을_거절하고_최신_예상치를_준다(app):  # noqa: F811
    legacy(app)
    both = app.put_text("Java 인터페이스 개념 정리 둘째", key="B")["document_id"]
    app.settle()
    pre = prepare(app)
    manual(app, both, "cat_life")
    snap = snapshot(app)
    with pytest.raises(Conflict) as e:
        placement.apply_conversion(app.c.deps, pre["signature"])
    latest = e.value.extra["latest"]
    assert latest["roll_cuts"]["생활·취미"] == pre["roll_cuts"]["생활·취미"] + 1 and snapshot(app) == snap
