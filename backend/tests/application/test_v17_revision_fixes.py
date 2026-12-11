"""2026-12-10 수정본 재검수 후속: 1) 비교 준비 전 확정 차단 2) 장 이동 구별 3) 최신본 변경 뒤 후보·단서.
(4) 선택 창은 화면 동작이라 8081 브라우저로 확인. 합성 DOCX(python-docx)를 실제 파서·후보·비교·확정 경로로 지난다."""
import pytest

from application.test_v15_revision_link import COMMON, build, new_docx, old_docx
from inkwell.shared.kernel import Conflict
from inkwell.versions.domain import summarize_changes
from support.harness import App


@pytest.fixture
def app(tmp_path):
    return App(tmp_path)


def pair(app):
    o = app.put_file("보고서원본A.docx", old_docx())["document_id"]
    n = app.put_file("전혀다른이름B.docx", new_docx())["document_id"]
    app.settle()
    return o, n, app.c.version_candidates.link(o, n)["id"]


def state(app, o):
    return (app.val("SELECT current_version_id FROM documents WHERE id=?", o), app.val("SELECT COUNT(*) FROM versions WHERE document_id=?", o))


# ───────────── 1. 비교 준비 전 확정 차단 ─────────────
@pytest.mark.parametrize("status,kind", [("running", "processing"), ("queued", "processing"), ("failed", "failed")])
def test_처리_중·실패면_서버가_확정을_막고_이력이_그대로(app, status, kind):
    o, n, cid = pair(app)
    nv = app.val("SELECT current_version_id FROM documents WHERE id=?", n)
    with app.c.deps.db.uow() as tx:
        tx.x("UPDATE versions SET text_status=? WHERE id=?", status, nv)
    v = app.c.version_candidates.get(cid)
    assert v["ready"]["state"] == kind and v["ready"]["message"]
    before = state(app, o)
    with pytest.raises(Conflict):
        app.c.version_candidates.decide(cid, "accept_keep", v["old"]["version_id"], v["token"])
    with pytest.raises(Conflict):  # 토큰 없이 들어온 중복 요청도
        app.c.version_candidates.decide(cid, "accept_keep")
    assert state(app, o) == before and app.val("SELECT state FROM version_candidates WHERE id=?", cid) == "pending"


def test_비교가_끝나면_확정되고_이전_버전은_보존(app):
    o, n, cid = pair(app)
    v = app.c.version_candidates.get(cid)
    assert v["ready"]["state"] == "ready" and v["compare"]["changes"]
    res = app.c.version_candidates.decide(cid, "accept_keep", v["old"]["version_id"], v["token"])
    assert res["previous_version_id"] == v["old"]["version_id"] and state(app, o)[1] == 2


def test_오래_열린_화면의_비교_토큰이면_확정하지_않는다(app):
    o, n, cid = pair(app)
    v = app.c.version_candidates.get(cid)
    with app.c.deps.db.uow() as tx:  # 화면을 연 뒤 새 파일 본문이 다시 추출됨(세대 증가)
        tx.x("UPDATE versions SET index_generation=index_generation+1 WHERE id=?", v["new"]["version_id"])
    with pytest.raises(Conflict):
        app.c.version_candidates.decide(cid, "accept_keep", v["old"]["version_id"], v["token"])
    assert state(app, o)[1] == 1


# ───────────── 2. 장 이동·추가·삭제·수정 구별 ─────────────
def segs(rows):
    return [{"id": f"{tag}{i}", "text": t, "locator": {"kind": "para", "para": i}, "cells": None, "label": f"문단 {i}"} for i, (tag, t) in enumerate(rows, 1)]


def test_순서만_바뀐_문단은_이동_새_문단은_추가_오타·금액은_수정_양쪽_위치가_맞다():
    L = segs([("L", "1. 시장 개요"), ("L", "인도네시아 20대는 매운 간식을 즐긴다."), ("L", "2. 원료 조달"), ("L", "할랄 인증 고추장 원료를 쓴다."),
              ("L", "3. 진출 방식"), ("L", "초기 진출은 푸드코트와 배달앱을 함께 운영한다."), ("L", "옛 홍보안: 전단지 배포"),
              ("L", "부록: 떢볶이 소스 배합표를 첨부한다."), ("L", "초기 투자 | 8억 루피아")])
    R = segs([("R", "3. 진출 방식"), ("R", "초기 진출은 푸드코트와 배달앱을 함께 운영한다."), ("R", "1. 시장 개요"), ("R", "인도네시아 20대는 매운 간식을 즐긴다."),
              ("R", "2. 원료 조달"), ("R", "할랄 인증 고추장 원료를 쓴다."), ("R", "환율 변동에 대비해 수입 계약을 분기 단위로 나눈다."),
              ("R", "부록: 떡볶이 소스 배합표를 첨부한다."), ("R", "초기 투자 | 9억 루피아")])
    ch = summarize_changes(L, R)
    by = lambda k: [c for c in ch if c["kind"] == k]  # noqa: E731
    moved = by("moved")
    assert {c["right"]["segment_id"] for c in moved} == {"R1", "R2"} and {c["left"]["segment_id"] for c in moved} == {"L5", "L6"}
    assert [c["right"]["segment_id"] for c in by("added")] == ["R7"] and "환율" in by("added")[0]["text"]
    assert [c["left"]["segment_id"] for c in by("removed")] == ["L7"]
    changed = [(c["text"], c["left"]["segment_id"], c["right"]["segment_id"]) for c in by("changed")]
    assert any("떢볶이" in t and "떡볶이" in t and (l, r) == ("L8", "R8") for t, l, r in changed)
    assert any("8억" in t and "9억" in t and (l, r) == ("L9", "R9") for t, l, r in changed)
    assert not any("진출 방식" in c["text"] and "환율" in c["text"] for c in ch)  # 엉뚱한 쌍 없음


def test_이동하며_수정한_문단은_두_사실을_함께():
    L = segs([("L", "가 장"), ("L", "첫째 문단은 그대로다."), ("L", "나 장"), ("L", "둘째 문단도 그대로다."), ("L", "다 장"), ("L", "옮길 문단: 매출 목표 30억")])
    R = segs([("R", "다 장"), ("R", "옮길 문단: 매출 목표 42억"), ("R", "가 장"), ("R", "첫째 문단은 그대로다."), ("R", "나 장"), ("R", "둘째 문단도 그대로다.")])
    ch = summarize_changes(L, R)
    assert any(c.get("moved") and "30억" in c["text"] and "42억" in c["text"] and "이동" in c["text"] for c in ch), ch


def test_같은_문장이_반복되면_불확실하다고_표시():
    L = segs([("L", "가"), ("L", "확인 필요"), ("L", "나"), ("L", "확인 필요")])
    R = segs([("R", "나"), ("R", "확인 필요"), ("R", "가"), ("R", "확인 필요")])
    assert any(c.get("ambiguous") for c in summarize_changes(L, R))


def test_실제_DOCX_비교에서_공통_문단은_추가로_보이지_않는다(app):
    o, n, cid = pair(app)
    ch = app.c.version_candidates.get(cid)["compare"]["changes"]
    assert any(c["kind"] == "moved" for c in ch)
    assert not any(c["kind"] == "added" and "초기 진출은 쇼핑몰" in c["text"] for c in ch)
    assert not any(c["kind"] == "changed" and "진출 방식" in c["text"] and "환율" in c["text"] for c in ch)


# ───────────── 3. 최신본 변경 뒤 후보·단서 ─────────────
def test_다른_후보를_먼저_확정하면_남은_후보는_새_쌍_기준이고_예전_비교로는_확정_불가(app):
    o = app.put_file("보고서원본A.docx", old_docx())["document_id"]
    n1 = app.put_file("반영본1.docx", new_docx())["document_id"]
    x = app.put_file("반영본2.docx", build([("p", t) for t in COMMON] + [("p", "두 번째 반영본에만 있는 문장")], [["항목", "금액"], ["초기 투자", "8억 루피아"]]))["document_id"]
    app.settle()
    c1, c2 = app.c.version_candidates.link(o, n1)["id"], app.c.version_candidates.link(o, x)["id"]
    tab1, tab2 = app.c.version_candidates.get(c1), app.c.version_candidates.get(c2)  # 두 탭
    app.c.version_candidates.decide(c1, "accept_keep", tab1["old"]["version_id"], tab1["token"])  # 탭1 먼저 확정
    with pytest.raises(Conflict):  # 탭2는 예전 비교로 확정 불가
        app.c.version_candidates.decide(c2, "accept_keep", tab2["old"]["version_id"], tab2["token"])
    fresh = app.c.version_candidates.get(c2)  # 다시 열면 새 최신본과의 쌍으로 단서·비교 재계산
    assert fresh["old"]["version_id"] != tab2["old"]["version_id"] and fresh["token"] != tab2["token"]
    assert [y for y in fresh["clues"] if "겹침" in y] != [y for y in tab2["clues"] if "겹침" in y]
    assert c1 not in [v["id"] for v in app.c.version_candidates.list()]
