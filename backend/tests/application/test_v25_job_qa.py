"""2026-12-10 독립 QA JOB-QA-01~04(내 프로젝트에 맞는 공고). 임시 SQLite + 합성 자료 + 모의 출처 + 저장된 공고 원문(8084에서 읽기 전용으로 내보낸
tests/fixtures/jobs/greenhouse_saved_postings.json). 외부 재수집 없음. 실행 시 [QA-0n] 줄에 관찰값을 찍는다."""
import html
import json
from fractions import Fraction
from pathlib import Path
from urllib.parse import quote

import pytest

from inkwell.posting import job_sources as js
from support.harness import App

from application.test_v24_job_recs import FakeFetcher, TOPICS, board_jobs, find, gh_job, run, seed

SAVED = {x["source"]: x for x in json.loads((Path(__file__).parents[1] / "fixtures/jobs/greenhouse_saved_postings.json").read_text(encoding="utf-8"))}
GITLAB, FIGMA = SAVED["greenhouse:gitlab"], SAVED["greenhouse:figma"]
KEY = "TESTKEY-0000-1111"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("INKWELL_SECRETS", str(tmp_path / "secrets"))
    a = App(tmp_path, TOPICS)
    a.fetcher = FakeFetcher()
    a.c.deps.fetcher = a.fetcher
    return a


def saved_job(p: dict) -> dict:
    """저장된 원문 줄을 Greenhouse 응답 형식으로(줄마다 <p>, 한 번 더 이스케이프)."""
    content = html.escape("".join(f"<p>{html.escape(ln)}</p>" for ln in p["body"].splitlines()))
    return {"id": int(p["external_id"]), "title": p["title"], "absolute_url": p["url"], "location": {"name": p["location"]},
            "updated_at": p["posted_at"], "content": content}


def labels(items):
    return [(m["label"], m["line"]) for m in items]


# ───────────────────────── QA-01 ─────────────────────────
def test_QA01_GitLab_원문_What_youll_bring_요건을_읽고_Python만으로_100점이_아니다(app, capsys):
    r = js.dict_requirements(GITLAB["title"], GITLAB["body"], GITLAB["company"])
    req = [(x["name"], x["line"], bool(x.get("check"))) for x in r["required"]]
    pref = [(x["name"], x["line"]) for x in r["preferred"]]
    ra, rb, ids = seed(app)  # B(서버 과제) = 내 Python 백엔드
    app.fetcher.board("gitlab", [saved_job(GITLAB)], name="GitLab")
    app.c.jobrecs.save_profile(rb, {"conditions": {}, "sources": [{"kind": "greenhouse", "board": "gitlab"}]})
    _, it = find(run(app, rb), GITLAB["title"])
    with capsys.disabled():
        print(f"\n[QA-01 GitLab] 필수 {req}\n              우대 {pref}\n              점수 {it['score_display']} 맞음 {labels(it['matched'])} 근거 없음 "
              f"{[(m['label'], m['kind'], m['line'], bool(m.get('check'))) for m in it['missing']]}")
    assert ("Python", 0, False) in req
    assert any(n.startswith("LLM") and ln == 19 and chk for n, ln, chk in req)  # ‘LLM 프레임워크 … 또는 AI 백엔드 경험’: 대안이 있어 확인 필요
    assert any(n == "REST 또는 GraphQL 또는 gRPC" and ln == 20 for n, ln, _ in req)  # ‘REST, GraphQL or gRPC’는 하나만 있으면 되는 한 요건
    assert any(ln == 21 for _, ln in pref)  # ‘… is a plus’는 우대
    assert all(ln <= 24 for _, ln, _ in req)  # 팀 소개(25~)·채용 안내 문구는 요건이 아님
    assert Fraction(it["total"]) < 100 and not it["recommended"]


def test_QA01_Figma_카드_React_TypeScript_14번째_줄과_우대_LLM은_그대로(app):
    r = js.dict_requirements(FIGMA["title"], FIGMA["body"], FIGMA["company"])
    assert [(x["name"], x["line"]) for x in r["required"]] == [("React", 14), ("TypeScript", 14)] and [(x["name"], x["line"]) for x in r["preferred"]] == [("LLM", 21)]
    ra, rb, ids = seed(app)
    app.fetcher.board("figma", [saved_job(FIGMA)], name="Figma")
    app.c.jobrecs.save_profile(ra, {"conditions": {}, "sources": [{"kind": "greenhouse", "board": "figma"}]})
    _, it = find(run(app, ra), FIGMA["title"])
    react = next(m for m in it["matched"] if m["label"] == "React")
    assert it["score_display"] == "64" and react["line"] == 14 and react["mine"]["document_id"] == ids["a1"] and react["mine"]["evidence"]["segment_id"]
    assert [(m["label"], m["kind"]) for m in it["missing"]] == [("LLM", "preferred")]


def test_QA01_이미_저장된_사전_추출_공고도_다시_수집_없이_새_규칙으로_재평가하고_저장은_유지(app, capsys):
    ra, rb, ids = seed(app)
    app.fetcher.board("gitlab", [saved_job(GITLAB)], name="GitLab")
    app.c.jobrecs.save_profile(rb, {"conditions": {}, "sources": [{"kind": "greenhouse", "board": "gitlab"}]})
    _, it = find(run(app, rb), GITLAB["title"])
    app.c.jobrecs.mark(rb, it["posting_id"], "saved")
    with app.c.deps.db.uow() as tx:  # 예전 규칙으로 읽어 둔 상태를 그대로 재현(본문 같음, 요건 = 제목의 Python만)
        tx.x("UPDATE rec_postings SET requirements=?, extracted_hash='old'", json.dumps({"required": [{"name": "Python", "evidence": GITLAB["title"], "line": 0}],
                                                                                     "preferred": [], "roles": [{"name": "백엔드", "evidence": "", "line": 0}]}))
        tx.x("UPDATE rec_results SET total='100', recommended=1")
    calls = len(app.fetcher.calls)
    app.settle()  # 워커 한 바퀴: 규칙 버전이 다른 사전 추출 공고를 저장된 본문으로 다시 읽고 재평가
    v = app.c.jobrecs.view(rb)
    it2 = next(x for x in v["saved"] if x["posting_id"] == it["posting_id"])
    with capsys.disabled():
        print(f"\n[QA-01 재평가] 수집 호출 증가 {len(app.fetcher.calls) - calls} · 점수 100 → {it2['score_display']} · 저장 {it2['mark']}")
    assert len(app.fetcher.calls) == calls and Fraction(it2["total"]) < 100 and it2["mark"] == "saved"


# ───────────────────────── QA-02 ─────────────────────────
def auto_on(app, **kw):
    app.fetcher.board("synth", board_jobs())
    return app.c.jobrecs.save_auto({"enabled": True, "greenhouse": ["synth"], **kw})


def test_QA02_자동_추천을_끄면_예약_시각이_지나도_자동_프로젝트는_실행도_출처_호출도_없다(app, capsys):
    ra, rb, ids = seed(app)
    auto_on(app)
    app.settle()
    runs0, calls0 = app.val("SELECT COUNT(*) FROM rec_runs"), len(app.fetcher.calls)
    autos = app.val("SELECT COUNT(*) FROM rec_profiles WHERE origin='auto'")
    app.c.jobrecs.save_auto({"enabled": False, "greenhouse": ["synth"]})
    app.clock.advance(seconds=86400 + 60)
    app.settle()
    runs1, calls1 = app.val("SELECT COUNT(*) FROM rec_runs"), len(app.fetcher.calls)
    with capsys.disabled():
        print(f"\n[QA-02 끄기] 자동 프로젝트 {autos}개 · 끈 뒤 하루: 새 실행 {runs1 - runs0}건, 출처 호출 {calls1 - calls0}건")
    assert autos == 2 and runs1 == runs0 and calls1 == calls0
    r = app.c.jobrecs.run_now(rb)  # 꺼져 있어도 사용자가 직접 누른 찾기는 실행
    app.settle()
    assert app.val("SELECT status FROM rec_runs WHERE id=?", r["run_id"]) == "done"


def test_QA02_끄기_전에_대기_중이던_자동_실행은_취소된다(app):
    ra, rb, ids = seed(app)
    auto_on(app)
    app.c.jobrecs.run_auto()
    assert app.val("SELECT COUNT(*) FROM rec_runs WHERE status='queued'") == 2
    app.c.jobrecs.save_auto({"enabled": False, "greenhouse": ["synth"]})
    with app.c.deps.db.read() as tx:
        got = tx.q("SELECT status, error FROM rec_runs")
    assert [g["status"] for g in got] == ["cancelled", "cancelled"] and all("자동 추천을 꺼서" in g["error"] for g in got)


def test_QA02_매일에서_매주로_바꾸면_하루_뒤엔_실행하지_않고_새_예약_시각에_한_번만(app, capsys):
    ra, rb, ids = seed(app)
    auto_on(app, auto_refresh="daily")
    app.settle()
    runs0 = app.val("SELECT COUNT(*) FROM rec_runs")
    app.c.jobrecs.save_auto({"enabled": True, "greenhouse": ["synth"], "auto_refresh": "weekly"})
    prof = app.val("SELECT GROUP_CONCAT(auto_refresh) FROM rec_profiles WHERE origin='auto'")
    app.clock.advance(seconds=86400 + 60)
    app.settle()
    after_day = app.val("SELECT COUNT(*) FROM rec_runs") - runs0
    app.clock.advance(seconds=86400 * 6)
    app.settle()
    after_week = app.val("SELECT COUNT(*) FROM rec_runs") - runs0
    app.clock.advance(seconds=3600)
    app.settle()
    more = app.val("SELECT COUNT(*) FROM rec_runs") - runs0
    with capsys.disabled():
        print(f"\n[QA-02 주기] 자동 프로젝트 주기 {prof} · 하루 뒤 새 실행 {after_day}건 · 7일 뒤 {after_week}건 · 한 시간 더 {more}건")
    assert prof == "weekly,weekly" and after_day == 0 and after_week == 2 and more == 2
    app.c.jobrecs.save_auto({"enabled": False, "greenhouse": ["synth"]})
    app.c.jobrecs.save_auto({"enabled": True, "greenhouse": ["synth"], "auto_refresh": "weekly"})  # 다시 켜도 중복 예약 없음
    app.settle()
    assert app.val("SELECT COUNT(*) FROM rec_runs") - runs0 == 2


def test_QA02_직접_설정한_프로젝트의_주기는_자동_추천을_꺼도_그대로(app):
    ra, rb, ids = seed(app)
    auto_on(app)
    app.c.jobrecs.save_profile(ra, {"conditions": {}, "sources": [{"kind": "greenhouse", "board": "synth"}], "auto_refresh": "daily"})
    app.c.jobrecs.save_auto({"enabled": False, "greenhouse": ["synth"]})
    app.settle()
    na, nb = (app.val("SELECT COUNT(*) FROM rec_runs WHERE roll_id=?", r) for r in (ra, rb))
    app.clock.advance(seconds=86400 + 60)
    app.settle()
    assert app.val("SELECT COUNT(*) FROM rec_runs WHERE roll_id=?", ra) == na + 1 and app.val("SELECT COUNT(*) FROM rec_runs WHERE roll_id=?", rb) == nb


# ───────────────────────── QA-03 ─────────────────────────
def w24(app, pages: dict[str, list[tuple[str, str]]]):
    app.c.jobrecs.set_work24(KEY)
    for kw, items in pages.items():
        body = "<wantedRoot>" + "".join(f"<wanted><wantedAuthNo>{i}</wantedAuthNo><company>국내회사</company><title>{t}</title><region>서울</region>"
                                        f"<career>경력무관</career><closeDt>26-12-31</closeDt><wantedInfoUrl>https://www.work24.go.kr/x?{i}</wantedInfoUrl></wanted>"
                                        for i, t in items) + "</wantedRoot>"
        app.fetcher.pages[js.WORK24.format(key=KEY, kw="&keyword=" + quote(kw))] = (200, body.encode())


def summ(v):
    s = v["run"]["summary"]
    return (s.get("read"), s.get("evaluated"), s.get("recommended"))


def listed(v):
    return sum(len(v[g]) for g in ("recommended", "other", "excluded", "talent_pool"))


def test_QA03_고용24_다른_프로젝트의_검색_결과는_평가하지_않는다(app, capsys):
    ra, rb, ids = seed(app)
    w24(app, {"Python 백엔드": [("K1", "백엔드 개발자 Python")], "React 프론트엔드": []})
    app.c.jobrecs.save_profile(rb, {"conditions": {}, "sources": [{"kind": "work24", "keyword": "Python 백엔드"}]})
    app.c.jobrecs.save_profile(ra, {"conditions": {}, "sources": [{"kind": "work24", "keyword": "React 프론트엔드"}]})
    vb = run(app, rb)
    va = run(app, ra)
    vb2 = app.c.jobrecs.view(rb)
    with capsys.disabled():
        print(f"\n[QA-03] B(읽음·평가·추천) {summ(vb)} · A {summ(va)} · A 목록 {listed(va)}건 · B 유지 추천 {len(vb2['recommended'])}")
    assert summ(va) == (0, 0, 0) and listed(va) == 0
    assert summ(vb)[:2] == (1, 1) and len(vb2["recommended"]) == 1


def test_QA03_같은_공고가_두_프로젝트_검색에_나오면_둘_다_평가하고_한_프로젝트_안_중복은_한_번(app):
    ra, rb, ids = seed(app)
    w24(app, {"Python": [("K1", "풀스택 개발자 Python React")], "백엔드": [("K1", "풀스택 개발자 Python React"), ("K2", "백엔드 Python")],
              "React": [("K1", "풀스택 개발자 Python React")]})
    app.c.jobrecs.save_profile(rb, {"conditions": {}, "sources": [{"kind": "work24", "keyword": "Python"}, {"kind": "work24", "keyword": "백엔드"}]})
    app.c.jobrecs.save_profile(ra, {"conditions": {}, "sources": [{"kind": "work24", "keyword": "React"}]})
    vb, va = run(app, rb), run(app, ra)
    assert summ(vb)[:2] == (2, 2) and summ(va)[:2] == (1, 1)
    assert app.val("SELECT COUNT(*) FROM rec_results WHERE roll_id=?", rb) == 2 and app.val("SELECT COUNT(*) FROM rec_results WHERE roll_id=?", ra) == 1
    assert app.val("SELECT COUNT(*) FROM rec_postings") == 2


def test_QA03_검색_0건과_요청_실패를_구분하고_실패하면_이전_결과를_유지한다(app):
    ra, rb, ids = seed(app)
    w24(app, {"Python": [("K1", "백엔드 개발자 Python")]})
    app.c.jobrecs.save_profile(rb, {"conditions": {}, "sources": [{"kind": "work24", "keyword": "Python"}]})
    run(app, rb)
    app.fetcher.fail = True
    v = run(app, rb)
    assert v["run"]["status"] == "failed" and len(v["recommended"]) == 1 and v["results_from"] != v["run"]["id"]
    app.fetcher.fail = False
    w24(app, {"Python": []})
    v = run(app, rb)
    assert v["run"]["status"] == "done" and summ(v) == (0, 0, 0) and listed(v) == 0


# ───────────────────────── QA-04 ─────────────────────────
def test_QA04_희망_지역을_바꾸면_저장_직후부터_새_조건으로_다시_평가하고_저장한_공고는_남는다(app, capsys):
    ra, rb, ids = seed(app)
    app.fetcher.board("synth", [gh_job(1, "Frontend Engineer", ["Requirements", "React", "TypeScript"], location="Seoul, South Korea")])
    src = [{"kind": "greenhouse", "board": "synth"}]
    app.c.jobrecs.save_profile(ra, {"conditions": {"locations": ["서울", "Seoul"]}, "sources": src})
    g, it = find(run(app, ra), "Frontend Engineer")
    app.c.jobrecs.mark(ra, it["posting_id"], "saved")
    calls = len(app.fetcher.calls)
    v = app.c.jobrecs.save_profile(ra, {"conditions": {"locations": ["부산"]}, "sources": src})
    g2, it2 = find(v, "Frontend Engineer")
    loc = next(c for c in it2["checks"] if c["key"] == "location")
    saved = next(x for x in v["saved"] if x["posting_id"] == it["posting_id"])
    with capsys.disabled():
        print(f"\n[QA-04 지역] 서울 조건: {g} · 부산 저장 직후: {g2}, 지역 {loc['ok']} ‘{loc['detail']}’, 평가 조건 {it2['evaluated_for']['locations']}, 수집 호출 증가 "
              f"{len(app.fetcher.calls) - calls} · 저장 공고 유지 {saved['mark']}, 현재 추천 {saved['recommended']}")
    assert g == "recommended" and g2 == "excluded" and loc["ok"] is False and it2["evaluated_for"]["locations"] == ["부산"]
    assert len(app.fetcher.calls) == calls and saved["mark"] == "saved" and saved["recommended"] is False


def test_QA04_직무_경력도_저장_즉시_재평가되고_기준점이_바뀌면_재평가_전까지_이전_조건_결과로_표시(app, capsys):
    ra, rb, ids = seed(app)
    app.fetcher.board("synth", board_jobs())
    src = [{"kind": "greenhouse", "board": "synth"}]
    app.c.jobrecs.save_profile(ra, {"conditions": {"roles": ["프론트엔드"], "career_years": 3}, "sources": src})
    assert find(run(app, ra), "Frontend Engineer")[0] == "recommended"
    v = app.c.jobrecs.save_profile(ra, {"conditions": {"roles": ["백엔드"], "career_years": 3}, "sources": src})
    assert find(v, "Frontend Engineer")[0] == "excluded"
    v = app.c.jobrecs.save_profile(ra, {"conditions": {"roles": ["프론트엔드"], "career_years": 1}, "sources": src})
    assert find(v, "Frontend Engineer")[0] == "excluded"  # 요구 3년 > 1년
    app.c.jobrecs.save_profile(ra, {"conditions": {"roles": ["프론트엔드"], "career_years": 3}, "sources": src})
    with app.c.deps.db.uow() as tx:  # 기준점은 다른 화면(공고 맞춤 설정)에서 바뀐다
        tx.x("UPDATE settings SET value='70' WHERE key='recommend_threshold'")
    v = app.c.jobrecs.view(ra)
    stale = [x for x in v["stale"] if x["title"] == "Frontend Engineer"]
    with capsys.disabled():
        print(f"\n[QA-04 기준점] 70으로 바꾼 직후: 현재 추천 {len(v['recommended'])}건, 이전 조건 결과 {[(x['title'], x['evaluated_for']['threshold']) for x in v['stale']]}")
    assert not v["recommended"] and stale and stale[0]["evaluated_for"]["threshold"] == 50
    app.settle()  # 워커가 저장된 공고로 다시 평가
    v = app.c.jobrecs.view(ra)
    assert not v["stale"] and find(v, "Frontend Engineer")[0] == "other"


def test_QA01_대안_묶음은_나란히_나열된_기술만_8085에서_찾은_과잉_묶음_회귀():
    cases = {  # 저장된 GitLab·Figma 공고 원문 줄(8085 검증 중 너무 넓게 묶였던 줄 포함)
        "Understanding of Linux System Administration and web application development concepts (with MVC frameworks such as Ruby on Rails, Python, Django, PHP, or Laravel).":
            [["Linux"], ["Ruby", "Rails", "Python", "Django", "PHP"]],
        "Proficiency in integrating systems through APIs and webhooks, a working knowledge of SQL, and the ability to write, interpret, and debug scripts in JavaScript, TypeScript, or Python":
            [["SQL"], ["JavaScript", "TypeScript", "Python"]],
        "Our purchase applications use Ruby on Rails (Must have) and Vue.js. (preferred) or React.": [["Ruby"], ["Rails"], ["Vue"], ["React"]],
        "Proficiency in TypeScript/JavaScript or Python, including": [["TypeScript", "JavaScript", "Python"]],
        "Skill in designing or extending APIs (REST, GraphQL or gRPC) with attention": [["REST", "GraphQL", "gRPC"]],
        "React, TypeScript 경험": [["React"], ["TypeScript"]],
        "React나 Vue 경험": [["React", "Vue"]],
        "Python backend applications, including APIs, asynchronous or background processing, and Go": [["Python"], ["Go"]],
    }
    for line, want in cases.items():
        assert js.alt_runs(line, js.find_skills(line)) == want, line
