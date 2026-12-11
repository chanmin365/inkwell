"""2026-12-08: 수정본 승인 재전송(자료 소실 버그), 수정본 추가·변경점·이전 버전만 휴지통. 모두 합성 자료."""
from support.harness import tok
import threading
import uuid

import pytest

from inkwell.catalog.application import CaptureItem
from inkwell.shared.kernel import Conflict
from support.harness import App

V1 = "졸업 계획\n\n발표일 5월 10일\n\n팀원: 세 명\n\n준비물: 노트북, 포스터"
V2 = "졸업 계획\n\n발표일 5월 17일\n\n팀원: 세 명\n\n준비물: 노트북, 포스터, 시연 영상"
OTHER = "졸업 여행 계획\n\n장소: 부산\n\n예산: 1인 20만 원\n\n숙소는 해운대 근처"


@pytest.fixture
def app(tmp_path):
    return App(tmp_path)


def _cand(app, new_doc):
    rows = app.q("SELECT c.* FROM version_candidates c JOIN versions v ON v.id=c.new_version_id WHERE v.document_id=?", new_doc)
    return rows[0] if rows else None


def _two_versions(app):
    a = app.put_file("졸업계획_v1.txt", V1.encode())
    app.settle()
    b = app.put_file("졸업계획_v2.txt", V2.encode())
    app.settle()
    return a, b


def test_업체명_없는_일반_문서도_추출_직후_수정본_후보가_뜬다(app):
    a, b = _two_versions(app)
    c = _cand(app, b["document_id"])
    assert c and c["old_document_id"] == a["document_id"] and c["state"] == "pending"
    o = app.put_file("졸업계획_여행.txt", OTHER.encode())  # 이름만 비슷한 다른 문서
    app.settle()
    assert not app.q("SELECT 1 FROM version_candidates WHERE new_version_id=?", o["version_id"])


def test_후보는_AI_분석을_기다리지_않는다(app):
    app.ai.down = True
    a, b = _two_versions(app)
    assert _cand(app, b["document_id"])


def test_승인_재전송해도_문서1_버전2_원본_메모_보존(app):
    a, b = _two_versions(app)
    app.c.annotate.create(a["version_id"], "이전 버전 메모")
    c = _cand(app, b["document_id"])
    r1 = app.c.version_candidates.decide(c["id"], "accept", token=tok(app, c["id"]))
    r2 = app.c.version_candidates.decide(c["id"], "accept", token=tok(app, c["id"]))  # 더블클릭·네트워크 재전송
    assert r1 == r2
    assert (app.val("SELECT COUNT(*) FROM documents"), app.val("SELECT COUNT(*) FROM versions")) == (1, 2)
    doc = app.c.get_document.execute(a["document_id"])
    assert doc["current_version_id"] == b["version_id"]  # 발행일이 없어도 사용자가 고른 새 파일이 기본
    for vid in (a["version_id"], b["version_id"]):
        assert app.c.open_original.execute(vid)[0]
    assert [x["body"] for x in app.c.list_segments.execute(a["version_id"])["annotations"]] == ["이전 버전 메모"]


def test_동시_승인도_같은_결과(app):
    a, b = _two_versions(app)
    c = _cand(app, b["document_id"])
    out, errs = [], []

    def go():
        try:
            out.append(app.c.version_candidates.decide(c["id"], "accept", token=tok(app, c["id"])))
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and len({str(x) for x in out}) == 1
    assert (app.val("SELECT COUNT(*) FROM documents"), app.val("SELECT COUNT(*) FROM versions")) == (1, 2)


def test_이미_같은_문서면_삭제나_재병합_없이_처리(app):
    a, b = _two_versions(app)
    c = _cand(app, b["document_id"])
    app.c.version_candidates.decide(c["id"], "accept", token=tok(app, c["id"]))
    with app.c.deps.db.uow() as tx:  # 오래된 상태(예전 버그 경로)를 강제로 재현
        tx.x("UPDATE version_candidates SET state='pending', result=NULL WHERE id=?", c["id"])
        from inkwell.versions.application import pair_token
        nv = tx.one("SELECT * FROM versions WHERE id=(SELECT new_version_id FROM version_candidates WHERE id=?)", c["id"])
        t = pair_token(nv, nv["id"], nv)  # 화면은 이 상태를 후보로 보여주지 않으므로 확인값을 직접 계산
    app.c.version_candidates.decide(c["id"], "accept", token=t)
    assert (app.val("SELECT COUNT(*) FROM documents"), app.val("SELECT COUNT(*) FROM versions")) == (1, 2)


def test_비교_대상이_바뀌면_409(app):
    a, b = _two_versions(app)
    c = _cand(app, b["document_id"])
    app.put_file("졸업계획_v1b.txt", (V1 + "\n\n추가 메모").encode(), document_id=a["document_id"])  # 그사이 기존 문서가 바뀜
    with pytest.raises(Conflict):
        app.c.version_candidates.decide(c["id"], "accept", expected_old_version_id=a["version_id"], token=tok(app, c["id"]))
    assert app.val("SELECT COUNT(*) FROM versions") == 3


def test_수정본_추가_변경점_최신본_이전버전만_휴지통_복원(app):
    a = app.put_file("졸업계획.txt", V1.encode())
    app.settle()
    app.c.annotate.create(a["version_id"], "v1 메모")
    r = app.c.capture.execute(str(uuid.uuid4()), [CaptureItem("f", "file", "drop", filename="새파일.txt", chunks=[V2.encode()], revision_of=a["document_id"])])[0]
    app.settle()
    c = _cand(app, r.document_id)
    assert c and c["old_document_id"] == a["document_id"]
    texts = [x["text"] for x in app.c.version_candidates.get(c["id"])["compare"]["changes"]]
    assert any("발표일" in t and "5월 10일" in t and "5월 17일" in t for t in texts), texts
    res = app.c.version_candidates.decide(c["id"], "accept_trash_old", expected_old_version_id=a["version_id"], token=tok(app, c["id"]))
    assert res["state"] == "accepted"
    doc = app.c.get_document.execute(a["document_id"])
    assert doc["current_version_id"] == r.version_id and [v["version_id"] for v in doc["versions"]] == [r.version_id]
    assert app.val("SELECT title FROM documents WHERE id=?", a["document_id"]) == "새파일"  # 자동 제목은 최신본 파일명으로
    hits = app.c.search.execute("5월 10일")["hits"]
    assert not any(a["version_id"] in str(h) for h in hits)
    holder = next(t for t in app.c.list_documents.execute("trash")["items"] if t.get("version_of") == a["document_id"])
    assert holder["title"].startswith("졸업계획 · 이전 버전")
    app.c.restore.execute(holder["document_id"])
    doc = app.c.get_document.execute(a["document_id"])
    assert {v["version_id"] for v in doc["versions"]} == {a["version_id"], r.version_id} and doc["current_version_id"] == r.version_id
    assert [x["body"] for x in app.c.list_segments.execute(a["version_id"])["annotations"]] == ["v1 메모"]
    assert app.val("SELECT COUNT(*) FROM documents") == 1


def test_같은_바이트는_기존_중복_경로(app):
    a = app.put_file("졸업계획.txt", V1.encode())
    app.settle()
    r = app.c.capture.execute(str(uuid.uuid4()), [CaptureItem("f", "file", "drop", filename="x.txt", chunks=[V1.encode()], revision_of=a["document_id"])])[0]
    assert r.document_id == a["document_id"] and r.version_id == a["version_id"]
    assert not app.q("SELECT 1 FROM version_candidates")
