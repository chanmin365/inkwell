"""브라우저 일괄 업로드 확인: 파일 10개, 같은 이름이 든 하위 폴더 구조, 200MB 초과 파일이 섞인 묶음.
화면의 ‘총·저장·실패’와 서버에 실제 저장된 Capture 수를 비교한다.

    python tests/e2e/batch_check.py http://localhost:8765
"""
import json
import sys

from playwright.sync_api import sync_playwright

base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8765"
JS = """
async ([kind, n]) => {
  const before = (await (await fetch('/api/v1/documents')).json()).total;
  const mk = (name, text) => new File([text], name, {type: 'text/plain', lastModified: 1700000000000});
  let entries = [];
  if (kind === 'ten') entries = Array.from({length: 10}, (_, i) => ({file: mk(`메모${i}.txt`, `일괄 업로드 시험 ${n} 파일 ${i}`), path: `메모${i}.txt`}));
  if (kind === 'folder') entries = ['수업/1주차/README.txt', '수업/2주차/README.txt', '수업/2주차/심화/README.txt', '수업/개요.txt']
      .map((p, i) => ({file: mk(p.split('/').pop(), `폴더 시험 ${n} ${p} 내용 ${i}`), path: p}));
  if (kind === 'big') {
    entries = Array.from({length: 4}, (_, i) => ({file: mk(`정상${i}.txt`, `한도 시험 ${n} ${i}`), path: `정상${i}.txt`}));
    entries.splice(2, 0, {file: new File([new Uint8Array(201 * 1024 * 1024)], '큰파일.bin', {lastModified: 1}), path: '큰파일.bin'});
  }
  window.__inkwellUpload(entries);
  const box = () => document.querySelector('[data-testid=batch-summary]')?.textContent || '';
  for (let i = 0; i < 300; i++) { await new Promise(r => setTimeout(r, 200)); if (/보내는 중/.test(box()) === false && box()) break; }
  const after = (await (await fetch('/api/v1/documents')).json()).total;
  return {summary: box(), docsAdded: after - before};
}
"""
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    pg.goto(base + "/")
    pg.wait_for_timeout(1000)
    res = {}
    for kind in ("ten", "folder", "big"):
        res[kind] = pg.evaluate(JS, [kind, kind])
        if kind == "big":
            pg.get_by_text("실패 1개 보기").click()
            res[kind]["failed_line"] = pg.locator("[data-testid=batch-failed]").inner_text()
            before = pg.evaluate("fetch('/api/v1/documents').then(r=>r.json()).then(j=>j.total)")
            pg.get_by_role("button", name="실패한 파일만 다시 시도").click()
            pg.wait_for_timeout(3000)
            res[kind]["after_retry_summary"] = pg.locator("[data-testid=batch-summary]").inner_text()
            res[kind]["docs_added_by_retry"] = pg.evaluate("fetch('/api/v1/documents').then(r=>r.json()).then(j=>j.total)") - before
    caps = pg.evaluate("fetch('/api/v1/documents').then(r=>r.json()).then(async j=>{const out=[];for(const d of j.items){const f=await (await fetch('/api/v1/documents/'+d.document_id)).json();for(const c of f.captures) if(c.source_path) out.push(c.source_path)};return out})")
    res["folder_paths"] = sorted(x for x in caps if x.startswith("수업/"))
    b.close()
print(json.dumps(res, ensure_ascii=False, indent=1))
