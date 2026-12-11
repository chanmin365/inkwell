"""2026-12-10 내 프로젝트에 맞는 공고(R15). 임시 SQLite + 합성 자료 + 모의 출처(Greenhouse 형식 JSON·고용24 형식 XML) + 모의 모델.
실제 공개 채용판 연결은 Docker 테스트 자료실에서 따로 확인한다(RESULTS.md)."""
import html
import json
from datetime import date
from fractions import Fraction
from urllib.parse import quote

import pytest

from inkwell.adapters.visual_fetch import Fetched
from inkwell.posting import job_sources as js
from inkwell.posting.job_recs import evaluate
from support.harness import App

TOPICS = {"웹개발": ["React", "화면"], "서버": ["Python", "백엔드"]}
FUTURE = "2026-12-31"  # FixedClock 기준(2026-12-05) 이후
PAST = "2026-11-30"


class FakeFetcher:
    def __init__(self) -> None:
        self.pages: dict[str, tuple[int, bytes]] = {}
        self.calls: list[str] = []
        self.fail = False

    def board(self, board: str, jobs: list[dict], name: str = "Synth Co") -> None:
        self.pages[js.GREENHOUSE.format(board=board)] = (200, json.dumps({"jobs": jobs}).encode())
        self.pages[js.GREENHOUSE_BOARD.format(board=board)] = (200, json.dumps({"name": name}).encode())

    def fetch(self, url: str, ua: str | None = None) -> Fetched:
        self.calls.append(url)
        if self.fail:
            raise OSError("연결 끊김(모의)")
        st, body = self.pages.get(url, (404, b""))
        return Fetched(url, st, "application/json", body)


def gh_job(jid: int, title: str, lines: list[str], location: str = "Seoul, South Korea") -> dict:
    content = html.escape("".join(f"<p>{ln}</p>" for ln in lines))  # Greenhouse는 content를 한 번 더 이스케이프해서 준다
    return {"id": jid, "title": title, "absolute_url": f"https://boards.greenhouse.io/synth/jobs/{jid}", "location": {"name": location},
            "updated_at": "2026-12-01T00:00:00Z", "content": content}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("INKWELL_SECRETS", str(tmp_path / "secrets"))
    a = App(tmp_path, TOPICS)
    a.fetcher = FakeFetcher()
    a.c.deps.fetcher = a.fetcher
    return a


def seed(app):
    """프로젝트 A(내 웹 프로젝트): 내가 React·TypeScript 화면 구현(프론트엔드), 같은 프로젝트의 팀원 담당 Docker 배포.
    프로젝트 B(서버 과제): 내가 Python 백엔드 개발. 프로젝트 밖 자료: 내가 Vue로 만든 개인 화면."""
    a1 = app.put_text("웹 프로젝트 회고\n나는 React와 TypeScript로 화면을 구현했다. 프론트엔드 담당이었다.", key="a1")["document_id"]
    a2 = app.put_text("웹 프로젝트 배포 기록\nDocker 배포는 다른 팀원이 담당했다.", key="a2")["document_id"]
    b1 = app.put_text("서버 과제 보고서\n내가 Python 백엔드를 개발했다.", key="b1")["document_id"]
    app.put_text("개인 실험\n내가 Vue로 화면을 만들었다.", key="x1")
    app.settle()
    ra = app.c.create_roll.execute("내 웹 프로젝트")["roll_id"]
    rb = app.c.create_roll.execute("서버 과제")["roll_id"]
    for did in (a1, a2):
        app.c.place.execute(did, {"kind": "roll", "id": ra}, None, "add")
    app.c.place.execute(b1, {"kind": "roll", "id": rb}, None, "add")
    return ra, rb, {"a1": a1, "a2": a2, "b1": b1}


FRONT = ["About the role", "Build our web app.", "Requirements", "3+ years of experience with React", "TypeScript", "Python", "Docker",
         "Nice to have", "Figma", f"Apply by {FUTURE}"]


def board_jobs():
    return [
        gh_job(1, "Frontend Engineer", FRONT),
        gh_job(2, "Frontend Engineer (Closed)", ["Requirements", "React", "TypeScript", f"Applications close {PAST}"]),
        gh_job(3, "Senior Frontend Engineer", ["Requirements", "React", "TypeScript", "7+ years of professional experience"]),
        gh_job(4, "Talent Pool - Engineering", ["Join our talent community", "Requirements", "React", "TypeScript"]),
        gh_job(5, "Backend Engineer", ["Requirements", "Python", "Go", "PostgreSQL", f"Apply by {FUTURE}"]),
    ]


def setup_profile(app, ra, **cond):
    app.fetcher.board("synth", board_jobs())
    return app.c.jobrecs.save_profile(ra, {"conditions": {"roles": ["프론트엔드"], "career_years": 3, "locations": ["Seoul"], **cond},
                                           "sources": [{"kind": "greenhouse", "board": "synth"}], "auto_refresh": "off"})


def find(view, title):
    for g in ("recommended", "other", "talent_pool", "excluded"):
        for it in view[g]:
            if it["title"] == title:
                return g, it
    return None, None


def run(app, roll):
    app.c.jobrecs.run_now(roll)
    app.settle()
    return app.c.jobrecs.view(roll)


def test_R15_프로젝트_안_내_작업_근거만으로_점수를_내고_다른_프로젝트와_팀원_담당은_넣지_않는다(app, capsys):
    ra, rb, ids = seed(app)
    setup_profile(app, ra)
    v = run(app, ra)
    assert v["run"]["status"] == "done" and v["run"]["summary"]["read"] == 5
    g, it = find(v, "Frontend Engineer")
    # 필수 React·TypeScript·Python·Docker 중 프로젝트 A의 내 작업은 React·TypeScript(2/4), 우대 Figma 없음 → 기술 80×2/4.5, 역할 프론트엔드 20
    assert Fraction(it["total"]) == Fraction(80) * 2 / Fraction(9, 2) + 20
    got = {m["label"] for m in it["matched"]}
    assert got == {"React", "TypeScript"}
    assert {m["label"] for m in it["missing"]} == {"Python", "Docker", "Figma"}  # 다른 프로젝트의 Python, 팀원 담당 Docker는 근거 아님
    ev = next(m for m in it["matched"] if m["label"] == "React")["mine"]
    assert ev["document_id"] == ids["a1"] and "React" in ev["evidence"]["quote"] and ev["evidence"]["segment_id"]
    assert it["matched_role"] == "프론트엔드" and g == "recommended" and it["source_label"] == "Greenhouse · synth"
    app.c.jobrecs.save_profile(rb, {"conditions": {}, "sources": [{"kind": "greenhouse", "board": "synth"}]})
    _, itb = find(run(app, rb), "Frontend Engineer")
    assert {m["label"] for m in itb["matched"]} == {"Python"}
    with capsys.disabled():
        print(f"\n[R15 프로젝트 범위] A 점수 {it['score_display']} 맞음 {sorted(got)} · B 점수 {itb['score_display']} 맞음 {[m['label'] for m in itb['matched']]}")


def test_R15_지원_조건_마감_경력_인재풀_직무는_점수와_별개로_추천에서_뺀다(app, capsys):
    ra, rb, ids = seed(app)
    setup_profile(app, ra)
    v = run(app, ra)
    rows = {}
    for title in ("Frontend Engineer", "Frontend Engineer (Closed)", "Senior Frontend Engineer", "Talent Pool - Engineering", "Backend Engineer"):
        g, it = find(v, title)
        rows[title] = (g, it["score_display"], [(c["key"], c["ok"]) for c in it["checks"]], it["why"])
    with capsys.disabled():
        print("\n[R15 지원 조건]")
        for k, r in rows.items():
            print("   ", k, r)
    assert rows["Frontend Engineer"][0] == "recommended"
    assert rows["Frontend Engineer (Closed)"][0] == "excluded" and ("deadline", False) in rows["Frontend Engineer (Closed)"][2]
    assert "점수는 기준점을 넘지만" in rows["Frontend Engineer (Closed)"][3]
    assert rows["Senior Frontend Engineer"][0] == "excluded" and ("career", False) in rows["Senior Frontend Engineer"][2]
    assert rows["Talent Pool - Engineering"][0] == "talent_pool"
    assert rows["Backend Engineer"][0] == "excluded" and ("role", False) in rows["Backend Engineer"][2]  # 희망 직무 프론트엔드


def test_R15_기준점과_같으면_추천하지_않고_넘으면_추천한다(app):
    ra, rb, ids = seed(app)
    setup_profile(app, ra)
    run(app, ra)
    with app.c.deps.db.uow() as tx:
        tx.x("UPDATE settings SET value='56' WHERE key='recommend_threshold'")
    g, it = find(run(app, ra), "Frontend Engineer")
    assert g == "other" and Fraction(it["total"]) < 56
    with app.c.deps.db.uow() as tx:
        tx.x("UPDATE settings SET value='55' WHERE key='recommend_threshold'")
    g, it = find(run(app, ra), "Frontend Engineer")
    assert g == "recommended" and it["score_display"] == "56"
    ev = {"skills": {"react": {"name": "React", "evidence": None}}, "roles": {}, "own": [{"document_id": "d"}]}
    req = {"required": [{"name": "React"}, {"name": "Vue"}], "preferred": [], "roles": []}
    eq = evaluate(req, ev, {}, "job", {}, 40, date(2026, 12, 5))
    above = evaluate(req, ev, {}, "job", {}, 39, date(2026, 12, 5))
    assert eq["total"] == "40" and not eq["recommended"] and above["recommended"]  # 같으면 제외, 넘어야 추천
    review_only = evaluate(req, {**ev, "own": []}, {}, "job", {}, 0, date(2026, 12, 5))
    assert not review_only["recommended"]  # 프로젝트에 내 작업 확인 자료가 없으면 추천하지 않음


def test_R15_다시_찾아도_중복이_없고_바뀐_공고는_갱신_내려간_공고는_빠진다_저장_숨김은_유지(app):
    ra, rb, ids = seed(app)
    setup_profile(app, ra)
    v = run(app, ra)
    pid = find(v, "Frontend Engineer")[1]["posting_id"]
    app.c.jobrecs.mark(ra, pid, "saved")
    hid = find(v, "Backend Engineer")[1]["posting_id"]
    app.c.jobrecs.mark(ra, hid, "hidden")
    v = run(app, ra)
    assert app.val("SELECT COUNT(*) FROM rec_postings") == 5 and v["run"]["summary"]["new"] == 0 and v["run"]["summary"]["changed"] == 0
    assert any(x["posting_id"] == pid for x in v["saved"]) and v["hidden_count"] == 1 and find(v, "Backend Engineer") == (None, None)
    jobs = board_jobs()
    jobs[0] = gh_job(1, "Frontend Engineer", FRONT + ["Remote friendly"])  # 내용 변경
    app.fetcher.board("synth", [j for j in jobs if j["id"] != 3])  # 3번 내려감
    v = run(app, ra)
    assert v["run"]["summary"]["changed"] == 1 and v["run"]["summary"]["new"] == 0 and app.val("SELECT COUNT(*) FROM rec_postings") == 5
    assert find(v, "Senior Frontend Engineer") == (None, None) and app.val("SELECT gone FROM rec_postings WHERE external_id='3'") == 1
    assert app.c.jobrecs.view(ra, True)["hidden"][0]["posting_id"] == hid


def test_R15_수집_실패는_이유를_남기고_다시_시도하면_이어진다_연속_클릭은_실행이_늘지_않는다(app):
    ra, rb, ids = seed(app)
    setup_profile(app, ra)
    app.fetcher.fail = True
    r1 = app.c.jobrecs.run_now(ra)
    assert app.c.jobrecs.run_now(ra)["already"] is True
    app.settle()
    v = app.c.jobrecs.view(ra)
    assert v["run"]["status"] == "failed" and "연결하지 못했어요" in v["run"]["error"]
    app.fetcher.fail = False
    r2 = app.c.jobrecs.retry(r1["run_id"])
    assert r2["run_id"] != r1["run_id"]
    app.settle()
    v = app.c.jobrecs.view(ra)
    assert v["run"]["status"] == "done" and v["run"]["trigger"] == "retry" and len(v["recommended"]) == 1
    assert app.val("SELECT COUNT(*) FROM rec_runs") == 2


def test_R15_원문_확인은_읽은_본문_줄과_요건_줄을_준다(app):
    ra, rb, ids = seed(app)
    setup_profile(app, ra)
    it = find(run(app, ra), "Frontend Engineer")[1]
    p = app.c.jobrecs.posting(it["posting_id"])
    react = next(m for m in it["matched"] if m["label"] == "React")
    assert p["url"].startswith("https://boards.greenhouse.io/") and "React" in p["lines"][react["line"] - 1]
    assert p["facts"]["deadline"] == FUTURE and p["facts"]["min_years"] == 3


def test_R15_자동_갱신은_주기가_되면_한_번_실행하고_공고_분석_세션_정리와_무관하다(app):
    ra, rb, ids = seed(app)
    app.fetcher.board("synth", board_jobs())
    app.c.jobrecs.save_profile(ra, {"conditions": {}, "sources": [{"kind": "greenhouse", "board": "synth"}], "auto_refresh": "daily"})
    app.settle()
    assert app.val("SELECT COUNT(*) FROM rec_runs") == 0
    app.clock.advance(seconds=86400 + 1)
    app.settle()
    assert app.val("SELECT trigger FROM rec_runs") == "auto" and app.val("SELECT status FROM rec_runs") == "done"
    app.clock.advance(seconds=3600 * 2)
    app.settle()
    assert app.val("SELECT COUNT(*) FROM rec_runs") == 1
    app.c.postings.sweep()  # 공고 분석 세션 정리(1시간 만료)와 별개로 추천 목록은 남는다
    assert app.val("SELECT COUNT(*) FROM rec_results") == 5


def test_R15_모델이_준비되면_프로젝트와_겹치는_공고만_기존_요건_추출로_다시_읽는다(app):
    ra, rb, ids = seed(app)
    app.fetcher.board("synth", [gh_job(9, "프론트엔드 개발자", ["주요 업무", "웹 화면 개발", "필수: React, TypeScript", "우대: Figma", "마감 2026-12-31"]),
                                gh_job(10, "마케터", ["필수: 엑셀", "마감 2026-12-31"])])
    app.c.jobrecs.save_profile(ra, {"conditions": {}, "sources": [{"kind": "greenhouse", "board": "synth"}]})
    v = run(app, ra)
    assert app.val("SELECT extraction FROM rec_postings WHERE external_id='9'") == "ai:local"
    assert app.val("SELECT extraction FROM rec_postings WHERE external_id='10'") == "dict"  # 프로젝트와 겹치는 기술이 없어 모델을 부르지 않음
    it = find(v, "프론트엔드 개발자")[1]
    assert {m["label"] for m in it["matched"]} == {"React", "TypeScript"} and it["matched"][0]["line"] == 3


def test_R15_출처_설정_검증과_고용24_인증키(app, tmp_path):
    ra, rb, ids = seed(app)
    with pytest.raises(Exception):
        app.c.jobrecs.save_profile(ra, {"sources": [{"kind": "greenhouse", "board": "../etc"}]})
    with pytest.raises(Exception):
        app.c.jobrecs.save_profile(ra, {"sources": [{"kind": "work24", "keyword": "프론트엔드"}]})  # 키 없이는 저장 안 됨
    assert app.c.jobrecs.set_work24("TESTKEY-0000-1111")["configured"] is True
    assert (tmp_path / "secrets" / "work24.key").stat().st_mode & 0o777 == 0o600
    v = app.c.jobrecs.save_profile(ra, {"sources": [{"kind": "work24", "keyword": "프론트엔드"}]})
    assert v["work24"] == {"configured": True, "verified": False} and "TESTKEY" not in json.dumps(v, ensure_ascii=False)
    xml = ("<wantedRoot><total>1</total><wanted><wantedAuthNo>K1</wantedAuthNo><company>합성회사</company><title>프론트엔드 개발자(React)</title>"
           "<region>서울</region><career>신입</career><closeDt>26-12-31</closeDt><wantedInfoUrl>https://www.work24.go.kr/x?K1</wantedInfoUrl></wanted></wantedRoot>")
    app.fetcher.pages[js.WORK24.format(key="TESTKEY-0000-1111", kw="&keyword=" + quote("프론트엔드"))] = (200, xml.encode())
    v = run(app, ra)
    assert v["run"]["status"] == "done", v["run"]
    it = next(x for g in ("recommended", "other", "excluded") for x in v[g])
    assert it["source_label"] == "고용24" and any(c["key"] == "deadline" and c["label"] == "마감 2026-12-31" for c in it["checks"])


def test_R15_사전_추출_규칙():
    r = js.dict_requirements("Senior Frontend Engineer", "About us\nWe use Go and Kafka.\nRequirements\nExperience with JavaScript and React\nNice to have\nNext.js, GraphQL")
    assert [x["name"] for x in r["required"]] == ["JavaScript", "React"] and [x["name"] for x in r["preferred"]] == ["Next.js", "GraphQL"]
    assert [x["name"] for x in r["roles"]] == ["프론트엔드"]
    r = js.dict_requirements("Software Engineer", "We'd love to hear from you if you have:\nStrong React & Typescript\n"
                             "While it's not required, it's an added plus if you also have experience:\nWorking with LLM features")  # 8084 실연결 Figma 공고 형식
    assert [x["name"] for x in r["required"]] == ["React", "TypeScript"] and [x["name"] for x in r["preferred"]] == ["LLM"]
    assert js.find_skills("let's go to market") == [] and sorted(js.find_skills("Go, Rust")) == ["Go", "Rust"]
    assert [x["name"] for x in js.dict_requirements("Backend Engineer (Python)", "Requirements\nGo")["required"]] == ["Python", "Go"]  # 제목의 기술도 요건
    assert js.is_talent_pool("General Application", "") and not js.is_talent_pool("Frontend Engineer", "Join a talented team")


def test_R15_실연결_발견_회사_이름은_기술_요건이_아니고_희망_직무가_있으면_개발이_아닌_직무는_뺀다(app):
    """8084 실연결(Figma 채용판)에서 ‘Figma’가 회사 이름인데 기술로 잡혀 영업 공고가 80점 추천된 문제."""
    ra, rb, ids = seed(app)
    app.fetcher.board("acme", [gh_job(1, "Account Executive, Enterprise", ["About Figma", "Sell Figma to enterprises.", "Experience with Figma is a plus"]),
                               gh_job(2, "Software Engineer, Editor", ["Requirements", "React", "TypeScript", "Figma plugin API"])], name="Figma")
    app.c.jobrecs.save_profile(ra, {"conditions": {"roles": ["프론트엔드"]}, "sources": [{"kind": "greenhouse", "board": "acme"}]})
    v = run(app, ra)
    g1, ae = find(v, "Account Executive, Enterprise")
    g2, se = find(v, "Software Engineer, Editor")
    assert g1 == "excluded" and ae["no_requirements"] and ("role", False) in [(c["key"], c["ok"]) for c in ae["checks"]]
    assert g2 == "recommended" and {m["label"] for m in se["matched"]} == {"React", "TypeScript"}  # Figma(회사 이름)는 요건에서 빠짐
    assert ("role", None) in [(c["key"], c["ok"]) for c in se["checks"]]  # 제목에 직무가 없어도 개발 직무면 ‘미확인’으로 두고 빼지 않음
    with app.c.deps.db.uow() as tx:  # 예전 규칙으로 읽은 공고(지문 같음)도 다음 찾기에서 요건을 다시 읽는다
        tx.x("UPDATE rec_postings SET requirements=?, extracted_hash='old' WHERE external_id='1'", json.dumps({"required": [{"name": "Figma"}], "preferred": [], "roles": []}))
    v = run(app, ra)
    assert find(v, "Account Executive, Enterprise")[0] == "excluded" and v["run"]["summary"]["changed"] == 0


def test_R15_근무지를_못_읽은_공고는_희망_지역_미확인으로_두고_빼지_않는다():
    f = lambda loc, remote=False: [c for c in js.check_eligibility({"location": loc, "remote": remote}, "job", {"locations": ["Seoul"]}, date(2026, 12, 5)) if c["key"] == "location"][0]["ok"]
    assert f(None) is None and f("Seoul, South Korea") is True and f("London") is False and f(None, True) is False


def test_R15_자동_추천은_내_작업이_있는_통을_프로젝트로_잡아_따로_평가하고_한눈에_모은다(app, capsys):
    ra, rb, ids = seed(app)
    app.fetcher.board("synth", board_jobs())
    app.settle()
    assert app.val("SELECT COUNT(*) FROM rec_profiles") == 0  # 꺼져 있으면 아무것도 하지 않음
    ov = app.c.jobrecs.save_auto({"enabled": True, "greenhouse": ["synth"], "career_years": 3})
    names = {c["name"] for c in ov["candidates"]}
    assert {"내 웹 프로젝트", "서버 과제"} <= names  # 내 모음 + 내 작업이 있는 주제 통(직접 모음을 만들지 않아도 됨)
    app.settle()
    ov = app.c.jobrecs.overview()
    origins = {c["name"]: c["origin"] for c in ov["candidates"]}
    assert set(origins.values()) == {"auto"} and all(r["status"] == "done" for r in ov["runs"]) and len(ov["runs"]) == len(ov["candidates"])
    with app.c.deps.db.read() as tx:
        conds = {tx.val("SELECT name FROM rolls WHERE id=?", p["roll_id"]): loads_(p["conditions"]) for p in tx.q("SELECT * FROM rec_profiles")}
    assert conds["내 웹 프로젝트"]["roles"] == ["프론트엔드"] and conds["서버 과제"]["roles"] == ["백엔드"]  # 희망 직무 = 내 역할
    fe = next(x for x in ov["recommended"] if x["title"] == "Frontend Engineer")
    assert any(p["name"] == "내 웹 프로젝트" for p in fe["projects"])
    be = [x for x in ov["recommended"] if x["title"] == "Backend Engineer"]
    with capsys.disabled():
        print("\n[R15 자동] 프로젝트", sorted(names), "· 추천", [(x["title"], x["score_display"], [p["name"] for p in x["projects"]]) for x in ov["recommended"]])
    assert not be or all(p["name"] != "내 웹 프로젝트" for p in be[0]["projects"])
    # 사용자가 직접 고친 프로젝트는 자동 동기화가 덮지 않음
    app.c.jobrecs.save_profile(ra, {"conditions": {"roles": ["풀스택"]}, "sources": [{"kind": "greenhouse", "board": "synth"}]})
    app.c.jobrecs.auto_sync(force=True)
    assert app.val("SELECT origin FROM rec_profiles WHERE roll_id=?", ra) == "manual" and "풀스택" in app.val("SELECT conditions FROM rec_profiles WHERE roll_id=?", ra)
    # 다시 살펴도 실행이 늘지 않음(주기 전), 6시간 뒤 새 근거 반영
    n = app.val("SELECT COUNT(*) FROM rec_runs")
    app.settle()
    assert app.val("SELECT COUNT(*) FROM rec_runs") == n


def test_R15_자동_추천_고용24는_프로젝트_직무_기술로_검색하고_여러_검색어_공고를_내려감으로_잘못_처리하지_않는다(app):
    ra, rb, ids = seed(app)
    app.c.jobrecs.set_work24("TESTKEY-0000-1111")

    def page(items):
        return ("<wantedRoot>" + "".join(f"<wanted><wantedAuthNo>{i}</wantedAuthNo><company>국내회사{i}</company><title>{t}</title><region>서울</region>"
                                         f"<career>경력무관</career><closeDt>26-12-31</closeDt><wantedInfoUrl>https://www.work24.go.kr/x?{i}</wantedInfoUrl></wanted>"
                                         for i, t in items) + "</wantedRoot>").encode()
    for kw, items in {"프론트엔드": [("K1", "프론트엔드 개발자(React, TypeScript)")], "React": [("K2", "웹 프론트엔드 React 개발")],
                      "TypeScript": [("K1", "프론트엔드 개발자(React, TypeScript)")], "백엔드": [("K3", "백엔드 개발자 Python")], "Python": [("K3", "백엔드 개발자 Python")]}.items():
        app.fetcher.pages[js.WORK24.format(key="TESTKEY-0000-1111", kw="&keyword=" + quote(kw))] = (200, page(items))
    app.c.jobrecs.save_auto({"enabled": True, "work24": True})
    app.settle()
    srcs = loads_(app.val("SELECT sources FROM rec_profiles WHERE roll_id=?", ra))
    assert [s["keyword"] for s in srcs] == ["프론트엔드", "React", "TypeScript"]
    assert app.val("SELECT COUNT(*) FROM rec_postings WHERE source='work24' AND gone=0") == 3  # K1 두 검색어에 나와도 한 건, 앞 검색어 공고가 내려감 처리되지 않음
    ov = app.c.jobrecs.overview()
    assert {x["source_label"] for x in ov["recommended"]} == {"고용24"} and "TESTKEY" not in json.dumps(ov, ensure_ascii=False)
    with pytest.raises(Exception):
        app.c.jobrecs.save_auto({"enabled": True})  # 출처 없이 켤 수 없음


def loads_(s):
    return json.loads(s)
