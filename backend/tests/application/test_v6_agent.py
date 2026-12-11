"""2026-12-07 ‘AI에게 요청’: 모델 계획(steps) → 서버가 기존 기능을 이어 실행. 모델 응답은 ScriptedAi로 주입(문장별 전용 처리 없음을 확인하려고
같은 계획 모양을 서로 다른 주제·조건으로 돌린다)."""
import uuid

import pytest

from inkwell.folders.application import FolderFile
from inkwell.shared.kernel import Conflict
from support.harness import App


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path)
    a.plan_for = {}
    a.ai.plans = lambda text, ctx: a.plan_for[text](ctx) if callable(a.plan_for[text]) else a.plan_for[text]
    return a


def folder(app, name, files, mtime="2025-05-01T00:00:00+00:00"):
    fid = app.c.create_folder.execute(str(uuid.uuid4()), name)["document_id"]
    app.c.add_folder_files.execute(fid, [FolderFile(p, "", [b], mtime) for p, b in files])
    return fid


def ask(app, text, plan, posting=None):
    app.plan_for[text] = plan
    r = app.c.runs.start(str(uuid.uuid4()), text, posting_session_id=posting, mode="plan")
    app.w.drain(50)
    return app.c.runs.get(r["run_id"])


def counts(app):
    out = {t: app.val(f"SELECT COUNT(*) FROM {t}") for t in ("documents", "memberships", "folder_entries")}
    out["rolls"] = app.val("SELECT COUNT(*) FROM rolls WHERE deleted_at IS NULL")
    out["saved"] = app.val("SELECT COUNT(*) FROM saved_requests WHERE deleted=0")
    return out


def test_폴더를_통에_연결하고_되돌리기(app):
    f1 = folder(app, "학교 축제 2025", [("부스/배치도.txt", b"a"), ("회의록.txt", b"b")])
    f2 = folder(app, "학교 축제 공연", [("큐시트.txt", b"c")])
    folder(app, "제빵", [("레시피.txt", b"d")])
    before = counts(app)
    run = ask(app, "학교 축제 폴더를 포트폴리오에 넣어줘", {"steps": [{"op": "find", "what": "folder", "terms": ["학교 축제"]}, {"op": "collect", "roll": "포트폴리오"}], "change": True})
    assert run["status"] == "succeeded", run
    res = run["result"]
    assert {d["document_id"] for d in res["documents"]} == {f1, f2} and all(d["kind"] == "folder" for d in res["documents"])
    roll = app.roll_named("포트폴리오")
    assert sorted(app.members(roll["id"])) == sorted([f1, f2])
    after = counts(app)
    assert after["documents"] == before["documents"] and after["folder_entries"] == before["folder_entries"]  # 낱개 등록 없음
    assert [s["op"] for s in res["steps"]] == ["find", "collect"] and res["changes"]["roll"]["added"]
    u = app.c.runs.undo(run["run_id"])
    assert u["removed_count"] == 2 and u["roll_cleaned"]
    assert counts(app) == before


def test_같은_이름_폴더가_여럿이면_한_번_묻는다(app):
    a = folder(app, "학교 축제", [("x.txt", b"1")])
    b = folder(app, "학교 축제", [("y.txt", b"2")])
    run = ask(app, "학교 축제 폴더 포트폴리오에 담아", {"steps": [{"op": "find", "what": "folder", "terms": ["학교 축제"]}, {"op": "collect", "roll": "포트폴리오"}], "change": True})
    assert run["status"] == "needs_input" and run["needs"]["kind"] == "pick"
    assert {o.get("document_id") for o in run["needs"]["options"]} >= {a, b}
    assert app.roll_named("포트폴리오") is None  # 답하기 전에는 아무것도 바꾸지 않는다
    app.c.runs.resolve(run["run_id"], f"pick:{b}")
    app.w.drain(50)
    run = app.c.runs.get(run["run_id"])
    assert run["status"] == "succeeded" and app.members(app.roll_named("포트폴리오")["id"]) == [b]


def test_조회는_자료실을_바꾸지_않는다(app):
    folder(app, "웹 프로젝트", [("index.html", b"<p>")])
    before = counts(app)
    run = ask(app, "웹 프로젝트 폴더 있어?", {"steps": [{"op": "find", "what": "folder", "any_terms": ["웹", "web"]}], "change": False})
    assert run["status"] == "succeeded" and run["result"]["total"] == 1 and not run["result"]["changed"]
    assert counts(app) == before
    with pytest.raises(Conflict):
        app.c.runs.undo(run["run_id"])


def test_기간과_폴더_안_형식을_함께_적용해_모으기(app):
    web_ppt = folder(app, "웹 쇼핑몰 프로젝트", [("발표/최종.pptx", b"p"), ("src/app.js", b"j")], mtime="2025-06-01T00:00:00+00:00")
    folder(app, "웹 블로그 프로젝트", [("src/main.js", b"k")], mtime="2025-06-01T00:00:00+00:00")  # 발표자료 없음
    folder(app, "웹 예전 프로젝트", [("slides.pptx", b"q")], mtime="2023-03-01T00:00:00+00:00")  # 작년 아님
    folder(app, "요리 모임", [("발표.pptx", b"r")], mtime="2025-06-01T00:00:00+00:00")  # 웹 아님
    plan = {"steps": [{"op": "find", "what": "folder", "any_terms": ["웹", "web"], "period": "작년", "period_basis": "made", "contains": ["slide"]},
                      {"op": "collect", "roll": "발표용 프로젝트"}], "change": True}
    run = ask(app, "작년 웹 프로젝트 중 발표자료 있는 것만 발표용 프로젝트에 모아줘", plan)
    assert run["status"] == "succeeded", run
    assert app.members(app.roll_named("발표용 프로젝트")["id"]) == [web_ppt]
    assert "발표/최종.pptx" in run["result"]["documents"][0]["matched_files"]
    assert "0개" not in run["result"]["steps"][0]["detail"].split("→")[-1]


def test_수정본_비교에서_금액이_바뀐_것만(app):
    q = app.put_file("무대 견적서.txt", "무대 견적서\n음향 장비 대여 500,000원\n조명 300,000원".encode())["document_id"]
    app.put_file("무대 견적서 v2.txt", "무대 견적서\n음향 장비 대여 650,000원\n조명 300,000원".encode(), document_id=q)
    s = app.put_file("간식 견적서.txt", "간식 견적서\n떡 100,000원".encode())["document_id"]
    app.put_file("간식 견적서 v2.txt", "간식 견적서 (오타 수정)\n떡 100,000원".encode(), document_id=s)
    app.settle()
    plan = {"steps": [{"op": "find", "what": "file", "terms": ["견적서"], "period": "이번 달", "has_versions": True}, {"op": "versions", "only": "amount"}]}
    run = ask(app, "이번 달 견적서 중 금액 바뀐 거 차이 보여줘", plan)
    assert run["status"] == "succeeded", run
    cmp = run["result"]["comparisons"]
    assert [c["document_id"] for c in cmp] == [q]
    it = cmp[0]["items"][0]
    assert "650,000" in it["after"] and "500,000" in it["before"] and it["where"]


def test_방금_요청을_버튼으로_저장하고_다시_실행_되돌리기(app):
    f = folder(app, "학교 축제", [("x.txt", b"1")])
    first = ask(app, "학교 축제 폴더 찾아줘", {"steps": [{"op": "find", "what": "folder", "terms": ["학교 축제"]}]})
    run = ask(app, "방금 요청을 ‘지원 자료 찾기’ 버튼으로 저장해줘", {"steps": [{"op": "save", "name": "지원 자료 찾기", "which": "previous"}], "change": True})
    assert run["status"] == "succeeded"
    saved = app.c.saved.list()
    assert [s["name"] for s in saved] == ["지원 자료 찾기"] and saved[0]["text"] == first["text"]
    f2 = folder(app, "학교 축제 사진", [("p.jpg", b"img")])  # 저장 뒤 새 자료 → 다시 실행하면 그 시점 자료로
    r = app.c.runs.start(str(uuid.uuid4()), saved_request_id=saved[0]["id"])
    app.w.drain(50)
    again = app.c.runs.get(r["run_id"])
    assert again["status"] == "succeeded" and {d["document_id"] for d in again["result"]["documents"]} == {f, f2}
    app.c.runs.undo(run["run_id"])
    assert app.c.saved.list() == []


def test_휴지통으로_보내고_되돌리기_영구삭제는_하지_않음(app):
    x = app.put_file("오래된 메모.txt", "버릴 메모".encode())["document_id"]
    app.settle()
    run = ask(app, "오래된 메모 휴지통에 넣고 영구 삭제해줘", {"steps": [{"op": "find", "terms": ["오래된 메모"]}, {"op": "trash"}, {"op": "purge"}], "change": True})
    assert run["status"] == "succeeded"
    assert app.val("SELECT visibility FROM documents WHERE id=?", x) == "trash"
    assert any("영구 삭제" in m for m in run["result"]["missing"])
    app.c.runs.undo(run["run_id"])
    assert app.val("SELECT visibility FROM documents WHERE id=?", x) == "active"


def test_없거나_조건에서_빠지면_이유를_알려준다(app):
    folder(app, "웹 프로젝트", [("a.js", b"1")], mtime="2025-06-01T00:00:00+00:00")
    run = ask(app, "작년 웹 프로젝트 중 발표자료 있는 것", {"steps": [{"op": "find", "what": "folder", "terms": ["웹"], "contains": ["slide"]}]})
    assert run["result"]["total"] == 0 and any("발표자료" in m for m in run["result"]["missing"])


def test_영문_낱말은_경로에서_낱말_경계로만_맞춘다(app):
    from inkwell.agent.application import path_has
    assert path_has("src/web/index.html", "web") and not path_has("src/WebView.kt", "web") and not path_has("ui/AppTabs.kt", "ppt")
    proj = folder(app, "안드로이드 앱", [("ui/AppTabs.kt", b"x"), ("ui/WebView.kt", b"y")], mtime="2025-06-01T00:00:00+00:00")
    run = ask(app, "web 폴더 중 PPT 있는 것", {"steps": [{"op": "find", "what": "folder", "terms": ["web"], "contains": ["slide"]}]})
    assert run["result"]["total"] == 0 and proj not in [d["document_id"] for d in run["result"]["documents"]]


def test_한글_영문_표기가_달라도_찾는다(app):
    w = folder(app, "웹 쇼핑몰 프로젝트", [("발표/최종.pptx", b"p")], mtime="2025-06-01T00:00:00+00:00")
    run = ask(app, "web 폴더 중 PPT 있는 것", {"steps": [{"op": "find", "what": "folder", "terms": ["web"], "contains": ["slide"]}]})
    assert [d["document_id"] for d in run["result"]["documents"]] == [w]


def test_이어진_찾기는_합친다(app):
    a = app.put_file("김찬민 이력서.txt", "이력서 React".encode())["document_id"]
    b = app.put_file("포트폴리오 쇼핑몰.txt", "포트폴리오 React".encode())["document_id"]
    app.settle()
    run = ask(app, "이력서랑 포트폴리오 찾아줘", {"steps": [{"op": "find", "terms": ["이력서"]}, {"op": "find", "terms": ["포트폴리오"]}]})
    assert {d["document_id"] for d in run["result"]["documents"]} == {a, b}


def test_문장의_형식_낱말을_조건에_보탠다(app):
    w = folder(app, "웹 쇼핑몰 프로젝트", [("발표/최종.pptx", b"p")], mtime="2025-06-01T00:00:00+00:00")
    folder(app, "웹 블로그 프로젝트", [("src/main.js", b"k")], mtime="2025-06-01T00:00:00+00:00")
    run = ask(app, "지난해 web 폴더 중 PPT 들어있는 거", {"steps": [{"op": "find", "what": "folder", "terms": ["web"], "period": "작년", "period_basis": "made"}]})
    assert [d["document_id"] for d in run["result"]["documents"]] == [w] and any("발표자료" in m for m in run["result"]["missing"])


def test_공고에_맞는_이력서와_포트폴리오를_요건과_근거로(app):
    cv = app.put_file("김찬민 이력서.txt", "김찬민 이력서\n기술: React, TypeScript\n프로젝트: 웹 쇼핑몰".encode())["document_id"]
    pf = app.put_file("포트폴리오 쇼핑몰.txt", "포트폴리오\nREST API 연동, React 컴포넌트 설계".encode())["document_id"]
    app.put_file("제빵 메모.txt", "버터롤 발효".encode())
    app.settle()
    m = app.c.postings.analyze("pk-agent", "역할: 프론트엔드\n필수: React, TypeScript\n우대: REST API 연동 경험")
    app.w.drain(10)
    plan = {"steps": [{"op": "find", "terms": ["이력서", "포트폴리오"]}, {"op": "match"}]}
    run = ask(app, "이 공고에 맞는 이력서와 포트폴리오 추천 이유", plan, posting=m["match_id"])
    assert run["status"] == "succeeded", run
    picks = {p["document_id"]: p for p in run["result"]["posting"]["picks"]}
    assert set(picks) == {cv, pf}
    assert "필수 React" in picks[cv]["reasons"] and "필수 TypeScript" in picks[cv]["reasons"]
    assert "우대 REST API" in picks[pf]["reasons"]  # 라벨은 기술명, 문장은 근거에
    assert counts(app)["memberships"] == app.val("SELECT COUNT(*) FROM memberships")  # 조회만


def test_폴더_찾기의_형식은_안에_든_파일_형식(app):
    w = folder(app, "웹 쇼핑몰 프로젝트", [("발표/최종.pptx", b"p")], mtime="2025-06-01T00:00:00+00:00")
    folder(app, "웹 블로그 프로젝트", [("src/main.js", b"k")], mtime="2025-06-01T00:00:00+00:00")
    run = ask(app, "작년 웹 폴더 PPT", {"steps": [{"op": "find", "what": "folder", "terms": ["web"], "kinds": ["slide"], "period": "작년", "period_basis": "made"}]})
    assert [d["document_id"] for d in run["result"]["documents"]] == [w]


def test_폴더_여러_개를_새_폴더로_모으기_다시_실행해도_중복_없음_되돌리기(app):
    a = folder(app, "축제 사진", [("1.jpg", b"a"), ("2.jpg", b"b")])
    b = folder(app, "축제 회의록", [("회의.txt", b"c")])
    keep = folder(app, "학교 축제 기획", [("기획.txt", b"d")])
    total = app.c.list_documents.execute("active")["total"]
    plan = {"steps": [{"op": "find", "what": "folder", "terms": ["축제"], "any_terms": []}, {"op": "group", "name": "축제 자료 모음"}], "change": True}
    plan["steps"][0]["terms"] = ["축제 사진"]
    plan2 = {"steps": [{"op": "find", "what": "folder", "any_terms": ["축제 사진", "축제 회의록"]}, {"op": "group", "name": "축제 자료 모음"}], "change": True}
    run = ask(app, "축제 사진이랑 회의록 폴더를 ‘축제 자료 모음’ 새 폴더에 모아줘", plan2)
    assert run["status"] == "succeeded", run
    g = run["result"]["changes"]["grouped"]
    lst = app.c.list_documents.execute("active")
    assert lst["total"] == total - 2 + 1, (run["result"]["steps"], lst["total"])
    assert keep in [d["document_id"] for d in lst["items"]]
    top = app.c.browse_folder.execute(g["folder_id"])
    assert [d["name"] for d in top["dirs"]] == ["축제 사진", "축제 회의록"] and top["stats"]["files"] == 3
    assert app.c.open_folder_file.execute(g["folder_id"], "축제 회의록/회의.txt")[0] == b"c"
    again = ask(app, "축제 사진이랑 회의록 폴더를 ‘축제 자료 모음’ 새 폴더에 모아줘!", plan2)
    assert not again["result"]["changed"] and app.c.list_documents.execute("active")["total"] == total - 1  # 중복 없음
    app.c.runs.undo(run["run_id"])
    lst = app.c.list_documents.execute("active")
    assert lst["total"] == total and {a, b} <= {d["document_id"] for d in lst["items"]}
