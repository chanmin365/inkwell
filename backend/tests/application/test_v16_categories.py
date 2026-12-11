"""2026-12-10 고정 카테고리 7개 + 미분류. 모델 판단은 시험용 규칙(목적 문구)으로 흉내 내고, 서버 검증·배치·전환·사용자 우선을 실제 경로로 확인한다."""
import uuid

import pytest

from inkwell.classification import placement
from inkwell.classification.categories import ROLL_IDS, validate_category
from inkwell.folders.application import FolderFile
from support.harness import App

PURPOSE = [("수업 제출", "school"), ("개념 정리", "dev"), ("행사 진행", "work"), ("정산 증빙", "finance"), ("지원서", "career"),
           ("여행 일정", "life"), ("레퍼런스 모음", "reference")]


def purpose_rule(doc):
    """목적 문구가 본문에 있을 때만 그 카테고리(근거 = 그 구간). 낱말(Java·견적서)만으로는 정하지 않는다."""
    for s in doc["segments"]:
        for phrase, cat in PURPOSE:
            if phrase in s["text"]:
                return {"category": cat, "confidence": "high", "reason": f"‘{phrase}’ 목적의 자료", "segment_ids": [s["id"]]}
    return {"category": "unsorted", "confidence": "low", "reason": "목적 근거 부족", "segment_ids": []}


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path, topics={"Java": ["Java"], "학교 축제": ["축제"], "여행": ["여행"]})
    a.ai.categories = purpose_rule
    return a


def place(app, did):
    return app.c.get_document.execute(did)["category"]


def test_검증은_허용_id·확신·본문_근거가_모두_있어야_배치():
    seg = {"s1"}
    assert validate_category({"category": "dev", "confidence": "high", "reason": "개념 정리", "segment_ids": ["s1"]}, seg)["status"] == "decided"
    assert validate_category({"category": "hack", "confidence": "high", "reason": "x", "segment_ids": ["s1"]}, seg)["category"] == "unsorted"
    assert validate_category({"category": "dev", "confidence": "low", "reason": "x", "segment_ids": ["s1"]}, seg)["category"] == "unsorted"
    assert validate_category({"category": "dev", "confidence": "high", "reason": "x", "segment_ids": ["제목"]}, seg)["category"] == "unsorted"
    assert validate_category({"category": "reference", "confidence": "medium", "reason": "", "segment_ids": ["s1"]}, seg)["category"] == "unsorted"


def test_여러_주제를_올려도_선반은_고정_7개와_미분류뿐이고_세부_주제는_태그(app):
    rolls_before = app.val("SELECT COUNT(*) FROM rolls")
    for i, t in enumerate(["Java 추상클래스 개념 정리", "Java 수업 제출 과제 2번", "학교 축제 행사 진행 견적서", "학교 축제 정산 증빙 영수증",
                           "제주 여행 일정표", "몬스테라 화분 물주기 메모", "향수 패키지 레퍼런스 모음", "아무 메모"]):
        app.put_text(t, key=f"k{i}")
    app.settle()
    assert app.val("SELECT COUNT(*) FROM rolls") == rolls_before  # 새 통 0개
    shelf = app.c.list_rolls.execute("recent")
    assert [x["roll_id"] for x in shelf["items"][:7]] == list(ROLL_IDS) and shelf["items"][-1]["roll_id"] == "roll_unsorted"
    assert len(shelf["items"]) == 8 and shelf["unsorted_count"] == 2
    tags = app.val("SELECT topics FROM version_profiles p JOIN documents d ON d.current_version_id=p.version_id WHERE d.title LIKE 'Java 추상%'")
    assert "Java" in tags  # 세부 주제는 태그로 남음


def test_키워드가_겹쳐도_목적이_다르면_다른_통(app):
    a = app.put_text("Java 수업 제출 과제: GUI 계산기", key="a")["document_id"]
    b = app.put_text("Java 추상클래스 개념 정리", key="b")["document_id"]
    c = app.put_text("학교 축제 행사 진행용 음향 견적서", key="c")["document_id"]
    e = app.put_text("학교 축제 음향 정산 증빙(견적서 첨부)", key="e")["document_id"]
    app.settle()
    assert [place(app, x)["roll_id"] for x in (a, b, c, e)] == ["cat_school", "cat_dev", "cat_work", "cat_finance"]
    assert place(app, b)["decision"]["evidence"][0]["quote"].startswith("Java 추상클래스")


def test_미분류는_검색·열기가_되고_직접_옮긴_위치는_재분류에도_유지(app):
    x = app.put_text("몬스테라 화분 물주기 메모", key="m")["document_id"]
    app.settle()
    d = app.c.get_document.execute(x)
    assert d["classify_state"] == "unsorted" and d["category"]["roll_id"] is None and "근거" in d["category"]["decision"]["reason"]
    assert x in [f["document_id"] for f in app.c.list_frames.execute("roll_unsorted")["frames"]]
    assert app.c.search.execute("몬스테라")["total"] == 1
    r = app.c.place.execute(x, {"kind": "roll", "id": "cat_life"}, None, "move")
    app.ai.categories = lambda doc: {"category": "reference", "confidence": "high", "reason": "다르게 판단", "segment_ids": [doc["segments"][0]["id"]]}
    app.c.reclassify_all.execute()
    app.settle()
    p = place(app, x)
    assert p["roll_id"] == "cat_life" and p["by_user"]
    assert app.c.list_rolls.execute("recent")["unsorted_count"] == 0
    app.c.undo_place.execute(x, r["undo"])
    assert not place(app, x)["by_user"]


def test_폴더는_카드_한_장만_대표_위치에(app):
    fid = app.c.create_folder.execute("f", "축제 운영")["document_id"]
    app.c.add_folder_files.execute(fid, [FolderFile("회의/행사 진행 회의록.txt", "", ["행사 진행 회의".encode()]),
                                         FolderFile("견적/음향.txt", "", ["음향 견적".encode()])])
    app.settle()
    assert place(app, fid)["roll_id"] == "cat_work"
    assert app.c.list_documents.execute("active")["total"] == 1


def test_내_모음과_저장_요청은_기본_통과_따로(app):
    a = app.put_text("Java 추상클래스 개념 정리", key="a")["document_id"]
    app.settle()
    col = app.c.create_roll.execute("발표용 프로젝트")["roll_id"]
    app.c.place.execute(a, {"kind": "roll", "id": col}, None, "add")
    shelf = app.c.list_rolls.execute("recent")
    assert col not in [x["roll_id"] for x in shelf["items"]] and col in [x["roll_id"] for x in shelf["collections"]]
    assert place(app, a)["roll_id"] == "cat_dev"
    targets = {x["roll_id"] for x in app.c.list_rolls.execute("targets")["items"]}
    assert {"cat_dev", col} <= targets and "roll_unsorted" not in targets


def test_분류_중·근거_부족·판단_실패를_구별(app):
    app.ai.categories = lambda doc: (_ for _ in ()).throw(ValueError("형식 오류"))
    a = app.put_text("Java 추상클래스 개념 정리", key="f")["document_id"]
    app.settle()
    assert app.c.get_document.execute(a)["classify_state"] == "classifying"  # 자동 재시도 예정(CAT20-02)
    for _ in range(3):  # 30초 간격 재시도를 다 쓰면 ‘분석 실패 · 재시도’
        app.clock.advance(seconds=31)
        app.settle()
    assert app.c.get_document.execute(a)["classify_state"] == "failed"
    app.ai.categories = purpose_rule
    app.c.reanalyze.execute(a, "classify")
    app.settle()
    assert app.c.get_document.execute(a)["classify_state"] == "sorted"
    app.c.ai_control.pause()
    b = app.put_text("제주 여행 일정표", key="p")["document_id"]
    n = app.ai.calls.count("categorize")
    app.settle()
    assert app.ai.calls.count("categorize") == n  # 일시 중지 중 판단 호출 없음
    assert app.c.get_document.execute(b)["classify_state"] in ("summarizing", "classifying")


def legacy(app):
    """예전 방식 자료실: 세부 주제 통(kind=topic)에 자동 소속 + 확정 소속 하나."""
    now = app.c.deps.now()
    docs = [app.put_text(t, key=f"L{i}")["document_id"] for i, t in enumerate(["Java 추상클래스 개념 정리", "학교 축제 행사 진행 견적서", "몬스테라 메모"])]
    app.settle()
    with app.c.deps.db.uow() as tx:
        tx.x("DELETE FROM memberships WHERE roll_id IN (SELECT id FROM rolls WHERE kind='category')")
        tx.x("DELETE FROM category_decisions")
        for rid, name in (("old_java", "Java GUI"), ("old_fest", "학교 축제"), ("old_mine", "내가 고른 주제")):
            tx.insert("rolls", {"id": rid, "name": name, "norm_name": name, "kind": "topic", "created_at": now})
        for rid, did, st in (("old_java", docs[0], "auto"), ("old_fest", docs[1], "auto"), ("old_mine", docs[2], "confirmed")):
            tx.insert("memberships", {"id": str(uuid.uuid4()), "roll_id": rid, "document_id": did, "state": st, "origin": "classifier" if st == "auto" else "user",
                                      "created_at": now, "updated_at": now})
    return docs


def test_기존_자료_전환은_미리보기_후_적용하고_두_번_돌려도_보존(app):
    docs = legacy(app)
    assert placement.conversion_preview(app.c.deps)["pending"] == 3
    with app.c.deps.db.uow() as tx:
        tx.x("INSERT INTO settings(key, value) VALUES ('category_prepare', 'true') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
    from inkwell.extraction.application import reclassify
    reclassify(app.c.deps, set())  # 기존 요약·태그·추출문으로 판단만(전환 전에는 예전 통 소속 그대로)
    pre = placement.conversion_preview(app.c.deps)
    assert pre["pending"] == 0 and pre["by_old_roll"]["Java GUI"] == {"개발·기술": 1} and pre["by_old_roll"]["학교 축제"] == {"업무·프로젝트": 1}
    assert app.val("SELECT COUNT(*) FROM memberships WHERE roll_id='old_java'") == 1
    counts = lambda: {k: app.val(f"SELECT COUNT(*) FROM {k}") for k in ("documents", "versions", "annotations", "blobs")}  # noqa: E731
    before, confirmed = counts(), app.val("SELECT COUNT(*) FROM memberships WHERE state='confirmed'")
    r1 = placement.apply_conversion(app.c.deps, placement.conversion_preview(app.c.deps)["signature"])
    snap = (app.val("SELECT COUNT(*) FROM memberships"), app.val("SELECT COUNT(*) FROM rolls WHERE deleted_at IS NULL"))
    placement.apply_conversion(app.c.deps, placement.conversion_preview(app.c.deps)["signature"])  # 다시 실행
    assert (app.val("SELECT COUNT(*) FROM memberships"), app.val("SELECT COUNT(*) FROM rolls WHERE deleted_at IS NULL")) == snap
    assert counts() == before and app.val("SELECT COUNT(*) FROM memberships WHERE state='confirmed'") == confirmed
    assert r1["to_collections"] == 1 and app.val("SELECT kind FROM rolls WHERE id='old_mine'") == "purpose"
    assert app.val("SELECT deleted_at FROM rolls WHERE id='old_java'") is not None
    assert place(app, docs[0])["roll_id"] == "cat_dev" and place(app, docs[1])["roll_id"] == "cat_work"
    assert app.val("SELECT COUNT(*) FROM memberships WHERE roll_id='cat_dev' AND document_id=?", docs[0]) == 1
