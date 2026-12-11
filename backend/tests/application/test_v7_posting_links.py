"""2026-12-07 공고 링크: 이미지형 공고 OCR(긴 이미지 하단까지) → 요건(근거 위치) → 추천, 가져오기 실패 → 첨부로 이어가기,
추천 범위 폴더 안 이력서·포트폴리오(낱개 등록 없음)."""
import io
import uuid

import pytest
from PIL import Image

from inkwell.adapters.visual_fetch import Fetched, FetchBlocked
from inkwell.folders.application import FolderFile
from inkwell.posting.sources import pick_main
from support.harness import App

# 색으로 ‘글자’를 표시한 가짜 공고 이미지: 띠 색 → OCR이 읽을 줄
BANDS = {(250, 0, 0): "필수: React, TypeScript", (0, 0, 250): "우대: Docker", (0, 250, 0): "역할: 프론트엔드"}


def png(w, h, bands):
    im = Image.new("RGB", (w, h), (255, 255, 255))
    for (y0, y1, color) in bands:
        for y in range(y0, y1):
            for x in range(0, w, 1):
                im.putpixel((x, y), color)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def fake_ocr(data):
    im = Image.open(io.BytesIO(data)).convert("RGB")
    W, H = im.size
    lines = []
    for y in range(0, H, 10):
        c = im.getpixel((W // 2, y))
        t = BANDS.get(c)
        if t and (not lines or lines[-1][0] != t):
            lines.append((t, (0.1, y / H, 0.9, min(1, (y + 10) / H))))
    return lines, (W, H)


class FakeWeb:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def fetch(self, url, ua=None):
        self.calls.append(url)
        if url not in self.pages:
            raise FetchBlocked("접속이 막혔어요(403)")
        body, ctype = self.pages[url]
        return Fetched(url, 200, ctype, body)


TALL = png(800, 6000, [(200, 260, (250, 0, 0)), (5700, 5760, (0, 0, 250))])  # 우대 조건은 맨 아래(하단)에만
PAGE = """<html><head><title>[INKWELL] 프론트엔드 개발자 채용</title></head><body>
<header><img src="/logo.png" alt="회사 로고"></header><nav>메뉴 채용 홈</nav>
<div class="ad-banner"><img src="/ad.png"></div>
<div id="job_detail" class="detail-view"><h2>모집 요강</h2><p>상세 내용은 아래 이미지를 확인하세요</p><img src="/jd.png" alt="상세요강"></div>
<div class="other-list"><h3>다른 공고</h3><ul><li>백엔드 개발자 모집 필수: Spring</li></ul></div>
<footer>회사 주소</footer></body></html>"""


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path, ocr=fake_ocr)
    a.web = FakeWeb({"https://jobs.example.com/p/1": (PAGE.encode(), "text/html; charset=utf-8"), "https://jobs.example.com/jd.png": (TALL, "image/png"),
                     "https://jobs.example.com/logo.png": (png(120, 40, []), "image/png"), "https://jobs.example.com/ad.png": (png(900, 120, []), "image/png")})
    a.c.deps.fetcher = a.web
    return a


def seed_mine(app):
    did = app.put_file("쇼핑몰 회고.md", "쇼핑몰 프로젝트 회고\n\n내가 React와 TypeScript로 프론트엔드 화면을 개발했다.".encode())["document_id"]
    app.settle()
    return did


def test_본문_영역만_고르고_로고·광고·다른_공고는_뺀다():
    title, texts, imgs, frames = pick_main(PAGE)
    assert "프론트엔드" in title and any("모집 요강" in t for t in texts)
    assert [i["src"] for i in imgs] == ["/jd.png"] and not any("Spring" in t for t in texts)


def test_이미지형_공고_링크_하단_조건까지_읽고_근거_위치와_추천(app):
    mine = seed_mine(app)
    before = app.c.list_documents.execute("active")["total"]
    m = app.c.intake.start_url(str(uuid.uuid4()), "https://jobs.example.com/p/1")
    assert m["status"] == "fetching"
    app.w.drain(20)
    r = app.c.postings.get(m["match_id"])
    assert r["status"] in ("complete", "partial"), r
    assert r["fetch"]["status"] == "ok" and r["fetch"]["stats"]["images_read"] == 1 and "https://jobs.example.com/ad.png" not in app.web.calls
    assert "https://jobs.example.com/logo.png" not in app.web.calls  # 로고는 받지도 않음(이름으로 거름)
    req = {x["name"]: x for x in r["req"]}
    pref = {x["name"]: x for x in r["pref"]}
    assert {"React", "TypeScript"} <= set(req) and "Docker" in pref  # Docker는 6000px 이미지의 맨 아래
    src = pref["Docker"]["source"]
    assert src["loc"]["kind"] == "image" and src["loc"]["rect"][1] > 0.9  # 근거 = 이미지 하단 영역
    data, mime = app.c.intake.asset(m["match_id"], src["loc"]["asset"])
    assert mime == "image/png" and data == TALL
    pick = next(p for p in r["picks"] if p["document_id"] == mine)
    assert pick["recommended"] and "필수 React ↔ 쇼핑몰 회고" in pick["line"]
    assert app.c.list_documents.execute("active")["total"] == before  # 공고는 저장하지 않음(임시)
    saved = app.c.postings.save(m["match_id"], "k1")  # ‘자료실에도 저장’: 원문 + 이미지 사본
    assert saved["status"] == "saved" and saved["assets_saved"] == 1


def test_가져오기_실패하면_첨부로_같은_분석을_이어간다(app):
    seed_mine(app)
    m = app.c.intake.start_url(str(uuid.uuid4()), "https://blocked.example.com/job/9")
    app.w.drain(20)
    r = app.c.postings.get(m["match_id"])
    assert r["status"] == "fetch_failed" and r["waiting_reason"] == "본문을 가져오지 못했어요" and r["fetch"]["notes"]
    shot = png(800, 400, [(50, 80, (250, 0, 0)), (200, 230, (0, 250, 0))])
    app.c.intake.attach(m["match_id"], shot, "캡처.png", "image/png")
    app.w.drain(20)
    r = app.c.postings.get(m["match_id"])
    assert r["status"] in ("complete", "partial") and {x["name"] for x in r["req"]} >= {"React"}
    assert r["recommended_count"] >= 1


def test_읽지_못한_조건은_만들지_않는다(app):
    m = app.c.intake.start_url(str(uuid.uuid4()), "https://jobs.example.com/p/1")
    app.c.deps.fetcher = FakeWeb({"https://jobs.example.com/p/1": ("<html><body><div id='job_detail'><p>상세는 이미지</p><img src='/x.png'></div></body></html>".encode(), "text/html")})
    app.w.drain(20)
    r = app.c.postings.get(m["match_id"])
    assert r["status"] == "fetch_failed" or (not r.get("req") and r["fetch"]["status"] != "ok")


def test_추천_범위_폴더_안_이력서·포트폴리오(app):
    before = app.c.list_documents.execute("active")["total"]
    fid = app.c.create_folder.execute("f1", "포트폴리오")["document_id"]
    app.c.add_folder_files.execute(fid, [
        FolderFile("2026/이력서.md", "", ["이력서\n\n내가 React와 TypeScript로 쇼핑몰 화면을 개발했다.".encode()]),
        FolderFile("2026/팀 포트폴리오.md", "", ["포트폴리오\n\nDocker 배포는 다른 팀원이 담당했다. React 화면 참고.".encode()]),
        FolderFile("사진/여행.md", "", ["여행 사진 메모".encode()])])
    after_folder = app.c.list_documents.execute("active")["total"]
    jobs_before = app.val("SELECT COUNT(*) FROM jobs")
    m = app.c.postings.analyze(str(uuid.uuid4()), "역할: 프론트엔드\n필수: React, TypeScript\n우대: Docker", scope=[fid])
    app.w.drain(30)
    r = app.c.postings.get(m["match_id"])
    rows = {p["entry"]["path"]: p for p in r["picks"] + r["review_candidates"] if p.get("entry")}
    assert "2026/이력서.md" in rows and rows["2026/이력서.md"]["recommended"]
    assert rows["2026/이력서.md"]["entry"]["location"] == "포트폴리오 → 2026 → 이력서.md"
    assert "필수 React ↔ 포트폴리오 → 2026 → 이력서.md" in rows["2026/이력서.md"]["line"]
    cov = r["coverage"]["folders"]
    assert cov["files"] == 3 and cov["candidates"] == 2 and cov["not_candidates"] == 1 and not cov["waiting"]
    assert app.c.list_documents.execute("active")["total"] == after_folder == before + 1  # 낱개 자료로 등록하지 않음
    assert app.val("SELECT COUNT(*) FROM jobs") == jobs_before
    data, _, name = app.c.open_folder_file.execute(fid, "2026/이력서.md")
    assert name == "이력서.md" and "React" in data.decode()


def test_NAT64_주소는_안에_든_IPv4로_내부_여부를_판정한다(monkeypatch):
    """NAT64 망(2026-12-09)에서 공고 사이트가 64:ff9b::/96 주소로도 풀려 모두 ‘내부 주소’로 막히던 문제."""
    import socket
    import pytest
    from inkwell.adapters import visual_fetch as vf

    def fake(addr):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(10, 1, 6, "", (addr, 0, 0, 0))])
    fake("64:ff9b::4c4c:1515")  # 76.76.21.21
    vf._check_host("groupby.kr")
    fake("64:ff9b::a00:1")  # 10.0.0.1
    with pytest.raises(vf.FetchBlocked):
        vf._check_host("evil.example")
