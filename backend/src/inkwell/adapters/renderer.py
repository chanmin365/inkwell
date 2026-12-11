"""공개 공고 페이지 렌더링 캡처(2026-12-07, 사용자 승인: Playwright + Chromium을 api 이미지에 추가).

화면에 그려져야만 상세 이미지가 보이는 공고를 맥 안의 헤드리스 Chromium으로 열어 본문 영역을 캡처한다.
- 내부 주소(사설·루프백·링크로컬)로 가는 요청은 모두 막는다(SSRF 가드: SafeFetcher와 같은 검사).
- 끝까지 스크롤해 늦게 뜨는 이미지를 불러오고, 본문 후보 요소(상세·content·article 등)를 골라 그 영역만 세로로 나눠 캡처한다.
- 쿠키·로그인 정보 없이 새 컨텍스트로 연다(공개 페이지만).
사용처: posting.application.Postings.process_fetch(워커) → posting.sources.gather(render=...).
Playwright가 설치돼 있지 않으면 None을 돌려 ‘본문을 가져오지 못했어요 + 캡처 첨부’로 이어진다.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

MAIN_SELECTORS = ["#job_detail", "[class*=detail]", "[id*=detail]", "[class*=content]", "article", "main", "[class*=view]", "body"]
SHOT_H, MAX_SHOTS = 1800, 8


class PageRenderer:
    def __init__(self, timeout_ms: int = 25000) -> None:
        self.timeout_ms = timeout_ms

    def available(self) -> bool:
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except Exception:
            return False

    def __call__(self, url: str) -> dict[str, Any] | None:
        try:
            from playwright.sync_api import sync_playwright
        except Exception:
            return None
        from inkwell.adapters.visual_fetch import FetchBlocked, _check_host
        from inkwell.posting.sources import BROWSER_UA

        def guard(route: Any) -> None:
            host = urlsplit(route.request.url).hostname or ""
            try:
                if route.request.url.startswith(("http://", "https://")):
                    _check_host(host)
                elif not route.request.url.startswith(("data:", "blob:", "about:")):
                    return route.abort()
            except FetchBlocked:
                return route.abort()
            return route.continue_()

        with sync_playwright() as p:
            b = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                ctx = b.new_context(user_agent=BROWSER_UA, viewport={"width": 1100, "height": 1400}, locale="ko-KR")
                page = ctx.new_page()
                page.route("**/*", guard)
                page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                try:
                    page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                for _ in range(30):  # 늦게 뜨는 이미지까지
                    page.mouse.wheel(0, 1600)
                    page.wait_for_timeout(250)
                page.wait_for_timeout(800)
                target = None
                best = 0.0
                for sel in MAIN_SELECTORS:
                    for el in page.query_selector_all(sel)[:20]:
                        bb = el.bounding_box()
                        if not bb or bb["width"] < 300 or bb["height"] < 300:
                            continue
                        txt = (el.inner_text() or "")[:20000]
                        imgs = len(el.query_selector_all("img"))
                        score = sum(txt.count(w) for w in ("자격", "우대", "담당", "모집", "필수")) * 3 + imgs * 2 + min(bb["height"], 20000) / 2000
                        if score > best:
                            best, target = score, el
                    if target and sel != "body" and best > 6:
                        break
                target = target or page.query_selector("body")
                bb = target.bounding_box() or {"x": 0, "y": 0, "width": 1100, "height": 1400}
                text = target.inner_text() or ""
                shots: list[bytes] = []
                y, end = bb["y"], bb["y"] + bb["height"]
                while y < end and len(shots) < MAX_SHOTS:  # 긴 본문은 세로로 나눠 캡처(하단 조건까지)
                    h = min(SHOT_H, end - y)
                    shots.append(page.screenshot(clip={"x": bb["x"], "y": y, "width": bb["width"], "height": h}, full_page=True))
                    y += h
                return {"url": page.url, "text": text, "shots": shots}
            finally:
                b.close()
