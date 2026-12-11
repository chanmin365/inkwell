"""HTTP 계약 — 상태 코드·오류 변환·보안 헤더(T22 HTTP, T29 404, 409·410·413, CSRF/Host).

httpx가 없는 환경이라 실제 uvicorn 서버를 스레드로 띄우고 urllib로 호출한다.
"""
import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import pytest
import uvicorn

from inkwell.adapters.http.app import create_app
from support.harness import App

TOPICS = {"학교 축제": ["학교 축제"]}


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    app = App(tmp_path_factory.mktemp("api"), TOPICS)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    cfg = uvicorn.Config(create_app(app.c), host="127.0.0.1", port=port, log_level="error")
    srv = uvicorn.Server(cfg)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield app, f"http://127.0.0.1:{port}/api/v1"
    srv.should_exit = True


def call(base, method, path, body=None, headers=None, raw=None, ctype="application/json"):
    h = {"X-Inkwell-CSRF": "1", "Content-Type": ctype}
    h.update(headers or {})
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            ct = r.headers.get("content-type", "")
            return r.status, (json.loads(r.read()) if "json" in ct else r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def multipart(files, meta):
    b = uuid.uuid4().hex
    parts = [f'--{b}\r\nContent-Disposition: form-data; name="meta"\r\n\r\n{json.dumps(meta)}\r\n'.encode()]
    for name, data in files:
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + data + b"\r\n")
    parts.append(f"--{b}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={b}"


def test_CSRF_헤더와_Host_검사(server):
    app, base = server
    st, body = call(base, "POST", "/search", {"query": "x"}, headers={"X-Inkwell-CSRF": ""})
    assert st == 403 and body["code"] == "csrf"
    st, body = call(base, "POST", "/search", {"query": "x"}, headers={"Origin": "https://evil.example"})
    assert st == 403 and body["code"] == "bad_origin"
    st, _ = call(base, "GET", "/health", headers={"Host": "evil.example"})
    assert st == 400


def test_업로드_다운로드_해시와_413(server):
    app, base = server
    raw, ct = multipart([("회고.md", "나는 학교 축제 프론트엔드를 맡았다".encode())], {"client_request_id": "r1", "keys": ["a"]})
    st, body = call(base, "POST", "/captures", raw=raw, ctype=ct)
    assert st == 201 and body["items"][0]["status"] == "saved"
    vid = body["items"][0]["version_id"]
    st, data = call(base, "GET", f"/versions/{vid}/original")
    assert data == "나는 학교 축제 프론트엔드를 맡았다".encode()
    app.c.deps.blobs.max_bytes = 10
    raw, ct = multipart([("big.bin", b"x" * 100)], {"client_request_id": "r2", "keys": ["b"]})
    st, body = call(base, "POST", "/captures", raw=raw, ctype=ct)
    app.c.deps.blobs.max_bytes = 200 * 1024 * 1024
    assert st == 413 and body["items"][0]["code"] == "too_large"


def test_T22_HTTP_기준점_검증_422(server):
    _, base = server
    for bad in (101, -1, 1.5, "abc"):
        st, body = call(base, "PATCH", "/settings/recommendations", {"threshold": bad})
        assert st == 422, bad
    st, body = call(base, "PATCH", "/settings/recommendations", {"threshold": 0})
    assert st == 200 and body["threshold"] == 0
    call(base, "PATCH", "/settings/recommendations", {"threshold": 50})


def test_409_수정충돌과_T29_휴지통_뒤_404(server):
    app, base = server
    st, body = call(base, "POST", "/captures", {"client_request_id": "r3", "items": [{"key": "m", "kind": "text", "text": "충돌 시험 메모"}]})
    did = body["items"][0]["document_id"]
    st, doc = call(base, "GET", f"/documents/{did}")
    st, ok = call(base, "PATCH", f"/documents/{did}", {"expected_revision": doc["revision"], "title": "새 제목"})
    assert st == 200
    st, body = call(base, "PATCH", f"/documents/{did}", {"expected_revision": doc["revision"], "title": "또 다른 제목"})
    assert st == 409 and body["latest"]["title"] == "새 제목"
    call(base, "DELETE", f"/documents/{did}")
    st, body = call(base, "GET", f"/documents/{did}")
    assert st == 404 and "path" not in json.dumps(body)


def test_410_만료된_임시입력(server):
    app, base = server
    st, q = call(base, "POST", "/query-inputs", {"kind": "text", "text": "임시 문장"})
    app.clock.advance(hours=2)
    st, body = call(base, "POST", "/search", {"query_input_id": q["query_input_id"]})
    assert st == 410 and "임시 문장" not in json.dumps(body, ensure_ascii=False)
    app.clock.advance(hours=-2)


def test_요청실행_202와_같은키_합치기(server):
    _, base = server
    st, a = call(base, "POST", "/request-runs", {"request_key": "dbl", "text": "학교 축제 찾아줘"})
    st2, b = call(base, "POST", "/request-runs", {"request_key": "dbl", "text": "학교 축제 찾아줘"})
    assert st == st2 == 202 and a["run_id"] == b["run_id"]


def test_openapi(server):
    _, base = server
    st, body = call(base, "GET", "/openapi.json")
    assert "/posting-matches/{mid}" in body["paths"] and "/request-runs/{rid}/undo" in body["paths"]


def test_폴더_카드_HTTP_올리기_탐색_열기(server):
    _, base = server
    st, f = call(base, "POST", "/folders", {"client_request_id": "fr-1", "name": "Korean Language"})
    assert st == 201
    fid = f["document_id"]
    meta = {"paths": ["수업/메모.txt", "과제/메모.txt", "수업/1주차.pdf"], "last_modified": ["2026-12-07T00:00:00Z"] * 3}
    body, ctype = multipart([("메모.txt", "수업 메모".encode()), ("메모.txt", "과제 메모".encode()), ("1주차.pdf", b"%PDF-1.4 fake")], meta)
    st, r = call(base, "POST", f"/folders/{fid}/files", raw=body, ctype=ctype)
    assert st == 201 and [x["status"] for x in r["items"]] == ["saved"] * 3
    st, ls = call(base, "GET", "/folders/" + fid + "/entries?dir=" + urllib.parse.quote("수업"))
    assert st == 200 and sorted(x["name"] for x in ls["files"]) == ["1주차.pdf", "메모.txt"]
    with urllib.request.urlopen(urllib.request.Request(base + f"/folders/{fid}/file?path=" + urllib.parse.quote("과제/메모.txt"))) as res:
        assert res.read() == "과제 메모".encode() and "sandbox" in res.headers["Content-Security-Policy"]
    with urllib.request.urlopen(urllib.request.Request(base + f"/folders/{fid}/file?path=" + urllib.parse.quote("수업/1주차.pdf"))) as res:
        assert res.headers["Content-Type"].startswith("application/pdf") and not res.headers.get("Content-Security-Policy")
    st, _ = call(base, "GET", "/folders/" + fid + "/entries?dir=" + urllib.parse.quote("../x"))
    assert st == 422
