"""2026-12-09 ChatGPT 구독 연동(Sign in with ChatGPT): 로그인·토큰·모델 호출·방식 기록·오류 복구·전송 범위.
HTTP 층만 가짜(FakeOpenAi)이고 ChatGptAuth·ChatGptAi·공고·요청 코드는 실제 경로를 지난다."""
import os
import stat
import threading
import urllib.parse
import uuid

import pytest

from inkwell.adapters.ai import chatgpt as cg
from inkwell.adapters.ai.chatgpt import ChatGptAuth, ChatGptError, ChatGptService, TokenStore
from inkwell.folders.application import FolderFile
from inkwell.shared.kernel import Invalid
from support.fake_openai import FakeOpenAi, completed, connect, cut, err, sse
from support.harness import App

POSTING_JSON = '{"info":{"company":"예시랩","position":"프론트엔드"},"roles":[{"name":"프론트엔드","evidence":"역할: 프론트엔드"}],' \
               '"required":[{"name":"React","evidence":"필수: React"}],"preferred":[{"name":"Docker","evidence":"우대: Docker"}]}'
POSTING_TEXT = "[합성 공고] 예시랩\n역할: 프론트엔드\n필수: React\n우대: Docker"
SECRET_DOC = "나는 React로 쇼핑몰 화면을 직접 개발했다. 비밀표식-포트폴리오-7731"


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def env(tmp_path):
    (tmp_path / "lib").mkdir()
    app = App(tmp_path / "lib")
    clock = Clock()
    fake = FakeOpenAi(clock)
    auth = ChatGptAuth(TokenStore(tmp_path / "secrets"), transport=fake, clock=clock, sleep=lambda s: None)
    app.c.deps.cloud = ChatGptService(auth)
    app.plan_for = {}
    app.ai.plans = lambda text, ctx: app.plan_for[text]
    return app, fake, auth, clock, tmp_path


def connected(env):
    app, fake, auth, clock, tmp = env
    connect(auth, fake)
    return env


# ───────────────────────── 로그인 ─────────────────────────
def test_로그인_시작_주소는_문서_규칙을_따른다(env):
    app, fake, auth, *_ = env
    url = auth.start("http://127.0.0.1:8081/auth/callback", "http://localhost:8081/")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert url.startswith(cg.AUTHORIZE_URL)
    assert q["client_id"] == "dynamic_agent_client" and q["response_type"] == "code"
    assert q["redirect_uri"] == "http://127.0.0.1:8081/auth/callback"
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
    assert set(cg.SCOPE.split()) == set(q["scope"].split()) and "chatgpt.tokens.use.direct" in q["scope"]
    assert q["resource"] == "https://api.openai.com/v1" and q["state"] and q["nonce"] and q["ext_agent_host_id"].startswith("urn:uuid:")


def test_로그인_완료_토큰은_0600_파일에만_있고_상태에는_없다(env):
    app, fake, auth, clock, tmp = connected(env)
    st = auth.status()
    assert st["connected"] and st["email"] == "tester@example.com" and st["model"] == "gpt-test-mini"
    assert "at-" not in str(st) and "rt-" not in str(st)
    assert stat.S_IMODE(os.stat(tmp / "secrets" / "chatgpt.json").st_mode) == 0o600
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(auth.start("http://127.0.0.1:8081/auth/callback", "http://localhost:8081/")).query))
    assert q["client_id"] == "oaiapp_test"  # 두 번째 로그인은 발급받은 client_id 재사용


@pytest.mark.parametrize("case", ["state", "redirect", "denied", "nonce", "scope"])
def test_콜백_검증_실패는_연결하지_않고_다시_연결할_수_있다(env, case):
    app, fake, auth, *_ = env
    url = auth.start("http://127.0.0.1:8081/auth/callback", "http://localhost:8081/")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    fake.pending_nonce = q["nonce"]
    params = {"code": "c1", "state": q["state"], "client_id": "oaiapp_test"}
    redirect = "http://127.0.0.1:8081/auth/callback"
    if case == "state":
        params["state"] = "다른state"
    elif case == "redirect":
        redirect = "http://127.0.0.1:9999/auth/callback"
    elif case == "denied":
        params = {"error": "access_denied", "state": q["state"]}
    elif case == "nonce":
        fake.nonce_override = "다른nonce"
    elif case == "scope":
        fake.scope = "openid profile email offline_access"
    with pytest.raises(ChatGptError) as e:
        auth.finish(params, redirect)
    assert not auth.status()["connected"]
    if case == "denied":
        assert e.value.kind == "cancelled" and e.value.return_to == "http://localhost:8081/"
    if case == "scope":
        assert e.value.kind == "forbidden"
    fake.nonce_override, fake.scope = None, cg.SCOPE
    connect(auth, fake)
    assert auth.status()["connected"]


def test_state는_한번만_쓴다(env):
    app, fake, auth, *_ = env
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(auth.start("http://127.0.0.1:8081/auth/callback", "http://localhost:8081/")).query))
    fake.pending_nonce = q["nonce"]
    p = {"code": "c1", "state": q["state"], "client_id": "oaiapp_test"}
    auth.finish(p, "http://127.0.0.1:8081/auth/callback")
    with pytest.raises(ChatGptError):
        auth.finish(p, "http://127.0.0.1:8081/auth/callback")


# ───────────────────────── 토큰 갱신 ─────────────────────────
def test_만료된_토큰은_갱신하고_교체된_refresh_token을_저장한다(env):
    app, fake, auth, clock, tmp = connected(env)
    clock.t += 3600
    assert auth.access_token() == "at-2"
    assert auth.store.peek()["tokens"]["refresh_token"] == "rt-2"
    assert [c["form"]["refresh_token"] for c in fake.calls if c["form"].get("grant_type") == "refresh_token"] == ["rt-1"]


def test_api와_worker가_동시에_만료를_봐도_갱신은_한번(env):
    app, fake, auth, clock, tmp = connected(env)
    clock.t += 3600
    other = ChatGptAuth(TokenStore(tmp / "secrets"), transport=fake, clock=clock)  # 다른 프로세스 흉내(같은 파일, 다른 객체)
    got = []
    ts = [threading.Thread(target=lambda a=a: got.append(a.access_token())) for a in [auth, other] * 4]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert fake.n_refresh == 1 and set(got) == {"at-2"}


def test_갱신_거부는_다시_로그인으로_표시하고_재시도하지_않는다(env):
    app, fake, auth, clock, tmp = connected(env)
    clock.t += 3600
    fake.refresh_fail = "refresh_token_reused"
    with pytest.raises(ChatGptError) as e:
        auth.access_token()
    assert e.value.kind == "login" and not e.value.retryable
    st = auth.status()
    assert not st["connected"] and st["state"] == "needs_login" and st["last_error"]["kind"] == "login"
    with pytest.raises(ChatGptError):
        auth.access_token()
    assert fake.n_refresh == 1


def test_401이면_한번_갱신하고_다시_호출(env):
    app, fake, auth, clock, tmp = connected(env)
    fake.issued += 1  # 서버 쪽에서 at-1이 무효가 된 상황(가짜는 최신 at만 받음)
    models = ChatGptService(auth).models()
    assert [m["slug"] for m in models] == ["gpt-test-mini"]  # visibility=list만
    assert fake.n_refresh == 1


def test_연결_해제는_원격_로그아웃_결과를_남긴다(env):
    app, fake, auth, clock, tmp = connected(env)
    assert auth.disconnect() == {"remote_logout": True}
    assert "tokens" not in auth.store.peek() and not auth.status()["connected"]
    connect(auth, fake)
    fake.revoke_status = 503
    assert auth.disconnect() == {"remote_logout": False}
    assert auth.status()["remote_logout_failed"] and "tokens" not in auth.store.peek()


# ───────────────────────── 공고 분석 ─────────────────────────
def test_ChatGPT_공고_분석은_공고_텍스트만_보내고_점수는_로컬(env):
    app, fake, auth, clock, tmp = connected(env)
    app.put_text(SECRET_DOC)
    app.settle()
    fake.responses = [completed(POSTING_JSON)]
    m = app.c.postings.analyze("cg-p1", POSTING_TEXT, provider="chatgpt")
    app.settle()
    v = app.c.postings.get(m["match_id"])
    assert v["ai_provider"] == "chatgpt" and v["ai_model"] == "gpt-test-mini"
    assert [x.get("label") or x.get("name") for x in v["req"]] == ["React"] and v["status"] in ("complete", "partial")
    assert v["picks"] and v["picks"][0]["score_display"]
    body = fake.api_calls()[-1]["body"]
    assert body["stream"] is True and body["store"] is False and "temperature" not in body and "max_output_tokens" not in body
    sent = fake.sent_text()
    assert "예시랩" in sent and "비밀표식-포트폴리오-7731" not in sent and "쇼핑몰" not in sent
    assert "posting" not in app.ai.calls


def test_로컬로_실행하면_연결돼_있어도_외부_호출이_없다(env):
    app, fake, auth, clock, tmp = connected(env)
    n = len(fake.calls)
    m = app.c.postings.analyze("local-p1", POSTING_TEXT, provider="local")
    app.plan_for["React 자료 찾아줘"] = {"steps": [{"op": "find", "what": "any", "terms": ["React"]}]}
    r = app.c.runs.start(str(uuid.uuid4()), "React 자료 찾아줘", mode="plan", provider="local")
    app.settle()
    assert app.c.postings.get(m["match_id"])["ai_provider"] == "local"
    assert app.c.runs.get(r["run_id"])["status"] == "succeeded"
    assert len(fake.calls) == n


def test_설정을_바꿔도_시작한_실행은_기록된_방식(env):
    app, fake, auth, clock, tmp = connected(env)
    from inkwell import ai_routing
    ai_routing.set_default(app.c.deps, "chatgpt")
    m = app.c.postings.analyze("pin-1", POSTING_TEXT)
    ai_routing.set_default(app.c.deps, "local")
    fake.responses = [completed(POSTING_JSON)]
    app.settle()
    assert app.c.postings.get(m["match_id"])["ai_provider"] == "chatgpt" and fake.api_calls()


@pytest.mark.parametrize("resp,kind,auto", [
    (err(429, "subscription_sharing_usage_limit_exceeded"), "limit", 1),
    (err(403, "subscription_sharing_user_not_eligible"), "forbidden", 1),
    (cut('{"info": {"comp'), "stream", 1),
    (err(503, "subscription_sharing_usage_unavailable"), "unavailable", 3),
    (completed("JSON이 아님"), "invalid", 2),
])
def test_오류는_원인을_남기고_실패로_멈춘다(env, resp, kind, auto):
    app, fake, auth, clock, tmp = connected(env)
    fake.responses = [resp] * 5
    m = app.c.postings.analyze(f"e-{kind}", POSTING_TEXT, provider="chatgpt")
    app.settle()
    v = app.c.postings.get(m["match_id"])
    assert v["status"] == "failed" and v["ai_error"]["kind"] == kind and not v["picks"]
    n = len(fake.api_calls())
    assert n == auto
    app.settle()
    assert len(fake.api_calls()) == n  # worker가 계속 다시 시도하지 않음


def test_실패한_공고를_로컬_AI로_다시_실행(env):
    app, fake, auth, clock, tmp = connected(env)
    fake.responses = [err(429, "subscription_sharing_usage_limit_exceeded")]
    m = app.c.postings.analyze("retry-local", POSTING_TEXT, provider="chatgpt")
    app.settle()
    app.c.postings.retry(m["match_id"], "local")
    app.settle()
    v = app.c.postings.get(m["match_id"])
    assert v["status"] in ("complete", "partial") and v["ai_provider"] == "local" and v["ai_error"] is None
    assert len(fake.api_calls()) == 1


def test_로그인_만료는_다시_로그인_안내(env):
    app, fake, auth, clock, tmp = connected(env)
    clock.t += 3600
    fake.refresh_fail = "invalid_grant"
    m = app.c.postings.analyze("expired", POSTING_TEXT, provider="chatgpt")
    app.settle()
    v = app.c.postings.get(m["match_id"])
    assert v["status"] == "failed" and v["ai_error"]["kind"] == "login" and not fake.api_calls()


@pytest.mark.parametrize("what", ["edit", "close"])
def test_늦게_온_응답은_사용자_수정이나_닫기를_덮지_않는다(env, what):
    app, fake, auth, clock, tmp = connected(env)
    holder = {}

    def slow(body):
        if what == "edit":
            app.c.postings.edit_requirements(holder["mid"], {"required": [{"name": "Vue"}], "preferred": [], "roles": []})
        else:
            app.c.postings.close(holder["mid"])
        return completed(POSTING_JSON)
    fake.responses = [slow]
    holder["mid"] = app.c.postings.analyze(f"late-{what}", POSTING_TEXT, provider="chatgpt")["match_id"]
    app.settle()
    if what == "edit":
        v = app.c.postings.get(holder["mid"])
        assert [x.get("label") or x.get("name") for x in v["req"]] == ["Vue"] and v["user_edited"]
    else:
        with pytest.raises(Exception):
            app.c.postings.get(holder["mid"])


# ───────────────────────── AI에게 요청 ─────────────────────────
def folder(app, name, files):
    fid = app.c.create_folder.execute(str(uuid.uuid4()), name)["document_id"]
    app.c.add_folder_files.execute(fid, [FolderFile(p, "", [b], "2025-05-01T00:00:00+00:00") for p, b in files])
    return fid


def test_ChatGPT_계획으로_발표자료_폴더만_담기_중복없음_되돌리기(env):
    app, fake, auth, clock, tmp = connected(env)
    folder(app, "축제기획-비밀폴더명", [("deck.pptx", b"x"), ("memo.txt", b"m")])
    folder(app, "축제정산", [("sheet.xlsx", b"y")])
    app.settle()
    plan = '{"steps":[{"op":"find","what":"folder","terms":["축제"],"contains":["slide"]},{"op":"collect","roll":"포트폴리오"}],"summary":"발표자료 폴더 담기","change":true}'
    fake.responses = [completed(plan)]
    key = str(uuid.uuid4())
    r = app.c.runs.start(key, "발표자료가 있는 프로젝트만 포트폴리오에 모아줘", mode="plan", provider="chatgpt")
    app.settle()
    v = app.c.runs.get(r["run_id"])
    assert v["status"] == "succeeded" and v["ai_provider"] == "chatgpt", v
    before = app.val("SELECT COUNT(*) FROM memberships")
    sent = fake.sent_text()
    assert "비밀폴더명" not in sent and "축제정산" not in sent and "발표자료가 있는 프로젝트만" in sent
    again = app.c.runs.start(key, "발표자료가 있는 프로젝트만 포트폴리오에 모아줘", mode="plan", provider="chatgpt")
    app.settle()
    assert again["run_id"] == r["run_id"] and app.val("SELECT COUNT(*) FROM memberships") == before and len(fake.api_calls()) == 1
    app.c.runs.undo(r["run_id"])
    assert app.val("SELECT COUNT(*) FROM memberships") < before


def test_잘못된_계획이나_끊긴_응답은_자료를_바꾸지_않고_다시_시도는_같은_실행(env):
    app, fake, auth, clock, tmp = connected(env)
    folder(app, "축제기획", [("deck.pptx", b"x")])
    app.settle()
    snap = lambda: (app.val("SELECT COUNT(*) FROM memberships"), app.val("SELECT COUNT(*) FROM rolls"), app.val("SELECT COUNT(*) FROM documents"))  # noqa: E731
    before = snap()
    fake.responses = [completed('{"steps":[{"op":"rm -rf"}]}')]
    r = app.c.runs.start(str(uuid.uuid4()), "발표자료 폴더 담아줘", mode="plan", provider="chatgpt")
    app.settle()
    v = app.c.runs.get(r["run_id"])
    assert v["status"] == "failed" and snap() == before
    fake.responses = [cut('{"steps":')]
    app.c.runs.retry(r["run_id"])
    app.settle()
    v = app.c.runs.get(r["run_id"])
    assert v["status"] == "failed" and v["ai_error"]["kind"] == "stream" and snap() == before
    fake.responses = [completed('{"steps":[{"op":"find","what":"folder","terms":["축제"],"contains":["slide"]},{"op":"collect","roll":"발표"}],"change":true}')]
    app.c.runs.retry(r["run_id"])
    app.settle()
    assert app.c.runs.get(r["run_id"])["status"] == "succeeded"
    with pytest.raises(Invalid):
        app.c.runs.retry(r["run_id"])


def test_요청_실패를_로컬_AI로_실행(env):
    app, fake, auth, clock, tmp = connected(env)
    fake.responses = [err(429, "subscription_sharing_usage_limit_exceeded")]
    r = app.c.runs.start(str(uuid.uuid4()), "React 자료 찾아줘", mode="plan", provider="chatgpt")
    app.settle()
    assert app.c.runs.get(r["run_id"])["ai_error"]["kind"] == "limit"
    app.plan_for["React 자료 찾아줘"] = {"steps": [{"op": "find", "what": "any", "terms": ["React"]}]}
    app.c.runs.retry(r["run_id"], "local")
    app.settle()
    v = app.c.runs.get(r["run_id"])
    assert v["status"] == "succeeded" and v["ai_provider"] == "local" and len(fake.api_calls()) == 1


def test_방금_요청을_가리킬_때만_이전_문장을_보낸다(env):
    app, fake, auth, clock, tmp = connected(env)
    app.plan_for["예전 요청 비밀문장"] = {"steps": [{"op": "find", "what": "any", "terms": ["x"]}]}
    app.c.runs.start(str(uuid.uuid4()), "예전 요청 비밀문장", mode="plan", provider="local")
    app.settle()
    fake.responses = [completed('{"steps":[{"op":"find","what":"any","terms":["React"]}]}')]
    app.c.runs.start(str(uuid.uuid4()), "React 찾아줘", mode="plan", provider="chatgpt")
    app.settle()
    assert "예전 요청 비밀문장" not in fake.sent_text()
    fake.responses = [completed('{"steps":[{"op":"save","name":"버튼","which":"previous"}],"change":true}')]
    app.clock.advance(seconds=5) if hasattr(app.clock, "advance") else None
    app.c.runs.start(str(uuid.uuid4()), "방금 요청을 버튼으로 저장해줘", mode="plan", provider="chatgpt")
    app.settle()
    assert "React 찾아줘" in fake.sent_text()


def test_연결_안_됐으면_ChatGPT로_시작할_수_없다(env):
    app, fake, auth, *_ = env
    with pytest.raises(Invalid):
        app.c.postings.analyze("nc", POSTING_TEXT, provider="chatgpt")
    with pytest.raises(Invalid):
        app.c.runs.start(str(uuid.uuid4()), "찾아줘", mode="plan", provider="chatgpt")


def test_sse_파서는_completed만_완료로_본다():
    assert cg.read_sse(iter([completed("ab")[1]])) == "ab"
    with pytest.raises(ChatGptError) as e:
        cg.read_sse(iter([sse({"type": "response.output_text.delta", "delta": "a"})]))
    assert e.value.kind == "stream"
    with pytest.raises(ChatGptError) as e:
        cg.read_sse(iter([sse({"type": "response.failed", "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}})]))
    assert e.value.kind == "limit"
