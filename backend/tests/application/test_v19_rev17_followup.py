"""2026-12-10 수정본·처리함 v17 후속(REV17-01~04). 임시 SQLite + 합성 DOCX로 실제 파서·후보·비교·확정 경로를 지난다.
(01의 ‘더 보기’ 화면 동작은 8081 브라우저로 확인)"""
import pytest

from application.test_v15_revision_link import COMMON, build, new_docx, old_docx
from application.test_v17_revision_fixes import pair, state
from inkwell.shared.kernel import Conflict
from inkwell.versions.application import CompareVersions
from support.harness import App


@pytest.fixture
def app(tmp_path):
    return App(tmp_path)


def accept(app, cid):
    v = app.c.version_candidates.get(cid)
    return app.c.version_candidates.decide(cid, "accept_keep", v["old"]["version_id"], v["token"])


def seg_text(app, sid):
    return app.val("SELECT raw_text FROM segments WHERE id=?", sid)


# ───────────── REV17-01 변경점 60개 초과 ─────────────
def test_변경점이_66개를_넘어도_61번째_이후의_수정·삭제까지_양쪽_근거로_열린다(app):
    keep = [f"유지 문단 {i}: 자카르타 매장 {i}호점의 운영 기록을 그대로 둔다." for i in range(6)]
    old = [("p", t) for t in keep] + [("p", "가격 정책: 떡볶이 1인분은 2만 루피아로 정한다."), ("p", "삭제될 문단: 옛 전단지 배포 계획은 폐기한다.")]
    new = ([("p", f"추가 {i}번 항목 — 수라바야 시장 조사 메모 {i * 7}건 정리") for i in range(64)] + [("p", t) for t in keep]
           + [("p", "가격 정책: 떡볶이 1인분은 2만5천 루피아로 정한다.")])
    o = app.put_file("대량변경 원본.docx", build(old, [["항목", "금액"], ["초기 투자", "8억"]]))["document_id"]
    n = app.put_file("대량변경 수정.docx", build(new, [["항목", "금액"], ["초기 투자", "8억"]]))["document_id"]
    app.settle()
    ch = app.c.version_candidates.get(app.c.version_candidates.link(o, n)["id"])["compare"]["changes"]
    assert len(ch) >= 66
    tail = ch[60:]
    edit = next(c for c in tail if c["kind"] == "changed")
    assert "2만 루피아" in seg_text(app, edit["left"]["segment_id"]) and "2만5천" in seg_text(app, edit["right"]["segment_id"])
    gone = next(c for c in tail if c["kind"] == "removed")
    assert "옛 전단지" in seg_text(app, gone["left"]["segment_id"]) and not gone.get("right")


# ───────────── REV17-02 이미 다른 문서에 묶인 후보 ─────────────
def test_수정본_파일이_다른_문서의_버전이면_처리함에서_빠지고_열린_화면에서도_확정_불가(app):
    d = app.put_file("원본D.docx", old_docx())["document_id"]
    x = app.put_file("반영본X.docx", new_docx())["document_id"]
    z = app.put_file("반영본Z.docx", build([("p", t) for t in COMMON] + [("p", "Z에만 있는 문장")], [["항목", "금액"], ["초기 투자", "9억"]]))["document_id"]
    app.settle()
    c = app.c.version_candidates.link(d, x)["id"]
    tab = app.c.version_candidates.get(c)  # 오래 열린 탭
    accept(app, app.c.version_candidates.link(x, z)["id"])  # X 문서에 Z가 새 버전으로 → X 파일은 X 문서 이력의 이전 버전
    assert c not in [v["id"] for v in app.c.version_candidates.list()]
    v = app.c.version_candidates.get(c)
    assert v["ready"]["state"] == "blocked" and "버전 이력" in v["ready"]["message"]
    before = state(app, d)
    for t in (tab["token"], v["token"]):
        with pytest.raises(Conflict):
            app.c.version_candidates.decide(c, "accept_keep", v["old"]["version_id"], t)
    assert state(app, d) == before and app.val("SELECT state FROM version_candidates WHERE id=?", c) == "pending"
    assert app.c.version_candidates.decide(c, "separate")["state"] == "separated"  # 정리는 가능


def test_원본_최신본만_바뀐_후보는_새_쌍으로_다시_보고_확정할_수_있다(app):
    d = app.put_file("원본D.docx", old_docx())["document_id"]
    w = app.put_file("반영본W.docx", build([("p", t) for t in COMMON] + [("p", "W 반영 문장")], [["항목", "금액"], ["초기 투자", "8억 루피아"]]))["document_id"]
    x = app.put_file("반영본X.docx", new_docx())["document_id"]
    app.settle()
    c, cw = app.c.version_candidates.link(d, x)["id"], app.c.version_candidates.link(d, w)["id"]
    tab = app.c.version_candidates.get(c)
    accept(app, cw)
    with pytest.raises(Conflict):
        app.c.version_candidates.decide(c, "accept_keep", tab["old"]["version_id"], tab["token"])
    fresh = app.c.version_candidates.get(c)
    assert fresh["ready"]["state"] == "ready" and c in [v["id"] for v in app.c.version_candidates.list()]
    res = app.c.version_candidates.decide(c, "accept_keep", fresh["old"]["version_id"], fresh["token"])
    assert res["state"] == "accepted" and state(app, d)[1] == 3


# ───────────── REV17-03 확정 후 ‘현재와 비교’ ─────────────
def test_확정_전_후보_비교와_확정_후_현재와_비교가_같은_본문·표_변경을_보여준다(app):
    o, n, cid = pair(app)
    before = app.c.version_candidates.get(cid)["compare"]["changes"]
    res = accept(app, cid)
    after = CompareVersions(app.c.deps).execute(res["previous_version_id"], res["current_version_id"])
    assert after["mode"] != "table"  # DOCX 속 표가 본문 변경을 가리지 않음
    assert [(c["kind"], c["text"]) for c in after["changes"]] == [(c["kind"], c["text"]) for c in before]
    kinds = {c["kind"] for c in after["changes"]}
    assert {"moved", "added", "changed"} <= kinds
    texts = " ".join(c["text"] for c in after["changes"])
    assert "8억" in texts and "9억" in texts
    for c in after["changes"]:  # 근거 위치가 각 버전의 구간
        if c.get("left"):
            assert app.val("SELECT version_id FROM segments WHERE id=?", c["left"]["segment_id"]) == res["previous_version_id"]
        if c.get("right"):
            assert app.val("SELECT version_id FROM segments WHERE id=?", c["right"]["segment_id"]) == res["current_version_id"]


# ───────────── REV17-04 비교 확인값 필수 ─────────────
def test_확인값_누락·오래된_세대는_막고_일치할_때만_한_번_반영(app):
    o, n, cid = pair(app)
    v = app.c.version_candidates.get(cid)
    before = state(app, o)
    with pytest.raises(Conflict):  # 누락
        app.c.version_candidates.decide(cid, "accept_keep", v["old"]["version_id"])
    with pytest.raises(Conflict):
        app.c.version_candidates.decide(cid, "accept_keep")
    with app.c.deps.db.uow() as tx:  # 버전 ID는 그대로, 새 파일의 추출 세대만 바뀜
        tx.x("UPDATE versions SET index_generation=index_generation+1 WHERE id=?", v["new"]["version_id"])
    with pytest.raises(Conflict):
        app.c.version_candidates.decide(cid, "accept_keep", v["old"]["version_id"], v["token"])
    assert state(app, o) == before and app.val("SELECT state FROM version_candidates WHERE id=?", cid) == "pending"
    with app.c.deps.db.uow() as tx:
        tx.x("UPDATE versions SET index_generation=index_generation-1 WHERE id=?", v["new"]["version_id"])
    r1 = app.c.version_candidates.decide(cid, "accept_keep", v["old"]["version_id"], v["token"])
    r2 = app.c.version_candidates.decide(cid, "accept_keep", v["old"]["version_id"], v["token"])  # 재전송
    assert r1 == r2 and state(app, o)[1] == 2
