"""HTTP 인바운드 어댑터(Starlette, FastAPI의 기반 라이브러리). 경로는 /api/v1 (SRS §4).

- 도메인 오류 → HTTP 상태 코드 변환은 여기 한 곳에서만 한다(422·404·409·410·413·507).
- 동일 출처 정책: 허용 Host 검사, 상태 변경 요청은 Origin 검사 + CSRF 헤더(X-Inkwell-CSRF) 필수.
- 오류 응답에 원본 경로·토큰·검색 입력 본문을 넣지 않는다.
"""
from __future__ import annotations

import io
import json
import logging
import mimetypes
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import quote, urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from inkwell.bootstrap.container import Container
from inkwell.catalog.application import CaptureItem
from inkwell.shared.kernel import DomainError, Invalid

log = logging.getLogger("inkwell.api")
SAFE = {"GET", "HEAD", "OPTIONS"}


def _json(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(json.loads(json.dumps(data, ensure_ascii=False, default=str)), status_code=status)


def _err(e: DomainError) -> JSONResponse:
    body = {"code": e.code, "message": e.message, "retryable": e.retryable}
    for k in ("latest", "status", "item_id", "stage"):
        if k in e.extra:
            body[k] = e.extra[k]
    return _json(body, e.status)


class SecurityMiddleware(BaseHTTPMiddleware):
    """허용 Host·Origin 검사와 CSRF 헤더(커스텀 헤더는 다른 출처 폼·이미지로는 보낼 수 없음)."""

    def __init__(self, app: Any, allowed_hosts: tuple[str, ...]) -> None:
        super().__init__(app)
        self.allowed = set(allowed_hosts)

    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in self.allowed:
            return _json({"code": "bad_host", "message": "허용되지 않은 주소로 접속했어요", "retryable": False}, 400)
        if request.url.path.startswith("/api/") and request.method not in SAFE:
            origin = request.headers.get("origin")
            if origin and (urlsplit(origin).hostname or "") not in self.allowed:
                return _json({"code": "bad_origin", "message": "다른 사이트에서 온 요청은 받지 않아요", "retryable": False}, 403)
            if request.headers.get("x-inkwell-csrf") != "1":
                return _json({"code": "csrf", "message": "보안 헤더가 없는 요청이에요", "retryable": False}, 403)
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        return resp


def create_app(c: Container, static_dir: str | None = None) -> Starlette:
    """라우터를 만든다. main은 production 컨테이너를, 테스트는 임시 컨테이너를 넣는다."""

    def ep(fn: Callable[[Request], Any]) -> Callable[[Request], Awaitable[Response]]:
        async def handler(request: Request) -> Response:
            try:
                body: dict[str, Any] = {}
                if request.method in ("POST", "PATCH", "PUT", "DELETE") and request.headers.get("content-type", "").startswith("application/json"):
                    raw = await request.body()
                    body = json.loads(raw) if raw else {}
                    if not isinstance(body, dict):
                        raise Invalid("JSON 객체를 보내 주세요")
                request.state.body = body
                out = await run_in_threadpool(fn, request)
                if isinstance(out, Response):
                    return out
                status = 200
                if isinstance(out, tuple):
                    out, status = out
                return _json(out, status)
            except DomainError as e:
                return _err(e)
            except json.JSONDecodeError:
                return _json({"code": "invalid_input", "message": "JSON 형식이 올바르지 않아요", "retryable": False}, 422)
            except (KeyError, TypeError, ValueError) as e:
                return _json({"code": "invalid_input", "message": f"요청 값이 올바르지 않아요({type(e).__name__})", "retryable": False}, 422)
        return handler

    B = lambda r: r.state.body  # noqa: E731
    P = lambda r, k: r.path_params[k]  # noqa: E731
    Q = lambda r, k, d=None: r.query_params.get(k, d)  # noqa: E731

    # ─────────────── 수집 ───────────────
    async def captures(request: Request) -> Response:
        try:
            ctype = request.headers.get("content-type", "")
            if ctype.startswith("multipart/form-data"):
                form = await request.form(max_files=200, max_fields=400)
                meta = json.loads(form.get("meta") or "{}")
                rid = meta.get("client_request_id") or form.get("client_request_id")
                metas = {m["key"]: m for m in meta.get("items", [])}
                paths = meta.get("paths") or []
                items = []
                for i, f in enumerate(form.getlist("files")):
                    key = (meta.get("keys") or [])[i] if i < len(meta.get("keys") or []) else f"file-{i}"
                    m = metas.get(key, {})

                    def chunks(up: Any = f) -> Any:
                        up.file.seek(0)
                        while True:
                            b = up.file.read(1 << 20)
                            if not b:
                                break
                            yield b

                    rel = paths[i] if i < len(paths) and paths[i] else None
                    base = (f.filename or "").replace("\\", "/").rsplit("/", 1)[-1]  # 제목은 파일 이름, 경로는 출처로만
                    items.append(CaptureItem(key, "file", m.get("channel", "drop"), filename=base, mime=f.content_type or "", chunks=chunks(),
                                             document_id=m.get("document_id"), source_path=rel, revision_of=m.get("revision_of")))
                for m in meta.get("items", []):
                    if m.get("kind") in ("text", "url"):
                        items.append(CaptureItem(m["key"], m["kind"], m.get("channel", "text"), text=m.get("text"), url=m.get("url"), document_id=m.get("document_id"), sender=m.get("sender"), note=m.get("note")))
            else:
                body = json.loads(await request.body() or b"{}")
                rid = body.get("client_request_id")
                items = [CaptureItem(m["key"], m.get("kind", "text"), m.get("channel", "text"), text=m.get("text"), url=m.get("url"), document_id=m.get("document_id"),
                                     sender=m.get("sender"), note=m.get("note")) for m in body.get("items", [])]
            res = await run_in_threadpool(c.capture.execute, rid, items)
            out = [r.to_dict() for r in res]
            statuses = {r.http_status for r in res}
            status = 201 if all(r.status in ("saved", "existing") for r in res) else (next(iter(statuses)) if len(statuses) == 1 else 207)
            return _json({"items": out}, status)
        except DomainError as e:
            return _err(e)

    async def query_inputs(request: Request) -> Response:
        try:
            ctype = request.headers.get("content-type", "")
            if ctype.startswith("multipart/form-data"):
                form = await request.form()
                f = form.get("file")
                data = await f.read() if f else None
                out = await run_in_threadpool(c.query_inputs.create, form.get("kind") or ("image" if f and (f.content_type or "").startswith("image/") else "file"),
                                              data, form.get("text"), f.filename if f else None, f.content_type if f else "")
            else:
                b = json.loads(await request.body() or b"{}")
                out = await run_in_threadpool(c.query_inputs.create, b.get("kind", "text"), None, b.get("text"))
            return _json(out, 201)
        except DomainError as e:
            return _err(e)

    def original(r: Request) -> Response:
        data, mime, name = c.open_original.execute(P(r, "vid"))
        disp = "attachment" if Q(r, "download") else "inline"
        headers = {"Content-Disposition": f"{disp}; filename*=UTF-8''{quote(name)}", "Content-Security-Policy": "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"}
        if mime in ("text/html",) and disp == "inline":
            mime = "text/plain; charset=utf-8"  # HTML 원본은 실행하지 않고 글자로 보여준다(정제된 미리보기는 segments)
        return Response(data, media_type=mime, headers=headers)

    # ─────────────── 폴더 카드 ───────────────
    async def folder_files(request: Request) -> Response:
        """multipart: meta={paths:[폴더 안 상대 경로], last_modified:[...]} + files. 파일마다 결과."""
        try:
            from inkwell.folders.application import FolderFile
            form = await request.form(max_files=200, max_fields=400)
            meta = json.loads(form.get("meta") or "{}")
            paths, mods = meta.get("paths") or [], meta.get("last_modified") or []
            ups = form.getlist("files")
            if ups and not paths:
                raise Invalid("파일 경로(meta.paths)가 함께 와야 해요")

            def chunks(up: Any) -> Any:
                up.file.seek(0)
                while True:
                    b = up.file.read(1 << 20)
                    if not b:
                        break
                    yield b
            files = [FolderFile(paths[i] if i < len(paths) else (u.filename or ""), u.content_type or "", chunks(u), mods[i] if i < len(mods) else None) for i, u in enumerate(ups)]
            res = await run_in_threadpool(c.add_folder_files.execute, request.path_params["fid"], files)
            return _json({"items": res}, 201 if all(r["status"] != "failed" for r in res) else 207)
        except DomainError as e:
            return _err(e)

    def folder_file(r: Request) -> Response:
        data, mime, name = c.open_folder_file.execute(P(r, "fid"), Q(r, "path", ""))
        disp = "attachment" if Q(r, "download") else "inline"
        headers = {"Content-Disposition": f"{disp}; filename*=UTF-8''{quote(name)}", "X-Content-Type-Options": "nosniff"}
        if not (mime == "application/pdf" or mime.startswith("image/")) or mime == "image/svg+xml":
            # PDF·그림은 브라우저 내장 보기로(sandbox면 크롬 PDF 보기가 막힘). 그 밖은 스크립트가 돌지 않게 sandbox
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"
        if disp == "inline" and (mime.startswith("text/") or mime in ("application/json", "application/xml", "application/javascript")):
            mime = "text/plain; charset=utf-8"  # 글자 파일은 실행하지 않고 글자로 보여준다
        return Response(data, media_type=mime, headers=headers)

    def page_png(r: Request) -> Response:
        import pypdfium2 as pdfium

        data, mime, _ = c.open_original.execute(P(r, "vid"))
        if not data.startswith(b"%PDF"):
            raise Invalid("PDF가 아니에요")
        pdf = pdfium.PdfDocument(data)
        n = int(P(r, "n"))
        if not 1 <= n <= len(pdf):
            raise Invalid("페이지 번호가 범위를 벗어났어요")
        img = pdf[n - 1].render(scale=float(Q(r, "scale", "1.6"))).to_pil()
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "private, max-age=600"})

    def doc_patch(r: Request) -> Any:
        b = B(r)
        if "body" in b:
            return c.free_memo.execute(P(r, "did"), b["body"], int(b["expected_revision"]))
        return c.edit_document.execute(P(r, "did"), int(b["expected_revision"]), b.get("title"), b.get("summary"))

    def search(r: Request) -> Any:
        b = B(r)
        if b.get("query_input_id"):
            return c.query_inputs.search(b["query_input_id"])
        return c.search.execute(b.get("query", ""), b.get("filters"), (b.get("scope") or {}).get("roll_id"), b.get("cursor"), int(b.get("limit", 20)))

    def posting_post(r: Request) -> Any:
        b = B(r)
        key = b.get("request_key") or b.get("idempotency_key")
        if b.get("url"):  # 공고 링크: 워커가 가져오기·OCR·요건 분석·추천까지 이어서
            return c.intake.start_url(key, b["url"], b.get("scope"), b.get("provider")), 202
        return c.postings.analyze(key, b.get("text", ""), b.get("requirements"), b.get("scope"), b.get("provider")), 202

    async def posting_file(request: Request) -> Response:
        """multipart: file(스크린샷·PDF) + request_key[, scope(JSON)]. mid가 있으면 그 세션에 첨부."""
        try:
            form = await request.form(max_files=1, max_fields=10)
            f = form.get("file")
            if f is None or not hasattr(f, "read"):
                raise Invalid("첨부할 스크린샷이나 PDF를 골라 주세요")
            data = await f.read()
            mid = request.path_params.get("mid")
            if mid:
                out = await run_in_threadpool(c.intake.attach, mid, data, f.filename or "", f.content_type or "")
            else:
                scope = json.loads(form.get("scope") or "[]")
                out = await run_in_threadpool(c.intake.start_file, form.get("request_key") or "", data, f.filename or "", f.content_type or "", scope,
                                              form.get("provider") or None)
            return _json(out, 202)
        except DomainError as e:
            return _err(e)

    def posting_asset(r: Request) -> Response:
        data, mime = c.intake.asset(P(r, "mid"), P(r, "aid"))
        return Response(data, media_type=mime if mime.startswith("image/") or mime == "application/pdf" else "application/octet-stream",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    def run_post(r: Request) -> Any:
        b = B(r)
        return c.runs.start(b.get("request_key"), b.get("text"), b.get("saved_request_id"), b.get("saved_request_revision"), b.get("posting_session_id"),
                            b.get("source_run_id"), b.get("collect_mode"), b.get("target_roll_id"), b.get("target_roll_name"), b.get("conditions"), b.get("mode"),
                            b.get("provider")), 202

    # ─────────────── ChatGPT 구독 연동 ───────────────
    from inkwell import ai_routing
    from inkwell.adapters.ai.chatgpt import ChatGptError

    def _cloud() -> Any:
        if c.deps.cloud is None:
            raise Invalid("ChatGPT 연동을 쓸 수 없는 설치예요")
        return c.deps.cloud

    def cg(fn: Callable[[Request], Any]) -> Callable[[Request], Any]:
        """ChatGptError → 원인 종류가 보이는 응답(토큰·본문은 넣지 않음)."""
        def run(r: Request) -> Any:
            try:
                return fn(r)
            except ChatGptError as e:
                return _json({"code": f"chatgpt_{e.kind}", "message": e.message, "retryable": e.retryable}, 401 if e.kind == "login" else 502)
        return run

    def _local_origin(origin: str) -> tuple[str, int]:
        u = urlsplit(origin or "")
        if u.scheme != "http" or u.hostname not in ("localhost", "127.0.0.1") or not u.port:
            raise Invalid("이 맥의 INKWELL 주소(http://localhost:포트)에서 연결해 주세요")
        return f"http://{u.hostname}:{u.port}", u.port

    def _prepare_conversion() -> Any:
        """기존 자료 전환 준비: 기존 요약·태그·추출문으로 카테고리만 판단(재분석·재업로드 없음). 적용은 apply에서."""
        from inkwell.extraction.application import enqueue
        with c.deps.db.uow() as tx:
            tx.x("INSERT INTO settings(key, value) VALUES ('category_prepare', 'true') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
            v = tx.val("SELECT current_version_id FROM documents WHERE visibility='active' AND current_version_id IS NOT NULL LIMIT 1")
            if v:
                enqueue(tx, c.deps, v, "classify", f"category-prepare:{c.deps.now()}")
        return {"preparing": True}

    def chatgpt_status(r: Request) -> Any:
        st = _cloud().auth.status()
        with c.deps.db.read() as tx:
            st["default_provider"] = ai_routing.get_default(tx)
            st["mode"] = ai_routing.get_mode(tx)
        st["consent"] = ai_routing.CONSENT
        return st

    def chatgpt_connect(r: Request) -> Any:
        origin, port = _local_origin(B(r).get("origin", ""))
        # 문서 규칙: 루프백은 127.0.0.1(localhost 아님), 경로는 정확히 /auth/callback. 화면 주소와 달라도 끝나면 origin으로 돌아감
        return {"authorize_url": _cloud().auth.start(f"http://127.0.0.1:{port}/auth/callback", origin + "/")}

    async def auth_callback(request: Request) -> Response:
        from starlette.responses import HTMLResponse, RedirectResponse
        fwd = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
        redirect_uri = f"http://{fwd}/auth/callback"  # 브라우저가 실제로 돌아온 주소(nginx가 넘김) → 저장한 콜백 주소와 일치해야 함
        params = dict(request.query_params)
        try:
            ret = await run_in_threadpool(_cloud().auth.finish, params, redirect_uri)
            return RedirectResponse(ret + "?chatgpt=connected#settings", status_code=303)
        except ChatGptError as e:
            log.warning("chatgpt login failed: %s", e.kind)  # 코드·토큰은 남기지 않음
            if e.return_to:
                return RedirectResponse(f"{e.return_to}?chatgpt={e.kind}#settings", status_code=303)
            return HTMLResponse("<meta charset=utf-8><p>ChatGPT 로그인 확인에 실패했어요(요청이 만료됐거나 다른 창에서 시작됨). INKWELL 설정에서 다시 연결해 주세요.</p>", 400)
        except Invalid as e:
            return HTMLResponse(f"<meta charset=utf-8><p>{e.message}</p>", 400)

    def chatgpt_models(r: Request) -> Any:
        return {"models": _cloud().models(), "model": _cloud().auth.status().get("model")}

    def chatgpt_model(r: Request) -> Any:
        m = B(r).get("model") or ""
        if m not in [x["slug"] for x in _cloud().models()]:  # 로그인한 계정에서 실제로 제공되는 모델만
            raise Invalid("이 계정에서 쓸 수 없는 모델이에요")
        _cloud().auth.set_model(m)
        return _cloud().auth.status()

    def chatgpt_disconnect(r: Request) -> Any:
        out = _cloud().auth.disconnect()
        with c.deps.db.uow() as tx:  # 로컬 모드였다면 새 실행 기본을 로컬로. ChatGPT 모드는 그대로 두고 GPT 작업은 ‘연결 안 됨’으로 멈춤(Ollama로 자동 전환 안 함)
            if ai_routing.get_mode(tx) == "local":
                tx.x("INSERT INTO settings(key, value) VALUES ('ai_provider', '\"local\"') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        return {**out, **_cloud().auth.status()}

    routes = [
        Route("/auth/callback", auth_callback, methods=["GET"]),
        Route("/api/v1/chatgpt", ep(chatgpt_status), methods=["GET"]),
        Route("/api/v1/chatgpt/connect", ep(cg(chatgpt_connect)), methods=["POST"]),
        Route("/api/v1/chatgpt/models", ep(cg(chatgpt_models)), methods=["GET"]),
        Route("/api/v1/chatgpt/model", ep(cg(chatgpt_model)), methods=["PUT"]),
        Route("/api/v1/chatgpt/disconnect", ep(cg(chatgpt_disconnect)), methods=["POST"]),
        Route("/api/v1/categories/conversion", ep(lambda r: __import__("inkwell.classification.placement", fromlist=["x"]).conversion_preview(c.deps)), methods=["GET"]),
        Route("/api/v1/categories/conversion/prepare", ep(lambda r: _prepare_conversion()), methods=["POST"]),
        Route("/api/v1/categories/conversion/apply", ep(lambda r: __import__("inkwell.classification.placement", fromlist=["x"]).apply_conversion(c.deps, B(r).get("signature"))), methods=["POST"]),
        Route("/api/v1/ai/provider", ep(lambda r: ai_routing.set_default(c.deps, B(r).get("provider", ""))), methods=["PUT"]),
        Route("/api/v1/ai/mode", ep(lambda r: {**ai_routing.set_mode(c.deps, B(r).get("mode", ""), B(r).get("confirm") is True), "consent": ai_routing.CONSENT}), methods=["PUT"]),
        Route("/api/v1/ai/switched/requeue", ep(lambda r: ai_routing.resume_switched(c.deps)), methods=["POST"]),
        Route("/api/v1/ai/retry-now", ep(lambda r: (_cloud().auth.clear_hold(), c.ai_control.refresh())[1]), methods=["POST"]),
        Route("/api/v1/request-runs/{rid}/retry", ep(lambda r: c.runs.retry(P(r, "rid"), B(r).get("provider"))), methods=["POST"]),
        Route("/api/v1/posting-matches/{mid}/retry", ep(lambda r: c.postings.retry(P(r, "mid"), B(r).get("provider"))), methods=["POST"]),
        Route("/api/v1/captures", captures, methods=["POST"]),
        Route("/api/v1/jobs", ep(lambda r: {"items": c.queue.list(Q(r, "status"))}), methods=["GET"]),
        # 내 프로젝트에 맞는 공고(R15): 프로젝트 선택 → 희망 조건 → 공고 찾기(워커) → 추천·근거 → 원문
        Route("/api/v1/job-recs/projects", ep(lambda r: c.jobrecs.projects()), methods=["GET"]),
        Route("/api/v1/job-recs/auto", ep(lambda r: c.jobrecs.overview()), methods=["GET"]),
        Route("/api/v1/job-recs/auto", ep(lambda r: c.jobrecs.save_auto(B(r))), methods=["PUT"]),
        Route("/api/v1/job-recs/auto/run", ep(lambda r: (c.jobrecs.run_auto(), 202)), methods=["POST"]),
        Route("/api/v1/job-recs/work24-key", ep(lambda r: c.jobrecs.set_work24(B(r).get("key"))), methods=["PUT"]),
        Route("/api/v1/job-recs/postings/{pid}", ep(lambda r: c.jobrecs.posting(P(r, "pid"))), methods=["GET"]),
        Route("/api/v1/job-recs/runs/{run}/retry", ep(lambda r: (c.jobrecs.retry(P(r, "run")), 202)), methods=["POST"]),
        Route("/api/v1/job-recs/{roll}", ep(lambda r: c.jobrecs.view(P(r, "roll"), Q(r, "hidden") == "1")), methods=["GET"]),
        Route("/api/v1/job-recs/{roll}", ep(lambda r: c.jobrecs.save_profile(P(r, "roll"), B(r))), methods=["PUT"]),
        Route("/api/v1/job-recs/{roll}/run", ep(lambda r: (c.jobrecs.run_now(P(r, "roll")), 202)), methods=["POST"]),
        Route("/api/v1/job-recs/{roll}/postings/{pid}/mark", ep(lambda r: c.jobrecs.mark(P(r, "roll"), P(r, "pid"), B(r).get("mark", ""))), methods=["POST"]),
        Route("/api/v1/jobs/{jid}/retry", ep(lambda r: c.queue.retry(P(r, "jid"))), methods=["POST"]),
        Route("/api/v1/documents", ep(lambda r: c.list_documents.execute(Q(r, "scope", "active"), Q(r, "status"), Q(r, "cursor"), int(Q(r, "limit", "50")))), methods=["GET"]),
        Route("/api/v1/documents/{did}", ep(lambda r: c.get_document.execute(P(r, "did"), Q(r, "boost") == "1")), methods=["GET"]),
        Route("/api/v1/documents/{did}/reanalyze", ep(lambda r: (c.reanalyze.execute(P(r, "did"), B(r).get("what", "")), 202)), methods=["POST"]),
        Route("/api/v1/documents/{did}", ep(doc_patch), methods=["PATCH"]),
        Route("/api/v1/documents/{did}", ep(lambda r: c.trash.execute(P(r, "did"))), methods=["DELETE"]),
        Route("/api/v1/documents/{did}/restore", ep(lambda r: c.restore.execute(P(r, "did"))), methods=["POST"]),
        Route("/api/v1/documents/{did}/card-position", ep(lambda r: c.card_position.execute(P(r, "did"), B(r).get("x"), B(r).get("y"))), methods=["PUT"]),
        Route("/api/v1/folders", ep(lambda r: c.list_folders.execute()), methods=["GET"]),
        Route("/api/v1/folders", ep(lambda r: (c.create_folder.execute(B(r).get("client_request_id", ""), B(r).get("name", ""), B(r).get("channel", "drop")), 201)), methods=["POST"]),
        Route("/api/v1/folders/merge-candidates", ep(lambda r: c.merge_candidates.execute()), methods=["GET"]),
        Route("/api/v1/folders/merge", ep(lambda r: (c.merge_folder.execute(B(r).get("root", ""), B(r).get("request_ids"), bool(B(r).get("confirm"))), 201)), methods=["POST"]),
        Route("/api/v1/folders/{fid}/files", folder_files, methods=["POST"]),
        Route("/api/v1/folders/{fid}/entries", ep(lambda r: c.browse_folder.execute(P(r, "fid"), Q(r, "dir", ""), Q(r, "q"))), methods=["GET"]),
        Route("/api/v1/folders/{fid}/file", ep(folder_file), methods=["GET"]),
        Route("/api/v1/folders/{fid}/unfold", ep(lambda r: c.unfold_folder.execute(P(r, "fid"), bool(B(r).get("confirm")))), methods=["POST"]),
        Route("/api/v1/trash/empty", ep(lambda r: c.empty_trash.execute(bool(B(r).get("confirm")))), methods=["POST"]),
        Route("/api/v1/documents/{did}/purge", ep(lambda r: c.purge.execute(P(r, "did"), bool(B(r).get("confirm")))), methods=["POST"]),
        Route("/api/v1/documents/{did}/aliases", ep(lambda r: (c.aliases.add(P(r, "did"), B(r).get("term", "")), 201)), methods=["POST"]),
        Route("/api/v1/aliases/{aid}", ep(lambda r: c.aliases.update(P(r, "aid"), B(r)["term"], int(B(r)["expected_revision"]))), methods=["PATCH"]),
        Route("/api/v1/aliases/{aid}", ep(lambda r: c.aliases.delete(P(r, "aid"))), methods=["DELETE"]),
        Route("/api/v1/versions/{vid}/original", ep(original), methods=["GET"]),
        Route("/api/v1/versions/{vid}/pages/{n}", ep(page_png), methods=["GET"]),
        Route("/api/v1/versions/{vid}/segments", ep(lambda r: c.list_segments.execute(P(r, "vid"))), methods=["GET"]),
        Route("/api/v1/versions/{vid}/segments/{sid}", ep(lambda r: c.get_segment.execute(P(r, "vid"), P(r, "sid"))), methods=["GET"]),
        Route("/api/v1/versions/{vid}/overrides", ep(lambda r: c.override.execute(P(r, "vid"), B(r)["segment_id"], B(r)["value"], B(r).get("expected_revision"))), methods=["POST"]),
        Route("/api/v1/versions/{vid}/detach", ep(lambda r: c.detach.execute(P(r, "vid"))), methods=["POST"]),
        Route("/api/v1/versions/{vid}/portfolio-evidence", ep(lambda r: c.portfolio.put(P(r, "vid"), B(r).get("confirmed"), B(r).get("note", ""), B(r).get("segment_id"),
                                                                                       bool(B(r).get("revoke")), B(r).get("expected_revision"))), methods=["PUT"]),
        Route("/api/v1/annotations", ep(lambda r: (c.annotate.create(B(r)["version_id"], B(r).get("body", ""), B(r).get("segment_id"), B(r).get("quote")), 201)), methods=["POST"]),
        Route("/api/v1/annotations/{aid}", ep(lambda r: c.annotate.update(P(r, "aid"), B(r)["body"], int(B(r)["expected_revision"]))), methods=["PATCH"]),
        Route("/api/v1/search", ep(search), methods=["POST"]),
        Route("/api/v1/answers", ep(lambda r: c.answers.execute(B(r).get("query", ""))), methods=["POST"]),
        Route("/api/v1/query-inputs", query_inputs, methods=["POST"]),
        Route("/api/v1/query-inputs/{qid}", ep(lambda r: c.query_inputs.close(P(r, "qid"))), methods=["DELETE"]),
        Route("/api/v1/query-inputs/{qid}/save", ep(lambda r: c.query_inputs.promote(P(r, "qid"), B(r).get("promote_key") or B(r).get("request_key"))), methods=["POST"]),
        Route("/api/v1/version-candidates", ep(lambda r: {"items": c.version_candidates.list([x for x in (Q(r, "document_ids") or "").split(",") if x] or None)}), methods=["GET"]),
        Route("/api/v1/version-candidates/{cid}", ep(lambda r: c.version_candidates.get(P(r, "cid"))), methods=["GET"]),
        Route("/api/v1/documents/{did}/revision-link", ep(lambda r: c.version_candidates.link(P(r, "did"), B(r).get("document_id", ""))), methods=["POST"]),
        Route("/api/v1/version-candidates/{cid}/decision", ep(lambda r: c.version_candidates.decide(P(r, "cid"), B(r).get("decision", ""), B(r).get("expected_old_version_id"), B(r).get("token"))), methods=["POST"]),
        Route("/api/v1/versions/{vid}/trash", ep(lambda r: c.trash_version.execute(P(r, "vid"))), methods=["POST"]),
        Route("/api/v1/compare", ep(lambda r: c.compare.execute(B(r)["left_version_id"], B(r)["right_version_id"])), methods=["POST"]),
        Route("/api/v1/graph", ep(lambda r: c.graph.execute(Q(r, "root"), int(Q(r, "depth", "1")), Q(r, "review_state"), Q(r, "origin"), Q(r, "cursor"))), methods=["GET"]),
        Route("/api/v1/relations/{rid}", ep(lambda r: c.relations.get(P(r, "rid"))), methods=["GET"]),
        Route("/api/v1/relations/{rid}", ep(lambda r: c.relations.review(P(r, "rid"), B(r).get("action", ""), B(r).get("expected_revision"))), methods=["PATCH"]),
        Route("/api/v1/rolls", ep(lambda r: c.list_rolls.execute(Q(r, "scope", "recent"), Q(r, "cursor"))), methods=["GET"]),
        Route("/api/v1/rolls", ep(lambda r: (c.create_roll.execute(B(r).get("name", "")), 201)), methods=["POST"]),
        Route("/api/v1/documents/{did}/places", ep(lambda r: c.places.execute(P(r, "did"))), methods=["GET"]),
        Route("/api/v1/documents/{did}/place", ep(lambda r: c.place.execute(P(r, "did"), B(r).get("to") or {}, B(r).get("from"), B(r).get("mode", "move"))), methods=["POST"]),
        Route("/api/v1/documents/{did}/place/undo", ep(lambda r: c.undo_place.execute(P(r, "did"), B(r).get("undo") or "")), methods=["POST"]),
        Route("/api/v1/rolls/{rid}/same-topic", ep(lambda r: c.same_topic.execute(P(r, "rid"), B(r).get("roll_id") or "")), methods=["POST"]),
        Route("/api/v1/rolls/reclassify", ep(lambda r: (c.reclassify_all.execute(), 202)), methods=["POST"]),
        Route("/api/v1/rolls/{rid}/trash", ep(lambda r: c.trash_roll.execute(P(r, "rid"))), methods=["POST"]),
        Route("/api/v1/rolls/{rid}/untrash", ep(lambda r: c.untrash_roll.execute(P(r, "rid"), B(r).get("document_ids") or [])), methods=["POST"]),
        Route("/api/v1/rolls/{rid}/frames", ep(lambda r: c.list_frames.execute(P(r, "rid"), Q(r, "document_id"))), methods=["GET"]),
        Route("/api/v1/rolls/{rid}", ep(lambda r: c.rename_roll.execute(P(r, "rid"), B(r).get("name", ""), int(B(r)["expected_revision"]))), methods=["PATCH"]),
        Route("/api/v1/rolls/{rid}/members/{did}", ep(lambda r: c.set_membership.execute(P(r, "rid"), P(r, "did"), B(r).get("state", ""), B(r).get("expected_revision"))), methods=["PUT"]),
        Route("/api/v1/posting-matches", ep(posting_post), methods=["POST"]),
        Route("/api/v1/posting-matches/upload", posting_file, methods=["POST"]),
        Route("/api/v1/posting-matches/{mid}/attach", posting_file, methods=["POST"]),
        Route("/api/v1/posting-matches/{mid}/assets/{aid}", ep(posting_asset), methods=["GET"]),
        Route("/api/v1/posting-matches/{mid}/scope", ep(lambda r: c.intake.set_scope(P(r, "mid"), B(r).get("scope") or [])), methods=["PUT"]),
        Route("/api/v1/posting-matches/{mid}", ep(lambda r: c.postings.get(P(r, "mid"), Q(r, "cursor"), int(Q(r, "limit", "20")), Q(r, "role_focus"))), methods=["GET"]),
        Route("/api/v1/posting-matches/{mid}", ep(lambda r: c.postings.edit_requirements(P(r, "mid"), B(r)["requirements"])), methods=["PATCH"]),
        Route("/api/v1/posting-matches/{mid}", ep(lambda r: c.postings.close(P(r, "mid"))), methods=["DELETE"]),
        Route("/api/v1/posting-matches/{mid}/save", ep(lambda r: c.postings.save(P(r, "mid"), B(r).get("request_key", ""))), methods=["POST"]),
        Route("/api/v1/settings/recommendations", ep(lambda r: c.rec_settings.get()), methods=["GET"]),
        Route("/api/v1/settings/recommendations", ep(lambda r: c.rec_settings.set(B(r).get("threshold"), B(r).get("expected_revision"))), methods=["PATCH"]),
        Route("/api/v1/request-runs", ep(run_post), methods=["POST"]),
        Route("/api/v1/request-runs/{rid}", ep(lambda r: c.runs.get(P(r, "rid"))), methods=["GET"]),
        Route("/api/v1/request-runs/{rid}/resolve", ep(lambda r: c.runs.resolve(P(r, "rid"), B(r).get("choice", ""), B(r).get("value"))), methods=["POST"]),
        Route("/api/v1/request-runs/{rid}/cancel", ep(lambda r: c.runs.cancel(P(r, "rid"))), methods=["POST"]),
        Route("/api/v1/request-runs/{rid}/undo", ep(lambda r: c.runs.undo(P(r, "rid"))), methods=["POST"]),
        Route("/api/v1/saved-requests", ep(lambda r: {"items": c.saved.list()}), methods=["GET"]),
        Route("/api/v1/saved-requests", ep(lambda r: (c.saved.create(B(r)["run_id"], B(r).get("name", "")), 201)), methods=["POST"]),
        Route("/api/v1/saved-requests/{sid}", ep(lambda r: c.saved.update(P(r, "sid"), int(B(r)["expected_revision"]), B(r).get("name"), B(r).get("conditions"), B(r).get("default_roll_id"))), methods=["PATCH"]),
        Route("/api/v1/saved-requests/{sid}", ep(lambda r: c.saved.delete(P(r, "sid"))), methods=["DELETE"]),
        Route("/api/v1/health", ep(lambda r: c.health.execute()), methods=["GET"]),
        Route("/api/v1/ai/status", ep(lambda r: c.ai_control.get()), methods=["GET"]),
        Route("/api/v1/ai/pause", ep(lambda r: c.ai_control.pause()), methods=["POST"]),
        Route("/api/v1/ai/resume", ep(lambda r: c.ai_control.resume()), methods=["POST"]),
        Route("/api/v1/openapi.json", ep(lambda r: openapi(routes)), methods=["GET"]),
    ]
    if static_dir and Path(static_dir).exists():
        idx = Path(static_dir) / "index.html"

        async def spa(request: Request) -> Response:
            return FileResponse(idx)

        routes.append(Mount("/assets", StaticFiles(directory=str(Path(static_dir) / "assets")), name="assets"))
        routes.append(Route("/", spa))
        routes.append(Route("/{path:path}", spa))
    return Starlette(routes=routes, middleware=[Middleware(SecurityMiddleware, allowed_hosts=c.deps.settings.allowed_hosts)])


def openapi(routes: list[Any]) -> dict[str, Any]:
    """간단한 OpenAPI 문서(경로·메서드 목록)."""
    paths: dict[str, Any] = {}
    for r in routes:
        if isinstance(r, Route) and r.path.startswith("/api/v1"):
            for m in sorted((r.methods or set()) - {"HEAD"}):
                paths.setdefault(r.path[len("/api/v1"):], {})[m.lower()] = {"responses": {"200": {"description": "OK"}}}
    return {"openapi": "3.1.0", "info": {"title": "INKWELL 내 자료실 API", "version": "1.0"}, "servers": [{"url": "/api/v1"}], "paths": paths}


def main() -> None:
    import os

    import uvicorn

    from inkwell.bootstrap.container import build_container, production_deps

    logging.basicConfig(level=logging.INFO)
    app = create_app(build_container(production_deps()), os.environ.get("INKWELL_STATIC"))
    uvicorn.run(app, host=os.environ.get("INKWELL_HOST", "0.0.0.0"), port=int(os.environ.get("INKWELL_PORT", "8000")), log_level="info", access_log=False)


if __name__ == "__main__":
    main()
