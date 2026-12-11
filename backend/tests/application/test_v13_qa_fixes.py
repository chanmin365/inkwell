"""2026-12-09 ChatGPT 전환 QA 결함 수정(CG-QA-01~05 + 자연어 검색 모델 고정). 구독 응답은 모의(FakeOpenAi)."""
import uuid

import pytest

from application.test_v12_cloud_mode import FakeEmbedder, cloud_reply, gpt_calls, to_cloud
from application.test_v7_posting_links import PAGE, TALL, FakeWeb, fake_ocr, png
from inkwell import ai_routing
from inkwell.adapters.ai.chatgpt import ChatGptAuth, ChatGptService, TokenStore
from inkwell.adapters.ai.local_ai import ScriptedAi
from inkwell.ai_routing import ModeAi
from inkwell.folders.application import FolderFile
from inkwell.search.application import contentful
from inkwell.shared.kernel import Conflict
from support.fake_openai import FakeOpenAi, connect
from support.harness import App

MINE = "쇼핑몰 회고\n\n내가 React와 TypeScript로 프론트엔드 화면을 개발했다. 비밀표식-내자료-4417"


class Clock:
    t = 1_800_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    (tmp_path / "lib").mkdir()
    app = App(tmp_path / "lib", ocr=fake_ocr)
    fake = FakeOpenAi(Clock())
    auth = ChatGptAuth(TokenStore(tmp_path / "secrets"), transport=fake, clock=fake.clock, sleep=lambda s: None)
    d = app.c.deps
    guard = ScriptedAi(down=True)
    d.cloud, d.embedder = ChatGptService(auth), FakeEmbedder()
    d.ai = ModeAi(d.db, guard, d.cloud)
    connect(auth, fake)
    fake.responses = [cloud_reply] * 500
    to_cloud(app)
    return app, fake, guard


def counts(app):
    return {t: app.val(f"SELECT COUNT(*) FROM {t}") for t in ("documents", "memberships", "rolls")}


# ───────────── CG-QA-01 일시 중지 ─────────────
def test_일시_중지_중에는_새_GPT_호출이_0건이고_저장·검색·원문은_계속(env):
    app, fake, guard = env
    app.put_text("학교 축제 부스 배치 계획\n운동장 동쪽 먹거리 부스")
    app.settle()
    app.c.ai_control.pause()
    n = len(fake.api_calls())
    b = app.put_text("도서관 야간 개방 계획\n시험 기간 저녁 9시까지")
    m = app.c.postings.analyze("p-paused", "필수: React", provider="chatgpt")
    plan = app.c.runs.start(str(uuid.uuid4()), "축제 자료 찾아줘", mode="plan")
    nl = app.c.runs.start(str(uuid.uuid4()), "축제 자료 찾아줘")
    app.settle()
    assert len(fake.api_calls()) == n and gpt_calls(guard) == []  # 신규 GPT 호출 0건
    assert app.c.get_document.execute(b["document_id"])["text_status"] == "succeeded"
    assert app.c.search.execute("도서관")["total"] >= 1
    assert app.c.search.execute("먹거리 부스")["semantic"] == "on"
    assert "일시 중지" in app.c.runs.get(plan["run_id"])["waiting"] and "일시 중지" in app.c.runs.get(nl["run_id"])["waiting"]
    p = app.c.postings.get(m["match_id"])
    assert p["status"] == "processing" and "일시 중지" in (p.get("waiting_reason") or ""), p.get("waiting_reason")
    docs = app.val("SELECT COUNT(*) FROM documents")
    app.c.ai_control.resume()
    app.settle()
    assert app.c.runs.get(plan["run_id"])["status"] == "succeeded" and app.c.runs.get(nl["run_id"])["status"] == "succeeded"
    assert app.c.postings.get(m["match_id"])["status"] in ("complete", "partial")
    assert app.c.get_document.execute(b["document_id"])["ai_status"] == "succeeded"
    assert app.val("SELECT COUNT(*) FROM documents") == docs
    assert app.val("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running','paused') AND COALESCE(error_code,'') NOT IN ('in_trash','in_folder')") == 0


# ───────────── CG-QA-02 기준점 변경 뒤 예전 카드 ─────────────
def match_run(app, mid):
    r = app.c.runs.start(str(uuid.uuid4()), "이 공고에 맞는 내 작업물", conditions={"intent": "match", "ownership": "own"}, posting_session_id=mid)
    app.settle()
    return app.c.runs.get(r["run_id"])


def test_기준점을_바꾸면_예전_추천_카드로_모으기를_열거나_확정할_수_없다(tmp_path):
    app = App(tmp_path, topics={"쇼핑몰": ["쇼핑몰"]})
    app.put_file("쇼핑몰 회고.md", MINE.encode())
    app.settle()
    m = app.c.postings.analyze("pk-th", "역할: 프론트엔드\n필수: React, TypeScript\n우대: Docker")
    app.settle()
    old = match_run(app, m["match_id"])
    assert old["result"]["recommended_count"] >= 1
    child = app.c.runs.start(str(uuid.uuid4()), source_run_id=old["run_id"])  # 확인창을 연 상태
    app.c.rec_settings.set(81)
    before = counts(app)
    app.settle()
    v = app.c.runs.get(child["run_id"])
    assert v["status"] == "failed" and "기준점" in v["error"] and counts(app) == before
    with pytest.raises(Conflict):
        app.c.runs.start(str(uuid.uuid4()), source_run_id=old["run_id"])
    assert counts(app) == before
    app.c.rec_settings.set(50)
    new = match_run(app, m["match_id"])
    c = app.c.runs.start(str(uuid.uuid4()), source_run_id=new["run_id"])
    app.settle()
    assert app.c.runs.get(c["run_id"])["status"] == "succeeded" and app.val("SELECT COUNT(*) FROM memberships") > before["memberships"]


def test_요건을_고치면_예전_추천_카드로_모을_수_없다(tmp_path):
    app = App(tmp_path, topics={"쇼핑몰": ["쇼핑몰"]})
    app.put_file("쇼핑몰 회고.md", MINE.encode())
    app.settle()
    m = app.c.postings.analyze("pk-req", "역할: 프론트엔드\n필수: React")
    app.settle()
    old = match_run(app, m["match_id"])
    app.c.postings.edit_requirements(m["match_id"], {"required": [{"name": "Vue"}], "preferred": [], "roles": []})
    with pytest.raises(Conflict):
        app.c.runs.start(str(uuid.uuid4()), source_run_id=old["run_id"])


# ───────────── CG-QA-03 입력 유형별 전송 항목 ─────────────
def test_본문_입력은_공고_본문만_보낸다(env):
    app, fake, guard = env
    app.put_text(MINE)
    app.settle()
    k = len(fake.sent_text())
    app.c.postings.analyze("t1", "[합성 공고] 예시랩\n필수: React", provider="chatgpt")
    app.settle()
    sent = fake.sent_text()[k:]
    assert "예시랩" in sent and "비밀표식-내자료-4417" not in sent


def test_링크는_맥이_받아_읽은_공고_텍스트만_보낸다(env):
    app, fake, guard = env
    app.c.deps.fetcher = FakeWeb({"https://jobs.example.com/p/1": (PAGE.encode(), "text/html; charset=utf-8"), "https://jobs.example.com/jd.png": (TALL, "image/png"),
                                  "https://jobs.example.com/logo.png": (png(120, 40, []), "image/png"), "https://jobs.example.com/ad.png": (png(900, 120, []), "image/png")})
    app.put_text(MINE)
    app.settle()
    k = len(fake.sent_text())
    app.c.intake.start_url(str(uuid.uuid4()), "https://jobs.example.com/p/1", provider="chatgpt")
    app.settle()
    sent = fake.sent_text()[k:]
    assert "모집 요강" in sent and "비밀표식-내자료-4417" not in sent and "iVBOR" not in sent


def test_첨부_이미지는_OCR_텍스트만_보낸다(env):
    app, fake, guard = env
    k = len(fake.sent_text())
    app.c.intake.start_file(str(uuid.uuid4()), TALL, "jd.png", "image/png", provider="chatgpt")
    app.settle()
    sent = fake.sent_text()[k:]
    assert "Docker" in sent and "iVBOR" not in sent


def test_고른_폴더의_후보만_보내고_고르지_않은_폴더·후보가_아닌_파일·닫힌_공고는_보내지_않는다(env):
    app, fake, guard = env
    f1 = app.c.create_folder.execute("f1", "포트폴리오")["document_id"]
    app.c.add_folder_files.execute(f1, [FolderFile("2026/이력서.md", "", ["이력서\n내가 React로 화면을 개발했다. 후보표식-1".encode()]),
                                        FolderFile("사진/여행.md", "", ["여행 메모 후보아님표식-2".encode()])])
    f2 = app.c.create_folder.execute("f2", "다른 폴더")["document_id"]
    app.c.add_folder_files.execute(f2, [FolderFile("이력서.md", "", ["이력서 고르지않은표식-3".encode()])])
    app.settle()
    k = len(fake.sent_text())
    app.c.postings.analyze("fold", "필수: React", scope=[f1], provider="chatgpt")
    app.settle()
    sent = fake.sent_text()[k:]
    assert "후보표식-1" in sent and "이력서" in sent
    assert "후보아님표식-2" not in sent and "고르지않은표식-3" not in sent
    m2 = app.c.postings.analyze("fold2", "필수: React", scope=[f2], provider="chatgpt")
    app.c.postings.close(m2["match_id"])
    k = len(fake.sent_text())
    app.settle()
    assert "고르지않은표식-3" not in fake.sent_text()[k:]


# ───────────── CG-QA-04 대기 사유 ─────────────
def test_ChatGPT_모드의_대기_사유는_로컬_AI가_아니라_실제_원인(env):
    app, fake, guard = env
    app.c.ai_control.pause()
    r = app.c.runs.start(str(uuid.uuid4()), "축제 찾아줘")
    w = app.c.runs.get(r["run_id"]).get("waiting") or ""
    assert "로컬 AI" not in w and "일시 중지" in w
    app.c.ai_control.resume()
    app.c.deps.cloud.auth.store_hold = None
    with app.c.deps.cloud.auth.store.locked() as d:
        d["hold"] = {"kind": "limit", "until": fake.clock() + 600}
    r2 = app.c.runs.start(str(uuid.uuid4()), "부스 찾아줘")
    w2 = app.c.runs.get(r2["run_id"]).get("waiting") or ""
    assert "한도" in w2 and "로컬 AI" not in w2


# ───────────── CG-QA-05 의미 근거·순위 ─────────────
def test_내용_없는_구간은_근거가_아니고_정확한_제목·코드가_먼저(env):
    app, fake, guard = env
    assert not contentful("~~") and not contentful("— · —") and contentful("별자리 관측")
    app.put_file("QX-2041 설계서.md", "QX-2041 설계서\n\n~~\n\n장비 배치 설계".encode())
    app.put_text("설계 일반론 메모\n\n설계할 때 고려할 점")
    app.settle()
    res = app.c.search.execute("QX-2041")
    assert res["hits"][0]["title"].startswith("QX-2041")
    for h in res["hits"]:
        assert all(contentful(e.get("quote", "")) for e in h["evidence"] if h["match_type"] == "semantic")


# ───────────── 자연어 검색 해석의 모델 고정 ─────────────
def test_자연어_검색_해석은_만들_때의_방식으로(tmp_path):
    (tmp_path / "lib").mkdir()
    app = App(tmp_path / "lib")
    fake = FakeOpenAi(Clock())
    auth = ChatGptAuth(TokenStore(tmp_path / "secrets"), transport=fake, clock=fake.clock, sleep=lambda s: None)
    app.c.deps.cloud = ChatGptService(auth)
    connect(auth, fake)
    fake.responses = [cloud_reply] * 10
    ai_routing.set_default(app.c.deps, "chatgpt")
    r = app.c.runs.start(str(uuid.uuid4()), "축제 자료 찾아줘")
    assert app.c.runs.get(r["run_id"])["ai_provider"] == "chatgpt"
    ai_routing.set_default(app.c.deps, "local")
    n_local = app.ai.calls.count("interpret")
    app.settle()
    assert app.c.runs.get(r["run_id"])["status"] == "succeeded"
    assert len(fake.api_calls()) == 1 and app.ai.calls.count("interpret") == n_local
