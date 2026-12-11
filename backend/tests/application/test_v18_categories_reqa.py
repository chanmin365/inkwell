"""2026-12-10 고정 필름통 재검수 후속(CAT-QA-01·02·04·05). 임시 SQLite 자료실 + 모의 모델(목적 문구 규칙)."""
import pytest

from application.test_v16_categories import app, legacy, place, purpose_rule  # noqa: F401
from inkwell.classification import placement
from inkwell.extraction.application import reclassify
from inkwell.folders.application import FolderFile
from inkwell.shared.kernel import Conflict, Invalid, NotInScope


def prepare(app):  # noqa: F811
    with app.c.deps.db.uow() as tx:
        tx.x("INSERT INTO settings(key, value) VALUES ('category_prepare', 'true') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
    reclassify(app.c.deps, set())
    return placement.conversion_preview(app.c.deps)


def snapshot(app):  # noqa: F811
    return {k: app.val(f"SELECT COUNT(*) FROM {k}") for k in ("documents", "versions", "annotations", "blobs")} | {
        "confirmed": app.val("SELECT COUNT(*) FROM memberships WHERE state='confirmed'"),
        "saved_requests": app.val("SELECT COUNT(*) FROM saved_requests WHERE deleted=0"),
        "memberships": app.val("SELECT COUNT(*) FROM memberships")}


def actual(app):  # noqa: F811
    shelf = app.c.list_rolls.execute("recent")
    out = {x["name"]: x["count"] for x in shelf["items"] if x["kind"] == "category"}
    out["미분류"] = shelf["unsorted_count"]
    return out


# ───────────── CAT-QA-01 빈 폴더 ─────────────
def test_빈_폴더가_있어도_예상_건수와_전환이_막히지_않고_파일이_들어오면_다시_판단(app):  # noqa: F811
    legacy(app)
    empty = app.c.create_folder.execute("e", "빈 폴더")["document_id"]
    pre = prepare(app)
    pre2 = prepare(app)
    assert pre["pending"] == pre2["pending"] == 0
    d = app.c.get_document.execute(empty)
    assert d["category"]["decision"]["status"] == "unsorted" and "빈 폴더" in d["category"]["decision"]["reason"]
    placement.apply_conversion(app.c.deps, pre2["signature"])
    app.c.add_folder_files.execute(empty, [FolderFile("회의/행사 진행 회의록.txt", "", ["행사 진행 회의".encode()])])
    app.settle()
    assert place(app, empty)["roll_id"] == "cat_work"


# ───────────── CAT-QA-02 미리보기 = 적용 ─────────────
def test_미리보기_건수와_적용_직후_실제_건수가_같고_재적용해도_보존(app, capsys):  # noqa: F811
    docs = legacy(app)
    now = app.c.deps.now()
    with app.c.deps.db.uow() as tx:  # 모델은 개발·기술로 볼 자료를 사용자가 생활·취미에 직접 배치 + 다른 자료를 업무 통에서 뺌
        tx.insert("memberships", {"id": "m-user", "roll_id": "cat_life", "document_id": docs[0], "state": "confirmed", "origin": "user",
                                  "reason": '{"by":"user","how":"move"}', "created_at": now, "updated_at": now})
        tx.insert("memberships", {"id": "m-ex", "roll_id": "cat_work", "document_id": docs[1], "state": "excluded", "origin": "user",
                                  "created_at": now, "updated_at": now})
    before = snapshot(app)
    pre = prepare(app)
    expect = {k: v for k, v in pre["new_totals"].items() if k not in ("판단 대기", "미분류(판단 실패)")}
    assert pre["new_totals"]["생활·취미"] == 1 and pre["new_totals"]["개발·기술"] == 0
    assert pre["new_totals"]["업무·프로젝트"] == 0
    assert pre["legacy_to_collections"] == ["내가 고른 주제"]
    placement.apply_conversion(app.c.deps, pre["signature"])
    after = actual(app)
    assert after == expect, (after, expect)
    snap1 = snapshot(app)
    placement.apply_conversion(app.c.deps, placement.conversion_preview(app.c.deps)["signature"])
    assert snapshot(app) == snap1 and actual(app) == after
    for k in ("documents", "versions", "annotations", "blobs", "confirmed", "saved_requests"):
        assert snap1[k] == before[k]
    assert app.val("SELECT COUNT(*) FROM memberships WHERE document_id=? AND roll_id='cat_life' AND state='confirmed'", docs[0]) == 1
    with capsys.disabled():
        print("\n[임시 SQLite 전환] 전환 전", before, "\n 예상", expect, "\n 적용 후", after, snap1, "\n 재적용 후", actual(app), snapshot(app))


def test_미리보기_뒤에_소속이_바뀌면_예전_예상치로_적용하지_않는다(app):  # noqa: F811
    docs = legacy(app)
    pre = prepare(app)
    app.c.place.execute(docs[0], {"kind": "roll", "id": "cat_finance"}, None, "move")
    with pytest.raises(Conflict):
        placement.apply_conversion(app.c.deps, pre["signature"])
    assert not placement.conversion_preview(app.c.deps)["converted"]


# ───────────── CAT-QA-04 고정 통 보호 ─────────────
def test_고정_통은_이름·색을_바꿀_수_없고_내_모음은_그대로_편집(app):  # noqa: F811
    color = app.val("SELECT color_key FROM rolls WHERE id='cat_dev'")
    with pytest.raises(Invalid):
        app.c.same_topic.execute("cat_dev", "cat_school")
    assert app.val("SELECT color_key FROM rolls WHERE id='cat_dev'") == color
    with pytest.raises(NotInScope):
        app.c.rename_roll.execute("cat_dev", "바꾼 이름", app.val("SELECT revision FROM rolls WHERE id='cat_dev'"))
    a, b = app.c.create_roll.execute("모음A")["roll_id"], app.c.create_roll.execute("모음B")["roll_id"]
    app.c.same_topic.execute(a, b)
    app.c.rename_roll.execute(a, "모음A2", app.val("SELECT revision FROM rolls WHERE id=?", a))
    assert app.val("SELECT name FROM rolls WHERE id=?", a) == "모음A2"
    assert app.val("SELECT color_key FROM rolls WHERE id=?", a) == app.val("SELECT color_key FROM rolls WHERE id=?", b)


# ───────────── CAT-QA-05 모든 자료 다시 분류 ─────────────
def test_모든_자료_다시_분류는_요약·태그가_같아도_다시_판단하고_사용자_결정은_보존(app):  # noqa: F811
    a = app.put_text("Java 추상클래스 개념 정리", key="a")["document_id"]
    b = app.put_text("Java 클래스 개념 정리 둘째", key="b")["document_id"]
    c = app.put_text("Java 인터페이스 개념 정리 셋째", key="c")["document_id"]
    app.settle()
    assert [place(app, x)["roll_id"] for x in (a, b, c)] == ["cat_dev"] * 3
    app.c.place.execute(b, {"kind": "roll", "id": "cat_life"}, None, "move")
    app.c.set_membership.execute("cat_work", c, "excluded")
    n = app.ai.calls.count("categorize")
    app.ai.categories = lambda doc: {"category": "work", "confidence": "high", "reason": "업무 자료로 판단", "segment_ids": [doc["segments"][0]["id"]]}
    app.c.reclassify_all.execute()
    app.settle()
    assert app.ai.calls.count("categorize") > n
    assert place(app, a)["roll_id"] == "cat_work"
    assert place(app, b)["roll_id"] == "cat_life" and place(app, b)["by_user"]
    assert place(app, c)["roll_id"] is None
