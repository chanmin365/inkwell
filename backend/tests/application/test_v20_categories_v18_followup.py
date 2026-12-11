"""2026-12-10 고정 필름통 v18 독립 QA 후속(CAT18-01~04). 임시 SQLite + 합성 자료 + 모의 모델."""
import threading
import uuid

import pytest

from application.test_v16_categories import app, legacy, place, purpose_rule  # noqa: F401
from application.test_v18_categories_reqa import actual, prepare, snapshot
from inkwell.classification import placement
from inkwell.extraction.application import reclassify
from inkwell.shared.kernel import Conflict


class ChatGptError(Exception):  # 이름으로 판정하는 실제 오류 분류를 흉내(kind=invalid → 판단 실패, 그 밖 → 대기)
    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


class AiUnavailable(Exception):
    pass


def manual(app, doc, roll, rid=None):
    now = app.c.deps.now()
    with app.c.deps.db.uow() as tx:
        tx.insert("memberships", {"id": rid or str(uuid.uuid4()), "roll_id": roll, "document_id": doc, "state": "confirmed", "origin": "user",
                                  "reason": '{"by":"user","how":"add"}', "created_at": now, "updated_at": now})


# ───────────── CAT18-01 본문 추출 불가 ─────────────
def test_추출_불가_파일은_이유와_함께_미분류로_전환을_막지_않고_처리_중은_대기(app):  # noqa: F811
    legacy(app)
    empty = app.c.create_folder.execute("e", "빈 폴더")["document_id"]
    broken = app.put_file("깨진파일.hwp", b"\x00\x01garbage" * 50, key="b")["document_id"]
    app.settle()
    busy = app.put_file("처리중.txt", "여행 일정 메모".encode(), key="q")["document_id"]  # 아직 추출 전(워커 미실행)
    pre = prepare(app)
    assert pre["pending"] == 1  # 처리 중인 자료만 대기(미분류로 확정하지 않음)
    with pytest.raises(Conflict):
        placement.apply_conversion(app.c.deps, pre["signature"])
    app.settle()
    pre = prepare(app)
    assert pre["pending"] == 0 and pre["new_totals"]["미분류"] >= 2
    d = place(app, broken)["decision"]
    assert d["status"] == "unsorted" and "본문을 추출할 수 없어" in d["reason"]
    assert place(app, empty)["decision"]["status"] == "unsorted"
    placement.apply_conversion(app.c.deps, pre["signature"])
    assert place(app, broken)["roll_id"] is None and place(app, busy)["roll_id"] == "cat_life"
    vid = app.val("SELECT current_version_id FROM documents WHERE id=?", broken)
    assert app.val("SELECT blob_id FROM versions WHERE id=?", vid)  # 원본 보관


def test_추출_불가였다가_나중에_본문이_생기면_다시_판단(app):  # noqa: F811
    broken = app.put_file("깨진파일.hwp", b"\x00\x01garbage" * 50, key="b")["document_id"]
    app.settle()
    vid = app.val("SELECT current_version_id FROM documents WHERE id=?", broken)
    reclassify(app.c.deps, {vid})
    assert place(app, broken)["decision"]["status"] == "unsorted"
    with app.c.deps.db.uow() as tx:  # 다시 추출에 성공했다고 가정: 새 세대 구간 + 요약
        tx.x("UPDATE versions SET index_generation=index_generation+1, text_status='succeeded' WHERE id=?", vid)
        g = tx.val("SELECT index_generation FROM versions WHERE id=?", vid)
        tx.x("INSERT INTO segments(id, version_id, stable_key, kind, ordinal, raw_text, norm_text, compact_text, locator, generation) VALUES (?,?,?,?,?,?,?,?,?,?)",
             "seg_re", vid, "p1", "para", 1, "정산 증빙 영수증 묶음", "정산 증빙 영수증 묶음", "정산증빙영수증묶음", '{"kind":"para","para":1}', g)
        tx.x("INSERT OR REPLACE INTO version_profiles(version_id, summary, tags, topics, created_at) VALUES (?,?,?,?,?)", vid, "정산 증빙 자료", "[]", "[]", app.c.deps.now())
    reclassify(app.c.deps, {vid})
    assert place(app, broken)["roll_id"] == "cat_finance"


# ───────────── CAT18-02 재분류 실패 보존 ─────────────
def dev_doc(app):
    a = app.put_text("Java 추상클래스 개념 정리", key="a")["document_id"]
    app.settle()
    assert place(app, a)["roll_id"] == "cat_dev"
    return a


@pytest.mark.parametrize("err", [ChatGptError("invalid"), AiUnavailable("연결 불가")], ids=["오류응답", "연결불가"])
def test_다시_분류가_실패하면_기존_자동_배치와_근거가_남고_실패를_표시(app, err):  # noqa: F811
    a = dev_doc(app)
    before = place(app, a)["decision"]

    def boom(doc):
        raise err
    app.ai.categories = boom
    app.c.reclassify_all.execute()
    app.settle()
    p = place(app, a)
    assert p["roll_id"] == "cat_dev"  # 기존 자동 소속 유지
    assert p["decision"]["reason"] == before["reason"] and p["decision"]["evidence"] == before["evidence"]
    assert p["decision"]["refreshing"]  # 이번 다시 분류는 아직 끝나지 않음
    if isinstance(err, ChatGptError):
        assert "판단 실패" in p["decision"]["retry_error"]
    app.ai.categories = purpose_rule  # 재시도 성공: 예약된 자동 재시도(30초 뒤) 또는 연결 복구 뒤 이어서 판단(CAT20-02: 관계없는 분류 실행은 부르지 않음)
    app.clock.advance(seconds=31)
    app.settle()
    p = place(app, a)
    assert p["roll_id"] == "cat_dev" and not p["decision"]["refreshing"] and not p["decision"]["retry_error"]


def test_다시_분류가_정상으로_근거_부족이면_미분류로_반영하고_사용자_결정은_보존(app):  # noqa: F811
    a = dev_doc(app)
    b = app.put_text("Java 클래스 개념 정리 둘째", key="b")["document_id"]
    c = app.put_text("Java 인터페이스 개념 정리 셋째", key="c")["document_id"]
    app.settle()
    app.c.place.execute(b, {"kind": "roll", "id": "cat_life"}, None, "move")
    app.c.set_membership.execute("cat_dev", c, "excluded")
    app.ai.categories = lambda doc: {"category": "unsorted", "confidence": "low", "reason": "목적 근거 부족", "segment_ids": []}
    app.c.reclassify_all.execute()
    app.settle()
    assert place(app, a)["roll_id"] is None and place(app, a)["decision"]["status"] == "unsorted"
    assert place(app, b)["roll_id"] == "cat_life" and place(app, b)["by_user"]
    assert app.val("SELECT state FROM memberships WHERE document_id=? AND roll_id='cat_dev'", c) == "excluded"


# ───────────── CAT18-03 전환 확인값 ─────────────
def test_확인값_누락·변경_전_확인값은_아무것도_저장하지_않는다(app):  # noqa: F811
    docs = legacy(app)
    pre = prepare(app)
    with pytest.raises(Conflict):
        placement.apply_conversion(app.c.deps)
    with pytest.raises(Conflict):
        placement.apply_conversion(app.c.deps, "")
    app.c.place.execute(docs[0], {"kind": "roll", "id": "cat_life"}, None, "move")
    snap = snapshot(app)
    with pytest.raises(Conflict) as e:
        placement.apply_conversion(app.c.deps, pre["signature"])
    assert e.value.extra["latest"]["signature"] != pre["signature"]  # 화면에 최신 예상치
    assert snapshot(app) == snap and not placement.conversion_preview(app.c.deps)["converted"]


def test_검사와_적용_사이의_수동_이동은_끼어들지_못하고_뒤에_반영된다(app, monkeypatch):  # noqa: F811
    docs = legacy(app)
    pre = prepare(app)
    moved = {}
    real = placement._preview

    def hooked(tx):
        out = real(tx)
        if "t" not in moved:  # 검사 직후 다른 연결에서 수동 이동 시도
            moved["t"] = threading.Thread(target=lambda: app.c.place.execute(docs[0], {"kind": "roll", "id": "cat_finance"}, None, "move"))
            moved["t"].start()
            moved["t"].join(0.3)
            moved["during"] = moved["t"].is_alive()  # 쓰기 잠금 때문에 기다림
        return out
    monkeypatch.setattr(placement, "_preview", hooked)
    placement.apply_conversion(app.c.deps, pre["signature"])
    moved["t"].join(10)
    assert moved["during"]
    assert place(app, docs[0])["roll_id"] == "cat_finance" and place(app, docs[0])["by_user"]  # 이동은 전환 뒤에 그대로 반영
    assert app.val("SELECT COUNT(*) FROM (SELECT document_id, roll_id FROM memberships GROUP BY 1,2 HAVING COUNT(*)>1)") == 0


def test_정상_적용과_재적용은_중복_소속이_없다(app):  # noqa: F811
    legacy(app)
    pre = prepare(app)
    placement.apply_conversion(app.c.deps, pre["signature"])
    snap = snapshot(app)
    placement.apply_conversion(app.c.deps, placement.conversion_preview(app.c.deps)["signature"])
    assert snapshot(app) == snap
    assert app.val("SELECT COUNT(*) FROM (SELECT document_id, roll_id FROM memberships GROUP BY 1,2 HAVING COUNT(*)>1)") == 0


# ───────────── CAT18-04 통별 컷 수 ─────────────
def test_여러_통에_직접_담은_자료는_통마다_1컷으로_예상하고_적용_후와_같다(app, capsys):  # noqa: F811
    docs = legacy(app)
    manual(app, docs[2], "cat_life")
    manual(app, docs[2], "cat_finance")  # 다중 수동 소속
    manual(app, docs[1], "cat_school")  # 단일 수동 소속
    now = app.c.deps.now()
    with app.c.deps.db.uow() as tx:  # 제외 소속
        tx.insert("memberships", {"id": "ex", "roll_id": "cat_dev", "document_id": docs[0], "state": "excluded", "origin": "user", "created_at": now, "updated_at": now})
    before = snapshot(app)
    pre = prepare(app)
    assert pre["roll_cuts"]["생활·취미"] == 1 and pre["roll_cuts"]["금융·행정"] == 1 and pre["roll_cuts"]["학업·학교"] == 1
    assert pre["roll_cuts"]["개발·기술"] == 0 and pre["unsorted_documents"] == 1 and pre["documents"] == 3
    placement.apply_conversion(app.c.deps, pre["signature"])
    after = actual(app)
    assert {k: v for k, v in after.items() if k != "미분류"} == pre["roll_cuts"] and after["미분류"] == pre["unsorted_documents"]
    assert snapshot(app)["confirmed"] == before["confirmed"]  # 수동 소속 보존
    with capsys.disabled():
        print("\n[CAT18-04] 기본 위치별 자료 수", {k: v for k, v in pre["new_totals"].items() if v}, "· 통별 예상 컷", {k: v for k, v in pre["roll_cuts"].items() if v},
              "· 적용 후 선반", {k: v for k, v in after.items() if v})
