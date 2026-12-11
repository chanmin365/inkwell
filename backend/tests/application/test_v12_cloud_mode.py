"""2026-12-09 Ollama 없이 쓰기: GPT 판단 전부 ChatGPT 구독(모의 응답), 의미 검색은 로컬 임베더(index_id 구분).
로컬 AI(Ollama 자리)는 호출되면 실패하는 가드로 두고 호출 0건을 확인한다."""
import json
import uuid

import pytest

from inkwell import ai_routing
from inkwell.adapters.ai.chatgpt import ChatGptAuth, ChatGptService, TokenStore
from inkwell.adapters.ai.local_ai import ScriptedAi, hash_vector
from inkwell.ai_routing import ModeAi
from inkwell.shared.kernel import Invalid
from support.fake_openai import FakeOpenAi, completed, connect, err
from support.harness import App


class FakeEmbedder:
    """로컬 ONNX 임베더 자리(Ollama 아님). index_id를 바꿔 모델 교체를 흉내 낸다."""

    def __init__(self, index_id="bge-m3-onnx@test", up=True):
        self.index_id, self.up, self.dim, self.calls = index_id, up, None, 0

    def ready(self):
        return self.up

    def embed(self, texts):
        self.calls += 1
        return [hash_vector(t) for t in texts]


def cloud_reply(body):
    """프롬프트 종류별로 검증을 통과하는 JSON(근거는 첫 구간 번호)."""
    p = body["input"][0]["content"][0]["text"]
    if "<a>" in p:
        out = {"same": True, "name": "학교 축제", "reason": "같은 행사"}
    elif "<doc>" in p:
        out = {"topic_path": ["학교 행사", "학교 축제", "부스"], "same_roll": None}
    elif "<draft>" in p:
        out = {"summary": "축제 부스 배치를 정리한 자료다.", "segment_ids": ["1"]}
    elif "요청 해석기" in p:
        out = {"steps": [{"op": "find", "what": "any", "terms": ["축제"]}], "summary": "축제 자료 찾기"}
    elif "검색창" in p:
        out = {"intent": "find", "query": "축제", "ownership": "all"}
    elif "채용·지원 공고" in p:
        out = {"required": [{"name": "React", "evidence": "필수: React"}], "preferred": [], "roles": []}
    elif "분석기다" in p:
        out = {"title": "축제", "summary": "학교 축제 부스 배치 자료다.", "summary_segment_ids": ["1"], "topic_path": ["학교 행사", "학교 축제", "부스 배치"],
               "primary_topic": {"name": "학교 축제", "segment_id": "1"}, "detail_topics": [], "tags": ["축제"], "ownership": "review", "skills": [], "roles": []}
    else:  # 빠른 요약·주제
        out = {"summary": "학교 축제 부스 배치를 정리한 자료다.", "segment_ids": ["1"], "topic_path": ["학교 행사", "학교 축제", "부스"],
               "primary_topic": {"name": "학교 축제", "segment_id": "1"}, "detail_topics": [{"name": "부스", "segment_id": "1"}], "same_roll": None}
    return completed(json.dumps(out, ensure_ascii=False))


class Clock:
    t = 1_800_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    (tmp_path / "lib").mkdir()
    app = App(tmp_path / "lib")
    clock = Clock()
    fake = FakeOpenAi(clock)
    auth = ChatGptAuth(TokenStore(tmp_path / "secrets"), transport=fake, clock=clock, sleep=lambda s: None)
    cloud = ChatGptService(auth)
    guard = ScriptedAi(down=True)  # Ollama 자리: 부르면 실패하고 calls에 남음
    d = app.c.deps
    d.cloud, d.embedder = cloud, FakeEmbedder()
    d.ai = ModeAi(d.db, guard, cloud)
    connect(auth, fake)
    fake.responses = [cloud_reply] * 500
    return app, fake, auth, guard, clock


def to_cloud(app):
    r = ai_routing.set_mode(app.c.deps, "chatgpt", confirm=True)
    app.c.ai_control.refresh()
    return r


def gpt_calls(guard):
    return [c for c in guard.calls if c != "embed"]


def test_전송_확인_없이는_ChatGPT_모드로_바꾸지_않는다(env):
    app, *_ = env
    with pytest.raises(Invalid):
        ai_routing.set_mode(app.c.deps, "chatgpt")
    with app.c.deps.db.read() as tx:
        assert ai_routing.get_mode(tx) == "local"


def test_ChatGPT_모드_업로드_분석_분류_검색에서_Ollama_호출_0건(env):
    app, fake, auth, guard, clock = env
    n_before = len(fake.api_calls())
    to_cloud(app)
    assert len(fake.api_calls()) == n_before  # 연결·전환만으로 기존 자료를 보내지 않음
    a = app.put_text("학교 축제 부스 배치 계획\n운동장 동쪽에 먹거리 부스 6개를 둔다")
    b = app.put_text("학교 축제 부스 운영 메모\n먹거리 부스 담당자 명단과 시간표")
    app.settle()
    for x in (a, b):
        doc = app.c.get_document.execute(x["document_id"])
        assert doc["text_status"] == "succeeded" and doc["ai_status"] == "succeeded", doc
    assert guard.calls == []  # Ollama 자리 호출 0건(임베딩 포함)
    assert len(fake.api_calls()) > n_before
    st = app.c.ai_control.get()
    assert st["mode"] == "chatgpt" and st["status"] == "ready" and st["semantic_search"]
    res = app.c.search.execute("먹거리 부스")
    assert res["total"] >= 1 and res["semantic"] == "on"
    run = app.c.runs.start(str(uuid.uuid4()), "축제 자료 찾아줘")  # 예전 방식(검색 의도 해석)도 구독 모델로
    app.settle()
    assert app.c.runs.get(run["run_id"])["status"] == "succeeded" and guard.calls == []


def test_전환_전_대기_작업은_멈춰_두고_고르면_ChatGPT로_다시_처리(env):
    app, fake, auth, guard, clock = env
    a = app.put_text("학교 축제 부스 배치 계획")
    app.c.stages.run(app.c.queue.lease())  # 추출만(로컬 모드에서 GPT 작업은 대기)
    r = to_cloud(app)
    assert r["held_jobs"] >= 1
    app.settle()
    assert app.c.ai_control.get()["switched_jobs"] >= 1 and gpt_calls(guard) == []
    before_docs = app.val("SELECT COUNT(*) FROM documents")
    ai_routing.resume_switched(app.c.deps)
    app.settle()
    doc = app.c.get_document.execute(a["document_id"])
    assert doc["ai_status"] == "succeeded" and guard.calls == []
    assert app.val("SELECT COUNT(*) FROM documents") == before_docs  # 중복 자료 없음
    assert app.val("SELECT COUNT(*) FROM jobs WHERE status='paused' AND error_code='mode_switched'") == 0


def test_로그인_만료면_멈추고_반복하지_않으며_재연결_뒤_그_작업만_이어서(env):
    app, fake, auth, guard, clock = env
    to_cloud(app)
    clock.t += 3600
    fake.refresh_fail = "refresh_token_expired"
    a = app.put_text("학교 축제 부스 배치 계획")
    app.settle()
    assert fake.n_refresh == 1  # 한 번 시도 후 멈춤
    app.c.ai_control.refresh()
    app.settle()
    assert fake.n_refresh == 1
    assert app.c.get_document.execute(a["document_id"])["text_status"] == "succeeded"  # 원본·텍스트 검색은 그대로
    assert app.c.search.execute("부스")["total"] >= 1
    fake.refresh_fail = None
    connect(auth, fake)
    app.settle()
    assert app.c.get_document.execute(a["document_id"])["ai_status"] == "succeeded" and guard.calls == []


def test_한도_초과는_정해진_시간_동안_새_호출을_멈춘다(env):
    app, fake, auth, guard, clock = env
    to_cloud(app)
    fake.responses = [err(429, "subscription_sharing_usage_limit_exceeded")] * 50
    app.put_text("학교 축제 부스 배치 계획")
    app.settle()
    n = len(fake.api_calls())
    app.c.ai_control.refresh()
    app.settle()
    assert len(fake.api_calls()) == n and "한도" in app.c.ai_control.get()["detail"]
    clock.t += 1801
    fake.responses = [cloud_reply] * 50
    app.settle()
    assert app.val("SELECT COUNT(*) FROM jobs WHERE status='paused' AND error_code LIKE 'cloud_%'") == 0


def test_의미_색인은_index_id가_같을_때만_쓰고_새_모델은_배경에서_다시_만든_뒤_전환(env):
    app, fake, auth, guard, clock = env
    to_cloud(app)
    app.put_text("학교 축제 부스 배치 계획")
    app.settle()
    assert app.c.search.execute("부스")["semantic"] == "on"
    old = app.val("SELECT COUNT(*) FROM seg_vectors2 WHERE index_id='bge-m3-onnx@test'")
    app.c.deps.embedder = FakeEmbedder("bge-m3-onnx@v2")  # 차원은 같고 모델 식별자만 다름
    assert app.c.search.execute("부스")["semantic"] == "indexing"  # 섞지 않음(키워드 검색은 계속)
    assert app.c.search.execute("부스")["total"] >= 1
    app.settle()  # 배경 재생성 → 검증 → 전환(재업로드·재분석 없음)
    st = app.c.semantic.state()
    assert st["active"] == "bge-m3-onnx@v2" and st["done"] == st["total"] and st["checks"]["norms_ok"]
    assert app.c.search.execute("부스")["semantic"] == "on"
    assert app.val("SELECT COUNT(*) FROM seg_vectors2 WHERE index_id='bge-m3-onnx@test'") == old
    assert guard.calls == []


def test_임베더가_없어도_저장과_키워드_검색은_된다(env):
    app, fake, auth, guard, clock = env
    to_cloud(app)
    app.c.deps.embedder = FakeEmbedder(up=False)
    app.put_text("학교 축제 부스 배치 계획")
    app.settle()
    res = app.c.search.execute("부스")
    assert res["total"] >= 1 and res["semantic"] == "paused"


def test_ChatGPT_모드에서는_로컬로_시작할_수_없고_예전_로컬_실행은_Ollama를_부르지_않는다(env):
    app, fake, auth, guard, clock = env
    m = app.c.postings.analyze("old-local", "필수: React", provider="local")  # 전환 전에 로컬로 시작
    to_cloud(app)
    with pytest.raises(Invalid):
        app.c.postings.analyze("new-local", "필수: React", provider="local")
    app.settle()
    v = app.c.postings.get(m["match_id"])
    assert v["status"] == "failed" and v["ai_error"]["kind"] == "mode_switched" and gpt_calls(guard) == []
    app.c.postings.retry(m["match_id"])  # ‘다시 처리’ → ChatGPT
    app.settle()
    v = app.c.postings.get(m["match_id"])
    assert v["ai_provider"] == "chatgpt" and v["status"] in ("complete", "partial") and guard.calls == []
