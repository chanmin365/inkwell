"""2026-12-07: 폴더 하나 = 자료 한 건(폴더 카드). 3,000개짜리 폴더(하위 폴더·같은 이름 파일) 검수 + 예전 낱개 자료 묶기."""
import uuid

import pytest

from inkwell.catalog.application import CaptureItem
from inkwell.folders.application import FolderFile
from inkwell.shared.kernel import Invalid, NotInScope
from support.harness import App


@pytest.fixture
def app(tmp_path):
    return App(tmp_path)


def big_folder(n=3000):
    """Korean Language/수업/NN주차/메모.txt 처럼 하위 폴더마다 같은 이름 파일이 있는 3,000개."""
    files = []
    for i in range(n):
        week, kind = i // 100, ("수업" if i % 2 else "과제")
        name = "메모.txt" if i % 100 < 2 else f"{i:04d}.txt"
        files.append((f"{kind}/{week:02d}주차/{name}", f"{kind} {week}주차 파일 {i}".encode()))
    return files


def upload(app, root, files, rid=None, batch=10):
    rid = rid or str(uuid.uuid4())
    fid = app.c.create_folder.execute(rid, root)["document_id"]
    res = []
    for k in range(0, len(files), batch):
        res += app.c.add_folder_files.execute(fid, [FolderFile(p, "text/plain", [b]) for p, b in files[k:k + batch]])
    return fid, res


def test_3000개_폴더는_카드_하나_작업_0개_구조_그대로(app):
    app.put_file("다른자료.txt", "기존 자료".encode()); app.settle()
    before_docs = app.c.list_documents.execute("active")["total"]
    before_jobs = app.val("SELECT COUNT(*) FROM jobs")
    files = big_folder()
    fid, res = upload(app, "Korean Language", files)
    assert len(res) == 3000 and all(r["status"] == "saved" for r in res)
    lst = app.c.list_documents.execute("active")
    assert lst["total"] == before_docs + 1  # 메인·전체 자료 수는 +1
    card = [d for d in lst["items"] if d["document_id"] == fid][0]
    assert card["kind"] == "folder" and card["folder"]["files"] == 3000 and card["summary"].startswith("파일 3,000개")
    # 2026-12-10: 폴더 카드 한 장의 대표 위치(고정 카테고리) 판단 작업 하나만. 하위 파일 3,000개에는 작업이 없다
    assert app.val("SELECT COUNT(*) FROM jobs") == before_jobs + 1 and app.val("SELECT COUNT(*) FROM jobs WHERE stage='classify' AND status='queued'") == 1
    app.settle()
    assert app.val("SELECT COUNT(*) FROM jobs") == before_jobs + 1
    # 원래 구조: 루트 → 수업 → 01주차 → 메모.txt
    top = app.c.browse_folder.execute(fid)
    assert [d["name"] for d in top["dirs"]] == ["과제", "수업"] and top["files"] == []
    assert sum(d["files"] for d in top["dirs"]) == 3000
    lesson = app.c.browse_folder.execute(fid, "수업")
    assert len(lesson["dirs"]) == 30 and lesson["breadcrumbs"][-1] == {"name": "수업", "dir": "수업"}
    wk = app.c.browse_folder.execute(fid, "수업/00주차")
    assert "메모.txt" in [f["name"] for f in wk["files"]]
    data, mime, name = app.c.open_folder_file.execute(fid, "수업/00주차/메모.txt")
    data2, _, _ = app.c.open_folder_file.execute(fid, "과제/00주차/메모.txt")
    assert name == "메모.txt" and data != data2 and data.decode().startswith("수업 0주차")  # 같은 이름도 경로로 구분
    # 폴더 안 이름 찾기: 폴더 전체에서
    found = app.c.browse_folder.execute(fid, q="메모")["files"]
    assert len(found) == 60 and {f["path"].split("/")[0] for f in found} == {"수업", "과제"}
    # 전체 검색: 폴더 이름으로 폴더 카드가 나오고, 안의 파일 이름으로는 낱개 자료가 나오지 않는다
    assert [h["document_id"] for h in app.c.search.execute("Korean Language")["hits"]] == [fid]
    assert not [h for h in app.c.search.execute("0123")["hits"]]


def test_다시_보내도_중복_없음_경로_검사(app):
    fid, _ = upload(app, "K", [("a/x.txt", b"1"), ("b/x.txt", b"2")], rid="r1")
    fid2, res = upload(app, "K", [("a/x.txt", b"1")], rid="r1")  # 같은 요청 키로 이어 올리기
    assert fid2 == fid and res[0]["status"] == "existing"
    assert app.c.add_folder_files.execute(fid, [FolderFile("../밖.txt", "", [b"x"])])[0]["status"] == "failed"
    with pytest.raises(Invalid):
        app.c.create_folder.execute("r2", "a/b")


def test_폴더_휴지통_영구삭제는_같은_원본을_쓰는_다른_자료를_남긴다(app):
    other = app.put_file("공유.txt", b"same-bytes")
    fid, _ = upload(app, "F", [("공유.txt", b"same-bytes"), ("혼자.txt", b"only-here")])
    app.c.trash.execute(fid)
    assert fid not in [d["document_id"] for d in app.c.list_documents.execute("active")["items"]]
    with pytest.raises(NotInScope):
        app.c.browse_folder.execute(fid)
    app.c.purge.execute(fid, True)
    assert app.val("SELECT COUNT(*) FROM folder_entries") == 0
    v = app.val("SELECT current_version_id FROM documents WHERE id=?", other["document_id"])
    assert app.c.open_original.execute(v)[0] == b"same-bytes"


def legacy(app, root, files, rid):
    """예전 방식: 폴더 안 파일마다 낱개 자료(captures.source_path에 루트 포함 경로)."""
    return [app.c.capture.execute(rid, [CaptureItem(f"k{i}", "file", "drop", filename=p.rsplit("/", 1)[-1], chunks=[b], source_path=f"{root}/{p}")])[0].document_id
            for i, (p, b) in enumerate(files)]


def test_예전에_낱개로_들어온_폴더를_기록으로_확인해_묶고_되돌리기(app):
    files = [("수업/1주차.txt", "자음 모음".encode()), ("수업/메모.txt", "수업 메모".encode()), ("과제/메모.txt", "과제 메모".encode()), ("과제/과제1.txt", "받침".encode())]
    ids = legacy(app, "Korean Language", files, "old-rid")
    keep = app.put_file("따로.txt", "따로 올린 자료".encode())
    # 같은 바이트를 따로 또 올린 자료 → 출처가 둘이라 묶지 않음
    app.put_file("1주차.txt", "자음 모음".encode())
    v = app.val("SELECT current_version_id FROM documents WHERE id=?", ids[1])
    app.c.annotate.create(v, "수업 메모에 단 내 메모")
    app.settle()
    jobs_before = app.val("SELECT COUNT(*) FROM jobs WHERE status='queued'")
    cand = app.c.merge_candidates.execute()["items"]
    assert [c["root"] for c in cand] == ["Korean Language"]
    c = cand[0]
    assert c["mergeable"] == 3 and c["unclear_count"] == 1 and "다른 경로나 다른 업로드" in c["unclear"][0]["reason"]
    assert [r["request_id"] for r in c["requests"]] == ["old-rid"]
    with pytest.raises(Invalid):
        app.c.merge_folder.execute("Korean Language", None, False)
    total = app.c.list_documents.execute("active")["total"]
    r = app.c.merge_folder.execute("Korean Language", ["old-rid"], True)
    assert r["folded"] == 3 and r["unclear_count"] == 1
    after = app.c.list_documents.execute("active")
    assert after["total"] == total - 3 + 1  # 3개가 폴더 카드 1개로
    assert keep["document_id"] in [d["document_id"] for d in after["items"]]
    # 원본·메모 보존: 자료는 지우지 않고 숨김, 폴더 안에서 열린다
    assert app.val("SELECT COUNT(*) FROM documents WHERE visibility='folded'") == 3
    fid = r["document_id"]
    assert app.c.open_folder_file.execute(fid, "과제/메모.txt")[0] == "과제 메모".encode()
    memo = [f for f in app.c.browse_folder.execute(fid, "수업")["files"] if f["name"] == "메모.txt"][0]
    assert memo["source_document_id"] == ids[1] and memo["notes"] == ["수업 메모에 단 내 메모"]
    app.settle()
    assert not app.q("SELECT 1 FROM jobs j JOIN versions v ON v.id=j.version_id JOIN documents d ON d.id=v.document_id WHERE d.visibility='folded' AND j.status IN ('queued','running')")
    # 되돌리기
    app.c.unfold_folder.execute(fid, True)
    assert app.c.list_documents.execute("active")["total"] == total
    assert app.val("SELECT COUNT(*) FROM documents WHERE visibility='folded'") == 0


def test_경로_기록이_없으면_묶지_않고_이유를_알려준다(app):
    ids = legacy(app, "P", [("a.txt", b"1"), ("b.txt", b"2")], "rid-x")
    app.c.capture.execute("rid-x", [CaptureItem("plain", "file", "drop", filename="c.txt", chunks=[b"3"])])  # 같은 요청, 경로 없음
    c = app.c.merge_candidates.execute()["items"][0]
    assert c["mergeable"] == 2 and any("source_path" in u["reason"] for u in c["unclear"])
