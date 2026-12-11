"""브라우저 확인(Playwright): 메인·필름 롤·검색·공고·지도 화면과 X04·T25 제스처. 개발 서버(scripts/dev_server.py)가 떠 있어야 한다.

    python tests/e2e/ui_check.py http://localhost:8765 out_dir
"""
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8765"
out = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/ui")
out.mkdir(parents=True, exist_ok=True)
res: dict = {}

with sync_playwright() as p:
    b = p.chromium.launch(args=["--use-gl=swiftshader", "--enable-webgl", "--ignore-gpu-blocklist"])
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    pg.goto(base + "/")
    pg.wait_for_timeout(1500)
    pg.screenshot(path=str(out / "01_home.png"))
    res["home_cans"] = pg.locator(".can").count()

    # 필름 통 열기: 컷이 3개 이상인 통
    rolls = pg.evaluate("fetch('/api/v1/rolls?scope=recent').then(r=>r.json())")
    target = next(r for r in rolls["items"] if r["count"] >= 3 and r["kind"] != "system")
    pg.locator(f".can[aria-label^='{target['name']} 필름 열기']").click()
    pg.wait_for_timeout(1200)
    pg.screenshot(path=str(out / "02_film.png"))
    strip = pg.locator("[data-testid=film-strip]")
    box = strip.bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.45
    sel0 = pg.locator(".vcell[aria-selected=true]").get_attribute("data-doc")
    pg.evaluate("window.__inkwellOpenCount = 0")
    # X04: 6px 넘게 끌었다가 시작점으로 돌아와 놓기
    pg.mouse.move(cx, cy)
    pg.mouse.down()
    pg.mouse.move(cx - 30, cy, steps=5)
    pg.mouse.move(cx, cy, steps=5)
    pg.mouse.up()
    pg.wait_for_timeout(500)
    res["X04_open_count"] = pg.evaluate("window.__inkwellOpenCount || 0")
    res["X04_viewer_open"] = pg.locator(".viewer").count()
    res["X04_selected_same"] = pg.locator(".vcell[aria-selected=true]").get_attribute("data-doc") == sel0
    # 왼쪽 드래그 = 펼침(다음 컷)
    pg.mouse.move(cx, cy)
    pg.mouse.down()
    pg.mouse.move(cx - 160, cy, steps=8)
    pg.mouse.up()
    pg.wait_for_timeout(600)
    res["drag_left_moves_next"] = pg.locator(".vcell[aria-selected=true]").get_attribute("data-doc") != sel0
    res["drag_left_open_count"] = pg.evaluate("window.__inkwellOpenCount || 0")
    # 키보드: → 끝에서 멈춤
    for _ in range(target["count"] + 2):
        pg.keyboard.press("ArrowRight")
    pg.wait_for_timeout(500)
    last = pg.locator(".vcell").last.get_attribute("data-doc")
    res["arrow_stops_at_end"] = pg.locator(".vcell[aria-selected=true]").get_attribute("data-doc") == last
    pg.screenshot(path=str(out / "03_film_end.png"))
    # 클릭(선택된 컷을 다시 누름) → 원문
    sel = pg.locator(".vcell[aria-selected=true]")
    sb = sel.bounding_box()
    pg.mouse.click(sb["x"] + sb["width"] / 2, sb["y"] + sb["height"] / 2)
    pg.wait_for_timeout(800)
    res["click_opens_original"] = pg.locator(".viewer").count() == 1
    pg.screenshot(path=str(out / "04_original.png"))
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)
    res["esc_closes_viewer_first"] = pg.locator(".viewer").count() == 0 and pg.locator("[data-testid=film-strip]").count() == 1
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(600)
    res["esc_then_closes_roll"] = pg.locator("[data-testid=film-strip]").count() == 0

    # 검색
    pg.fill("#q", "무선 마이크")
    pg.keyboard.press("Enter")
    pg.wait_for_timeout(1500)
    pg.screenshot(path=str(out / "05_search.png"))
    res["search_hits"] = pg.locator(".hit").count()
    pg.locator(".locb").first.click()
    pg.wait_for_timeout(800)
    pg.screenshot(path=str(out / "06_search_locator.png"))
    pg.keyboard.press("Escape")
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)

    # 공고 맞춤
    pg.get_by_role("button", name="공고 맞춤").click()
    pg.fill("textarea", "웹 프론트엔드 개발자\n역할: 프론트엔드\n필수: React, TypeScript\n우대: Docker")
    pg.get_by_role("button", name="내 작업물과 맞춰 보기").click()
    pg.wait_for_timeout(3500)
    pg.screenshot(path=str(out / "07_posting.png"))
    res["posting_has_68"] = pg.locator(".score", has_text="68").count() >= 1
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)

    # 지도
    pg.get_by_role("button", name="근거 지도").click()
    pg.wait_for_timeout(2500)
    pg.screenshot(path=str(out / "08_map.png"))
    res["map_canvas"] = pg.locator("#mapStage canvas").count()
    st = pg.locator("#mapStage").bounding_box()
    if st:
        pg.mouse.move(st["x"] + 200, st["y"] + 200)
        pg.mouse.down()
        for i in range(40):
            pg.mouse.move(st["x"] + 200 + i * 6, st["y"] + 200 + (i % 5), steps=1)
            pg.wait_for_timeout(25)
        pg.mouse.up()
        pg.wait_for_timeout(1200)
        res["map_fps_swiftshader"] = pg.evaluate("window.__inkwellFps || null")
    pg.keyboard.press("Escape")

    # 예시 체험(T25): 체험 전후 실제 자료 수 불변
    before = pg.evaluate("fetch('/api/v1/documents').then(r=>r.json()).then(j=>j.total)")
    pg.get_by_role("button", name="예시로 체험").click()
    pg.wait_for_timeout(800)
    pg.screenshot(path=str(out / "09_demo.png"))
    res["demo_cans"] = pg.locator(".can").count()
    pg.get_by_role("button", name="체험 끝내기").click()
    pg.wait_for_timeout(800)
    after = pg.evaluate("fetch('/api/v1/documents').then(r=>r.json()).then(j=>j.total)")
    res["T25_demo_isolated"] = before == after
    res["page_errors"] = errors
    b.close()

print(json.dumps(res, ensure_ascii=False, indent=1))
