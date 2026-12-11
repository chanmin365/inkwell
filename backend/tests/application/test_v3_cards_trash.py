"""2026-12-07 개정: 메인 카드 위치, 휴지통 비우기, 휴지통으로 보냈다 되돌리기, 폴더 출처 경로."""
import uuid

import pytest

from inkwell.catalog.application import CaptureItem
from inkwell.shared.kernel import Invalid
from support.harness import App


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path)
    a.ai.summaries = lambda title, segs: {"summary": "자료의 핵심을 정리한 한국어 요약이다. 근거 구간을 함께 둔다.", "segment_ids": [segs[0]["id"]]}

    def prof(doc, known):
        segs = doc["segments"]
        big = "학교 축제" if "축제" in str(doc) else ("Java" if "Java" in str(doc) else None)
        return {"title": doc["title"], "summary": "요약이다.", "ownership": "review",
                **({"primary_topic": {"name": big, "segment_id": segs[0]["id"]}} if big else {})}
    a.ai.profiles = prof
    return a


def card(app, did):
    return app.c.get_document.execute(did)["card_pos"]


def test_카드_위치는_파일별로_저장되고_소속은_그대로(app):
    a = app.put_file("축제.txt", "학교 축제 부스 배치 메모".encode()); app.settle()
    roll = app.roll_named("학교 축제")
    assert card(app, a["document_id"]) is None
    app.c.card_position.execute(a["document_id"], 0.31, 0.62)
    app.c.card_position.execute(a["document_id"], 1.7, -3)  # 화면 밖 값은 0~1로 맞춤
    assert card(app, a["document_id"]) == {"x": 1.0, "y": 0.0}
    app.c.card_position.execute(a["document_id"], 0.31, 0.62)
    lst = app.c.list_documents.execute("active")["items"]
    assert [d["card_pos"] for d in lst if d["document_id"] == a["document_id"]] == [{"x": 0.31, "y": 0.62}]
    assert app.members(roll["id"]) == [a["document_id"]]  # 위치를 바꿔도 소속 그대로
    with pytest.raises(Invalid):
        app.c.card_position.execute(a["document_id"], "왼쪽", 0.2)


def test_휴지통으로_보냈다_되돌리면_위치와_소속이_그대로_그동안은_선반_검색에서_빠짐(app):
    a = app.put_file("축제.txt", "학교 축제 부스 배치 메모".encode()); app.settle()
    roll = app.roll_named("학교 축제")
    app.c.card_position.execute(a["document_id"], 0.2, 0.3)
    app.c.trash.execute(a["document_id"])
    frames = lambda: [f["document_id"] for f in app.c.list_frames.execute(roll["id"])["frames"]]
    assert frames() == []  # 선반(필름통)에서 빠짐
    shelf = {r["roll_id"]: r["count"] for r in app.c.list_rolls.execute("all")["items"]}
    assert shelf[roll["id"]] == 0  # 2026-12-10: 고정 카테고리는 비어도 자리를 지킨다(자료만 빠짐)
    assert app.c.search.execute("부스")["total"] == 0
    app.put_file("다른축제.txt", "학교 축제 음향 견적".encode()); app.settle()  # 휴지통에 있는 동안 재분류가 돌아도
    app.c.restore.execute(a["document_id"]); app.settle()
    assert card(app, a["document_id"]) == {"x": 0.2, "y": 0.3}
    assert a["document_id"] in frames()  # 이전 소속 그대로
    assert app.c.search.execute("부스")["total"] == 1


def test_휴지통_비우기는_휴지통_자료만_지우고_공유_원본과_활성_자료는_보존(app):
    keep = app.put_file("남길자료.txt", "Java 강의 노트".encode())
    t1 = app.put_file("버릴1.txt", "버릴 자료 하나".encode())
    t2 = app.put_file("버릴2.txt", "버릴 자료 둘".encode())
    app.settle()
    keep_blob = app.val("SELECT blob_id FROM versions WHERE document_id=?", keep["document_id"])
    with app.c.deps.db.uow() as tx:  # 버릴2가 남길자료와 같은 원본을 함께 쓰는 경우
        tx.x("UPDATE versions SET blob_id=? WHERE document_id=?", keep_blob, t2["document_id"])
    app.c.trash.execute(t1["document_id"]); app.c.trash.execute(t2["document_id"])
    with pytest.raises(Invalid):
        app.c.empty_trash.execute(False)  # 확인 없이는 지우지 않음(취소와 같음)
    assert app.val("SELECT COUNT(*) FROM documents WHERE visibility='trash'") == 2
    out = app.c.empty_trash.execute(True)
    assert out == {"requested": 2, "purged": 2, "failed": 0, "failures": []}
    assert app.val("SELECT COUNT(*) FROM documents WHERE visibility='trash'") == 0
    assert app.val("SELECT visibility FROM documents WHERE id=?", keep["document_id"]) == "active"
    assert app.val("SELECT COUNT(*) FROM blobs WHERE id=?", keep_blob) == 1  # 공유 원본 보존
    o = app.c.open_original.execute(app.c.get_document.execute(keep["document_id"])["current_version_id"])
    assert o  # 선반에 남은 자료의 원문은 계속 열림


def test_휴지통_비우기_일부_실패해도_나머지는_지우고_건수를_알린다(app, monkeypatch):
    a = app.put_file("a.txt", "하나".encode()); b = app.put_file("b.txt", "둘".encode()); app.settle()
    app.c.trash.execute(a["document_id"]); app.c.trash.execute(b["document_id"])
    real = app.c.empty_trash.purge.execute

    def flaky(did, confirm):
        if did == a["document_id"]:
            raise RuntimeError("디스크 오류(주입)")
        return real(did, confirm)
    monkeypatch.setattr(app.c.empty_trash.purge, "execute", flaky)
    out = app.c.empty_trash.execute(True)
    assert (out["requested"], out["purged"], out["failed"]) == (2, 1, 1)
    assert out["failures"][0]["document_id"] == a["document_id"]


def test_폴더_통째로_가져오기_루트_폴더명까지_출처로_같은_이름도_구분(app):
    rid = str(uuid.uuid4())
    paths = ["Korean Language/수업/1주차.txt", "Korean Language/수업/메모.txt", "Korean Language/과제/메모.txt", "Korean Language/개요.txt"]
    items = [CaptureItem(f"k{i}", "file", "folder", filename=p.split("/")[-1], chunks=[f"한국어 수업 자료 {i}".encode()], source_path=p) for i, p in enumerate(paths)]
    out = app.c.capture.execute(rid, items)
    assert [o.status for o in out] == ["saved"] * 4
    got = sorted(c["source_path"] for o in out for c in app.c.get_document.execute(o.document_id)["captures"])
    assert got == sorted(paths)
    assert len({o.document_id for o in out}) == 4  # 같은 이름 ‘메모.txt’ 두 개도 따로


def test_한꺼번에_들어온_자료의_분류는_한_번으로_합쳐진다(app):
    """실측(12-07): 폴더 하나로 1,000개가 들어오자 자료마다 자료실 전체 재분류가 돌아 DB 잠금이 길어졌다."""
    ids = [app.put_file(f"축제{i}.txt", f"학교 축제 부스 {i}번 메모".encode())["document_id"] for i in range(6)]
    app.settle()
    from inkwell.extraction.application import enqueue
    d = app.c.deps
    with d.db.uow() as tx:  # 폴더 가져오기 직후처럼 분류 작업이 여러 개 줄 서 있는 상태
        for vid in [r["id"] for r in tx.q("SELECT id FROM versions")]:
            enqueue(tx, d, vid, "classify", f"{vid}:bulk")
    app.settle()
    with d.db.read() as tx:
        merged = tx.q("SELECT count(*) n FROM jobs WHERE stage='classify' AND detail LIKE '%merged_into%'")[0]["n"]
        left = tx.q("SELECT count(*) n FROM jobs WHERE stage='classify' AND status NOT IN ('succeeded')")[0]["n"]
    assert merged >= 1 and left == 0
    roll = app.roll_named("학교 축제")
    assert sorted(app.members(roll["id"])) == sorted(ids)  # 합쳐도 모두 같은 통에 들어감
