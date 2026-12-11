"""QA-01(2026-12-08 브라우저 QA): ‘폴더를 찾아 통에 담고, 그 폴더에 PDF가 있는지 확인’에서 확인 단계가 자료실 전체를 다시 찾아
관련 없는 PDF까지 담던 결함. 실제 로컬 모델이 만든 계획 모양(이어진 find 두 개, 둘 다 one=true)을 그대로 재생한다.
바꾸는 대상(폴더 카드)과 확인 근거(안의 PDF 경로)를 분리하고, 담기 단계는 서버에서 대상 범위를 다시 검증한다."""
import uuid

import pytest

from inkwell.folders.application import FolderFile
from support.harness import App

REQ = "QA 은하 웹 프로젝트 폴더를 찾아서 QA 발표 검수 통에 모아줘. 폴더에 PDF 발표자료가 있는 것도 확인해줘."
FAILED_PLAN = {"steps": [  # 테스트판 run_01a255f4…가 실제로 만든 계획
    {"op": "find", "what": "folder", "terms": ["QA", "은하", "웹"], "contains": ["pdf"], "one": True},
    {"op": "find", "what": "file", "terms": ["발표자료"], "kinds": ["pdf"], "one": True},
    {"op": "collect", "roll": "QA 발표 검수 통"}], "change": True}


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path)
    a.plan_for = {}
    a.ai.plans = lambda text, ctx: a.plan_for[text]
    fid = a.c.create_folder.execute(str(uuid.uuid4()), "QA 은하 웹 프로젝트")["document_id"]
    a.c.add_folder_files.execute(fid, [FolderFile(p, "", [b], "2026-12-01T00:00:00+00:00") for p, b in
                                       [("발표/최종발표.pdf", b"%PDF-1.4 fake"), ("src/index.html", b"<p>"), ("README.md", b"# QA")]])
    a.folder_id = fid
    a.pdfs = [a.put_file(f"발표자료 {n}.pdf", b"%PDF-1.4 fake " + str(n).encode(), key=f"p{n}")["document_id"] for n in range(5)]
    a.settle()
    return a


def ask(app, text, plan):
    app.plan_for[text] = plan
    r = app.c.runs.start(str(uuid.uuid4()), text, mode="plan")
    app.w.drain(50)
    return app.c.runs.get(r["run_id"])


def test_전체에서_찾으면_비슷한_PDF가_5개_있다(app):
    run = ask(app, "발표자료 PDF 찾아줘", {"steps": [{"op": "find", "what": "file", "terms": ["발표자료"], "kinds": ["pdf"]}]})
    assert {d["document_id"] for d in run["result"]["documents"]} == set(app.pdfs)  # 범위를 안 지키면 이 5개가 섞인다


def test_실패했던_계획도_폴더_한_장만_담고_PDF는_근거로(app):
    run = ask(app, REQ, FAILED_PLAN)
    assert run["status"] == "succeeded", run
    res = run["result"]
    roll = app.roll_named("QA 발표 검수 통")
    assert app.members(roll["id"]) == [app.folder_id]  # 기존 PDF 소속 추가 0건
    assert [d["document_id"] for d in res["documents"]] == [app.folder_id]
    assert "발표/최종발표.pdf" in res["documents"][0]["matched_files"]
    check = [s for s in res["steps"] if s.get("check")]
    assert check and "발표/최종발표.pdf" in check[0]["detail"] and "앞에서 찾은 1개 안에서만" in check[0]["detail"]
    u = app.c.runs.undo(run["run_id"])
    assert u["removed_count"] == 1 and u["roll_cleaned"] and app.roll_named("QA 발표 검수 통") is None


@pytest.mark.parametrize("text, plan", [
    # 모델이 one·check를 안 붙여도: 앞 대상이 폴더이고 문장이 그 안을 말하면 확인
    ("그 폴더에 발표 PDF가 있는지 보고, 있으면 그 폴더만 발표용 통에 넣어줘.",
     {"steps": [{"op": "find", "what": "folder", "terms": ["은하"]}, {"op": "find", "what": "any", "terms": ["발표"], "kinds": ["pdf"]}, {"op": "collect", "roll": "발표용"}]}),
    # 모델이 check를 붙인 경우
    ("은하 폴더를 발표용 통에 넣고 PDF도 확인",
     {"steps": [{"op": "find", "what": "folder", "terms": ["은하"]}, {"op": "find", "kinds": ["pdf"], "check": True}, {"op": "collect", "roll": "발표용"}]}),
])
def test_바꾼_표현도_지정_폴더만(app, text, plan):
    run = ask(app, text, plan)
    assert app.members(app.roll_named("발표용")["id"]) == [app.folder_id]
    assert "발표/최종발표.pdf" in run["result"]["documents"][0]["matched_files"]


def test_있으면_조건을_못_채우면_담지_않고_이유(app):
    run = ask(app, "그 폴더에 엑셀이 있으면 그 폴더만 표 통에 넣어줘",
              {"steps": [{"op": "find", "what": "folder", "terms": ["은하"], "one": True}, {"op": "find", "kinds": ["sheet"]}, {"op": "collect", "roll": "표"}]})
    assert app.roll_named("표") is None and any("찾지 못해 대상에서 뺐어요" in m for m in run["result"]["missing"])


def test_서로_다른_대상을_찾는_말은_여전히_합친다(app):
    a = app.put_file("김찬민 이력서.txt", "이력서 React".encode(), key="cv")["document_id"]
    app.settle()
    run = ask(app, "QA 폴더랑 이력서 둘 다 통에 담아줘",
              {"steps": [{"op": "find", "what": "folder", "terms": ["은하"]}, {"op": "find", "terms": ["이력서"]}, {"op": "collect", "roll": "모음"}]})
    assert sorted(app.members(app.roll_named("모음")["id"])) == sorted([app.folder_id, a])
