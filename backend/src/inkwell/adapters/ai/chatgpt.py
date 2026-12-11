"""ChatGPT 구독 연동(Sign in with ChatGPT, 오픈소스·개인 로컬 앱 경로).

공식 문서(2026-12-09 확인): developers.openai.com/siwc/token-sharing-open-source/*
- 로그인: OAuth 2.0 인가 코드 + PKCE(S256)·state·nonce, 루프백 콜백 http://127.0.0.1:<포트>/auth/callback.
  첫 로그인은 client_id=dynamic_agent_client(+agent_name_hint, ext_agent_host_id) → 콜백의 client_id(oaiapp_…)를 저장해 재사용.
- 토큰: access 3600초, refresh 30일(갱신 때마다 교체). 같은 세션의 갱신은 직렬화(여기서는 파일 잠금, api·worker 공용).
- 모델: GET /v1/models 의 models[] 중 visibility=="list", 추론은 POST /v1/responses (stream=true, store=false 필수).
  temperature·max_output_tokens 등은 지원 안 함 → 보내지 않는다. 완료는 response.completed 뿐(끊기면 실패).

토큰은 INKWELL_SECRETS(별도 Docker 볼륨, 백업 대상 아님) 안의 0600 파일에만 둔다. 로그·응답·예외 메시지에 넣지 않는다.
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from inkwell.adapters.ai.local_ai import PLAN_PROMPT, POSTING_PROMPT, OpenAiCompatAi, _extract_json, validate_plan, validate_posting

AUTH = "https://auth.openai.com"
AUTHORIZE_URL = AUTH + "/api/accounts/authorize"
TOKEN_URL = AUTH + "/api/accounts/oauth/token"
DISCOVERY_URL = AUTH + "/.well-known/openid-configuration"
API = "https://api.openai.com/v1"
RESOURCE = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
NEEDED_SCOPE = "chatgpt.tokens.use.direct"
APP_NAME = "INKWELL"
PENDING_TTL = 600  # 로그인 시작 후 10분 안에 돌아와야 함


class ChatGptError(Exception):
    """kind: login(다시 로그인) / limit(구독 한도) / forbidden(권한·자격) / unavailable(일시 오류·네트워크)
    / stream(응답 중간 끊김) / invalid(응답이 JSON·검증을 통과 못함) / config(설정 문제) / cancelled(로그인 취소).
    retryable=False면 worker가 다시 시도하지 않는다(사용자가 ‘다시 시도’를 눌러야 함)."""

    MESSAGES = {
        "login": "ChatGPT 로그인이 만료됐어요. 설정에서 다시 연결해 주세요",
        "limit": "ChatGPT 구독 사용 한도에 도달했어요(chatgpt.com/settings/usage에서 확인)",
        "forbidden": "이 계정으로는 ChatGPT 구독 연동을 쓸 수 없어요(권한·요금제 확인)",
        "unavailable": "ChatGPT에 잠시 연결할 수 없어요(네트워크·서버 일시 오류)",
        "stream": "ChatGPT 응답이 중간에 끊겼어요",
        "invalid": "ChatGPT 응답을 확인하지 못했어요(형식 오류)",
        "config": "ChatGPT 연동 설정 문제예요. 다시 연결해 주세요",
        "cancelled": "ChatGPT 연결을 취소했어요",
    }

    def __init__(self, kind: str, detail: str = "") -> None:
        self.kind = kind
        self.detail = detail[:200]
        self.return_to: str | None = None
        super().__init__(self.MESSAGES.get(kind, kind) + (f" ({self.detail})" if self.detail else ""))

    @property
    def message(self) -> str:
        return self.MESSAGES.get(self.kind, self.kind)

    @property
    def retryable(self) -> bool:
        return self.kind in ("unavailable", "stream", "invalid")

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "message": self.message, "detail": self.detail, "retryable": self.retryable}


# ───────────────────────── HTTP(테스트는 가짜 transport로 바꿈) ─────────────────────────
class Transport:
    timeout = 180.0

    def request(self, method: str, url: str, headers: dict[str, str], data: bytes | None = None) -> tuple[int, bytes]:
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise ChatGptError("unavailable", type(e).__name__) from e

    def stream(self, url: str, headers: dict[str, str], data: bytes) -> tuple[int, Iterator[bytes]]:
        req = urllib.request.Request(url, data=data, method="POST", headers=headers)
        try:
            r = urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            return e.code, iter([e.read()])
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise ChatGptError("unavailable", type(e).__name__) from e

        def lines() -> Iterator[bytes]:
            try:
                yield from r
            except (TimeoutError, ConnectionError, OSError) as e:
                raise ChatGptError("stream", type(e).__name__) from e
            finally:
                r.close()
        return r.status, lines()


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _rs256_ok(jwk: dict[str, Any], signing_input: bytes, sig: bytes) -> bool:
    """RS256(RSASSA-PKCS1-v1_5 + SHA-256) 서명 확인. 표준 라이브러리만: s^e mod n 을 기대 인코딩과 통째로 비교."""
    n = int.from_bytes(_b64d(jwk["n"]), "big")
    e = int.from_bytes(_b64d(jwk["e"]), "big")
    k = (n.bit_length() + 7) // 8
    if len(sig) != k or k < 256:
        return False
    em = pow(int.from_bytes(sig, "big"), e, n).to_bytes(k, "big")
    info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(signing_input).digest()
    return hmac.compare_digest(em, b"\x00\x01" + b"\xff" * (k - 3 - len(info)) + b"\x00" + info)


def _err_code(body: bytes) -> str:
    try:
        j = json.loads(body or b"{}")
    except ValueError:
        return ""
    if not isinstance(j, dict):
        return ""
    e = j.get("error")
    if isinstance(e, dict):
        return str(e.get("code") or e.get("type") or "")
    if isinstance(e, str):
        return e
    return ""


def classify(status: int, code: str) -> ChatGptError:
    """공식 ‘오류와 복구’ 표대로. 400·401·403은 재시도하지 않고, 429는 멈추고, 503·네트워크만 재시도."""
    if code == "subscription_sharing_usage_limit_exceeded" or status == 429:
        return ChatGptError("limit", code)
    if code == "subscription_sharing_invalid_user" or status == 401:
        return ChatGptError("login", code)
    if code in ("subscription_sharing_user_not_eligible", "subscription_sharing_route_not_supported",
                "chatpass_v2_scope_not_authorized", "chatpass_v2_invalid_authorization_context") or status == 403:
        return ChatGptError("forbidden", code)
    if code in ("subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable") or status >= 500:
        return ChatGptError("unavailable", code or f"HTTP {status}")
    if code == "subscription_sharing_unsupported_capability" or status == 400:
        return ChatGptError("config", code or f"HTTP {status}")
    return ChatGptError("unavailable", code or f"HTTP {status}")


REFRESH_RELOGIN = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"}


# ───────────────────────── 토큰 저장소(파일 잠금으로 api·worker 직렬화) ─────────────────────────
class TokenStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.path = self.root / "chatgpt.json"
        self.lock_path = self.root / "chatgpt.lock"

    @contextmanager
    def locked(self) -> Iterator[dict[str, Any]]:
        """잠근 채 읽고, 블록이 끝나면 바뀐 내용을 원자적으로(임시 파일→rename) 0600으로 쓴다."""
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = self._read()
            before = json.dumps(data, sort_keys=True)
            try:
                yield data
            finally:  # 블록 안에서 오류가 나도(예: 갱신 거부) 바뀐 상태는 남긴다
                if json.dumps(data, sort_keys=True) != before:
                    tmp = self.path.with_suffix(".tmp")
                    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w") as f:
                        json.dump(data, f)
                    os.replace(tmp, self.path)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _read(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            return {}

    def peek(self) -> dict[str, Any]:
        return self._read()


# ───────────────────────── 로그인·토큰 ─────────────────────────
@dataclass
class ChatGptAuth:
    store: TokenStore
    transport: Any = field(default_factory=Transport)
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    _oidc: dict[str, Any] | None = None

    def _form(self, url: str, form: dict[str, str]) -> tuple[int, dict[str, Any], bytes]:
        st, body = self.transport.request("POST", url, {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                                          urllib.parse.urlencode(form).encode())
        try:
            j = json.loads(body or b"{}")
        except ValueError:
            j = {}
        return st, j if isinstance(j, dict) else {}, body

    def oidc(self) -> dict[str, Any]:
        if self._oidc is None:
            st, body = self.transport.request("GET", DISCOVERY_URL, {"Accept": "application/json"})
            if st != 200:
                raise ChatGptError("unavailable", f"discovery HTTP {st}")
            self._oidc = json.loads(body)
        return self._oidc

    # 1) 로그인 시작
    def start(self, redirect_uri: str, return_to: str) -> str:
        verifier = _b64u(secrets.token_bytes(48))
        state, nonce = _b64u(secrets.token_bytes(24)), _b64u(secrets.token_bytes(24))
        with self.store.locked() as d:
            d.setdefault("host_id", f"urn:uuid:{uuid.uuid4()}")
            now = self.clock()
            pend = {k: v for k, v in (d.get("pending") or {}).items() if v.get("created", 0) > now - PENDING_TTL}
            pend[state] = {"verifier": verifier, "nonce": nonce, "redirect_uri": redirect_uri, "return_to": return_to, "created": now}
            d["pending"] = pend
            q = {"response_type": "code", "client_id": d.get("client_id") or "dynamic_agent_client", "redirect_uri": redirect_uri, "scope": SCOPE,
                 "resource": RESOURCE, "state": state, "nonce": nonce, "code_challenge": _b64u(hashlib.sha256(verifier.encode()).digest()),
                 "code_challenge_method": "S256", "agent_name_hint": APP_NAME, "ext_agent_host_id": d["host_id"]}
            if d.get("needs_consent"):
                q["prompt"] = "consent"
        return AUTHORIZE_URL + "?" + urllib.parse.urlencode(q)

    # 2) 콜백
    def finish(self, params: dict[str, str], redirect_uri: str) -> str:
        """콜백 검증 → 코드 교환 → ID 토큰 검증 → 저장. 반환: 돌아갈 화면 주소. 실패는 ChatGptError(e.return_to 포함)."""
        state = params.get("state") or ""
        with self.store.locked() as d:
            pend = (d.get("pending") or {}).pop(state, None)  # 한 번 쓰면 사라짐(재사용 방지)
        if not pend or pend["created"] <= self.clock() - PENDING_TTL:
            raise ChatGptError("config", "state 불일치 또는 만료")
        try:
            if not hmac.compare_digest(pend["redirect_uri"].encode(), redirect_uri.encode()):
                raise ChatGptError("config", "콜백 주소 불일치")
            if params.get("error"):
                raise ChatGptError("cancelled" if params["error"] == "access_denied" else "config", params["error"])
            code = params.get("code") or ""
            if not code:
                raise ChatGptError("config", "code 없음")
            with self.store.locked() as d:
                client_id = d.get("client_id") or params.get("client_id") or ""
            if not client_id.startswith("oaiapp_"):
                raise ChatGptError("config", "발급된 client_id 없음")
            st, j, body = self._form(TOKEN_URL, {"grant_type": "authorization_code", "client_id": client_id, "code": code,
                                                 "code_verifier": pend["verifier"], "redirect_uri": redirect_uri, "resource": RESOURCE})
            if st != 200 or not j.get("access_token"):
                raise ChatGptError("config", f"토큰 교환 실패 {_err_code(body) or st}")
            claims = self.verify_id_token(j.get("id_token") or "", client_id, pend["nonce"])
            if NEEDED_SCOPE not in (j.get("scope") or "").split():
                raise ChatGptError("forbidden", "구독 사용 승인(chatgpt.tokens.use.direct)이 없어요")
            with self.store.locked() as d:
                d["client_id"] = client_id
                d["tokens"] = self._tok(j)
                d["user"] = {"sub": claims.get("sub"), "email": claims.get("email")}
                d["status"] = "connected"
                for k in ("needs_consent", "last_error", "revoke_failed", "hold"):
                    d.pop(k, None)
        except ChatGptError as e:
            e.return_to = pend["return_to"]
            raise
        return pend["return_to"]

    def verify_id_token(self, token: str, client_id: str, nonce: str) -> dict[str, Any]:
        try:
            h64, p64, s64 = token.split(".")
            header, claims = json.loads(_b64d(h64)), json.loads(_b64d(p64))
        except (ValueError, TypeError) as e:
            raise ChatGptError("config", "ID 토큰 형식") from e
        if header.get("alg") != "RS256":
            raise ChatGptError("config", "ID 토큰 서명 방식")
        meta = self.oidc()
        st, body = self.transport.request("GET", meta["jwks_uri"], {"Accept": "application/json"})
        keys = json.loads(body).get("keys", []) if st == 200 else []
        jwk = next((k for k in keys if k.get("kid") == header.get("kid")), None)
        if not jwk or not _rs256_ok(jwk, f"{h64}.{p64}".encode(), _b64d(s64)):
            raise ChatGptError("config", "ID 토큰 서명")
        aud = claims.get("aud")
        if claims.get("iss") != meta.get("issuer") or client_id not in (aud if isinstance(aud, list) else [aud]):
            raise ChatGptError("config", "ID 토큰 발급자·대상")
        if float(claims.get("exp", 0)) <= self.clock() or not hmac.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):
            raise ChatGptError("config", "ID 토큰 만료·nonce")
        return claims

    def _tok(self, j: dict[str, Any], old: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"access_token": j["access_token"], "refresh_token": j.get("refresh_token") or (old or {}).get("refresh_token"),
                "expires_at": self.clock() + float(j.get("expires_in") or 3600), "scope": j.get("scope") or (old or {}).get("scope", "")}

    # 3) 유효한 access token. 만료 60초 전이면 잠근 채 갱신(다른 프로세스가 먼저 갱신했으면 그 값을 그대로 씀)
    def access_token(self, force_refresh: bool = False, seen: str | None = None) -> str:
        with self.store.locked() as d:
            t = d.get("tokens")
            if not t or d.get("status") != "connected":
                raise ChatGptError("login", "연결 안 됨")
            stale = force_refresh and t["access_token"] == seen  # 강제 갱신은 내가 쓴 토큰이 아직 그대로일 때만
            if not stale and t["expires_at"] > self.clock() + 60:
                return t["access_token"]
            st, j, body = self._form(TOKEN_URL, {"grant_type": "refresh_token", "client_id": d["client_id"], "refresh_token": t["refresh_token"], "resource": RESOURCE})
            if st == 200 and j.get("access_token"):
                d["tokens"] = self._tok(j, t)
                return d["tokens"]["access_token"]
            code = _err_code(body)
            if code == "invalid_client":
                d.update(status="needs_login", last_error={"kind": "config", "detail": code, "at": self.clock()})
                d.pop("client_id", None)
                d.pop("tokens", None)
                raise ChatGptError("config", code)
            if code in REFRESH_RELOGIN or st in (400, 401, 403):
                d.update(status="needs_login", needs_consent=True, last_error={"kind": "login", "detail": code or f"HTTP {st}", "at": self.clock()})
                d.pop("tokens", None)
                raise ChatGptError("login", code or "갱신 거부")
            raise ChatGptError("unavailable", f"갱신 HTTP {st}")

    # 4) 연결 해제: 원격 로그아웃을 확인 못 해도 로컬 토큰은 지우고 그 사실을 남긴다
    def disconnect(self) -> dict[str, Any]:
        with self.store.locked() as d:
            t, client_id = d.pop("tokens", None), d.get("client_id")
            d["status"] = "disconnected"
            for k in ("user", "last_error", "pending"):
                d.pop(k, None)
        remote: bool | None = None
        if t and t.get("refresh_token") and client_id:
            remote = False
            try:
                ep = self.oidc().get("revocation_endpoint")
                for wait in (0, 1, 3):  # 5xx·네트워크만 다시
                    if wait:
                        self.sleep(wait)
                    try:
                        st, _, _ = self._form(ep, {"token": t["refresh_token"], "token_type_hint": "refresh_token", "client_id": client_id})
                    except ChatGptError:
                        continue
                    if st == 200:
                        remote = True
                        break
                    if st < 500:
                        break
            except ChatGptError:
                remote = False
        with self.store.locked() as d:
            if remote is False:
                d["revoke_failed"] = True
            else:
                d.pop("revoke_failed", None)
        return {"remote_logout": remote}

    def status(self) -> dict[str, Any]:
        d = self.store.peek()
        return {"connected": d.get("status") == "connected" and bool(d.get("tokens")), "state": d.get("status") or "disconnected", "hold": self.hold(),
                "email": (d.get("user") or {}).get("email"), "model": d.get("model"), "last_error": d.get("last_error"),
                "remote_logout_failed": bool(d.get("revoke_failed"))}

    HOLD = {"limit": 1800, "unavailable": 60}  # 한도 30분, 인터넷·일시 오류 1분 동안 새 호출을 멈춤(무한 반복 방지)

    def note_error(self, e: ChatGptError) -> None:
        if e.kind in self.HOLD:
            with self.store.locked() as d:
                d["hold"] = {"kind": e.kind, "until": self.clock() + self.HOLD[e.kind]}

    def hold(self) -> str | None:
        h = self.store.peek().get("hold")
        if not h or h["until"] <= self.clock():
            return None
        left = max(1, int((h["until"] - self.clock()) // 60))
        return f"ChatGPT 사용 한도 도달 · 약 {left}분 뒤 다시 시도" if h["kind"] == "limit" else "인터넷·ChatGPT 연결 대기 중"

    def clear_hold(self) -> None:
        with self.store.locked() as d:
            d.pop("hold", None)

    def set_model(self, model: str) -> None:
        with self.store.locked() as d:
            d["model"] = model


# ───────────────────────── 모델 호출(Responses API) ─────────────────────────
@dataclass
class ChatGptAi(OpenAiCompatAi):
    """GPT 판단 전부(요약·주제·기술/역할·한국어 다듬기·통 대조·같은 중심·검색 의도·공고 요건·요청 계획)를 구독 모델로.
    프롬프트·검증·나눠 다시 묻기는 OpenAiCompatAi의 메서드를 그대로 쓰고, 모델 호출(_json)만 Responses API로 바꾼다.
    임베딩은 하지 않는다(구독 토큰을 /embeddings에 쓰지 않음 → 로컬 ONNX 임베더)."""

    auth: Any = None
    model: str = ""
    name: str = "chatgpt"

    def __post_init__(self) -> None:
        self.name = f"chatgpt:{self.model}" if self.model else "chatgpt"
        self.chat_model = self.model

    def embed(self, texts: list[str]) -> Any:
        raise ChatGptError("config", "임베딩은 로컬 임베더가 맡아요")

    def embed_ready(self) -> bool:
        return False

    def status(self) -> tuple[str, str]:
        st = self.auth.status()
        if not st["connected"]:
            return "not_ready", "ChatGPT 다시 로그인 필요" if st["state"] == "needs_login" else "ChatGPT 연결 안 됨"
        if not self.model:
            return "not_ready", "ChatGPT 모델을 골라 주세요"
        hold = self.auth.hold()
        if hold:
            return "not_ready", hold
        return "ready", f"ChatGPT · {self.model}"

    def _get(self, path: str) -> Any:
        tok = self.auth.access_token()
        for attempt in range(2):
            st, raw = self.auth.transport.request("GET", API + path, {"Authorization": f"Bearer {tok}", "Accept": "application/json"}, None)
            if st == 401 and attempt == 0:
                tok = self.auth.access_token(force_refresh=True, seen=tok)
                continue
            if st != 200:
                raise classify(st, _err_code(raw))
            return json.loads(raw)
        raise ChatGptError("login")

    def models(self) -> list[dict[str, str]]:
        j = self._get("/models")
        out = []
        for m in j.get("models") or []:
            slug = m.get("slug") or m.get("id")
            if m.get("visibility") == "list" and slug:
                out.append({"slug": slug, "name": m.get("display_name") or slug})
        return out

    def respond(self, instructions: str, prompt: str) -> str:
        """스트리밍 응답. 받은 delta는 임시값이고 response.completed가 와야만 결과로 인정한다."""
        body = {"model": self.model, "instructions": instructions, "stream": True, "store": False,
                "input": [{"role": "user", "content": [{"type": "input_text", "text": prompt}]}]}
        last: ChatGptError | None = None
        for wait in (0, 2, 5):  # 503·네트워크만 짧게 재시도(한도·권한·로그인은 즉시 멈춤)
            if wait:
                self.auth.sleep(wait)
            try:
                return self._stream_once(body)
            except ChatGptError as e:
                if e.kind != "unavailable":
                    self.auth.note_error(e)
                    raise
                last = e
        last = last or ChatGptError("unavailable")
        self.auth.note_error(last)
        raise last

    def _stream_once(self, body: dict[str, Any]) -> str:
        tok = self.auth.access_token()
        for attempt in range(2):
            h = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json", "Accept": "text/event-stream"}
            st, lines = self.auth.transport.stream(API + "/responses", h, json.dumps(body).encode())
            if st == 401 and attempt == 0:
                tok = self.auth.access_token(force_refresh=True, seen=tok)
                continue
            if st != 200:
                raise classify(st, _err_code(b"".join(lines)))
            return read_sse(lines)
        raise ChatGptError("login")

    def _json(self, prompt: str, max_tokens: int = 4096) -> Any:  # max_tokens: 구독 연동은 출력 한도 옵션을 받지 않음(문서)
        why = ""
        for attempt in range(2):
            text = self.respond("JSON 객체 하나만 출력한다. 설명·마크다운 없이." + (" 목록은 짧게, JSON만." if attempt else ""), prompt)
            try:
                return _extract_json(text)
            except ValueError:
                why = f"길이={len(text)}"
        raise ChatGptError("invalid", f"JSON 아님({why})")

    def extract_posting(self, text: str) -> dict[str, Any]:
        """공고에서 추출한 텍스트만 보낸다(이력서·포트폴리오 검색·근거·점수는 로컬)."""
        try:
            return validate_posting(self._json(POSTING_PROMPT.replace("{text}", text)))
        except ValueError as e:
            raise ChatGptError("invalid", str(e)) from e

    def plan(self, text: str, context: dict[str, Any]) -> dict[str, Any]:
        """context는 호출 측이 클라우드용으로 줄인 것(PlanRunner.cloud_context). 폴더·통 이름은 보내지 않는다."""
        p = (PLAN_PROMPT.replace("{folders}", "(전송하지 않음)").replace("{rolls}", "(전송하지 않음)")
             .replace("{previous}", context.get("previous") or "(없음)").replace("{text}", text[:500]))
        try:
            return validate_plan(self._json(p))
        except ValueError as e:
            raise ChatGptError("invalid", str(e)) from e


def read_sse(lines: Iterator[bytes]) -> str:
    partial: list[str] = []  # 임시 출력(완료 전에는 결과로 쓰지 않음)
    data: list[str] = []
    for raw in list_or_iter(lines):
        ln = raw.decode("utf-8", "replace").rstrip("\r\n")
        if ln.startswith("data:"):
            data.append(ln[5:].strip())
            continue
        if ln or not data:
            continue
        payload, data = "\n".join(data), []
        try:
            ev = json.loads(payload)
        except ValueError:
            continue
        t = ev.get("type")
        if t == "response.output_text.delta":
            partial.append(ev.get("delta") or "")
        elif t == "response.completed":
            resp = ev.get("response") or {}
            texts = [c.get("text", "") for o in resp.get("output") or [] if o.get("type") == "message"
                     for c in o.get("content") or [] if c.get("type") == "output_text"]
            return "".join(texts) if texts else "".join(partial)
        elif t in ("response.failed", "error"):
            err = (ev.get("response") or {}).get("error") or ev.get("error") or {}
            raise classify(0, str(err.get("code") or "")) if err.get("code") else ChatGptError("unavailable", t)
        elif t == "response.incomplete":
            raise ChatGptError("stream", "response.incomplete")
    raise ChatGptError("stream", "response.completed 없이 끝남")


def list_or_iter(lines: Iterator[bytes]) -> Iterator[bytes]:
    """한 덩어리로 온 본문(가짜 transport·버퍼)도 줄 단위로."""
    for chunk in lines:
        yield from chunk.splitlines(keepends=True) if b"\n" in chunk[:-1] else [chunk]


@dataclass
class ChatGptService:
    """api·worker 공용 진입점. 토큰은 파일 잠금으로 공유한다."""

    auth: ChatGptAuth

    def ai(self, model: str) -> ChatGptAi:
        return ChatGptAi(auth=self.auth, model=model)

    def models(self) -> list[dict[str, str]]:
        return ChatGptAi(auth=self.auth).models()
