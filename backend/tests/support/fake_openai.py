"""ChatGPT 구독 연동 시험용 가짜 OpenAI(auth.openai.com·api.openai.com). 실제 ChatGptAuth·ChatGptAi 코드를 그대로 지나가게
HTTP 층(Transport)만 바꾼다. ID 토큰은 시험용 RSA 키로 진짜 RS256 서명을 한다(서명 검증 경로까지 시험)."""
from __future__ import annotations

import base64
import hashlib
import json
import random
import threading
import urllib.parse
from typing import Any, Callable, Iterator

from inkwell.adapters.ai import chatgpt as cg

ISSUER = "https://auth.openai.com"


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _probable_prime(bits: int, rnd: random.Random) -> int:
    def mr(n: int) -> bool:
        d, s = n - 1, 0
        while d % 2 == 0:
            d, s = d // 2, s + 1
        for _ in range(20):
            x = pow(rnd.randrange(2, n - 1), d, n)
            if x in (1, n - 1):
                continue
            for _ in range(s - 1):
                x = pow(x, 2, n)
                if x == n - 1:
                    break
            else:
                return False
        return True

    while True:
        c = rnd.getrandbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1
        if all(c % p for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)) and mr(c):
            return c


_KEY: tuple[int, int, int] | None = None


def rsa_key() -> tuple[int, int, int]:
    """(n, e, d) 2048비트. 시험 전체에서 한 번만 만든다(고정 시드)."""
    global _KEY
    if _KEY is None:
        rnd = random.Random(20261209)
        e = 65537
        while True:
            p, q = _probable_prime(1024, rnd), _probable_prime(1024, rnd)
            phi = (p - 1) * (q - 1)
            if p != q and phi % e and (p * q).bit_length() == 2048:
                _KEY = (p * q, e, pow(e, -1, phi))
                break
    return _KEY


def sign_jwt(claims: dict[str, Any], kid: str = "k1") -> str:
    n, _, d = rsa_key()
    h = _b64u(json.dumps({"alg": "RS256", "kid": kid}).encode())
    p = _b64u(json.dumps(claims).encode())
    info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(f"{h}.{p}".encode()).digest()
    em = b"\x00\x01" + b"\xff" * (256 - 3 - len(info)) + b"\x00" + info
    return f"{h}.{p}.{_b64u(pow(int.from_bytes(em, 'big'), d, n).to_bytes(256, 'big'))}"


def sse(*events: dict[str, Any]) -> bytes:
    return b"".join(b"data: " + json.dumps(e, ensure_ascii=False).encode() + b"\n\n" for e in events)


def completed(text: str) -> tuple[int, bytes]:
    """정상 응답: delta 두 조각 + response.completed."""
    half = len(text) // 2
    return 200, sse({"type": "response.output_text.delta", "delta": text[:half]}, {"type": "response.output_text.delta", "delta": text[half:]},
                    {"type": "response.completed", "response": {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}})


def cut(text: str) -> tuple[int, bytes]:
    """중간 끊김: delta만 오고 response.completed 없이 끝남."""
    return 200, sse({"type": "response.output_text.delta", "delta": text})


def err(status: int, code: str) -> tuple[int, bytes]:
    return status, json.dumps({"error": {"code": code, "message": "x"}}).encode()


class FakeOpenAi:
    """요청을 기록하고, responses 호출에는 시험이 넣은 응답을 차례로 돌려준다."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.calls: list[dict[str, Any]] = []
        self.responses: list[Any] = []  # (status, bytes) 또는 callable(body)->(status, bytes)
        self.models = [{"slug": "gpt-test-mini", "display_name": "GPT Test mini", "visibility": "list"},
                       {"slug": "hidden-model", "display_name": "숨김", "visibility": "hide"}]
        self.refresh_fail: str | None = None
        self.revoke_status = 200
        self.nonce_override: str | None = None
        self.scope = cg.SCOPE
        self.n_refresh = 0
        self.lock = threading.Lock()
        self.issued = 0
        self.pending_nonce: str | None = None

    def _tokens(self) -> dict[str, Any]:
        self.issued += 1
        return {"access_token": f"at-{self.issued}", "refresh_token": f"rt-{self.issued}", "expires_in": 3600, "token_type": "Bearer", "scope": self.scope}

    def request(self, method: str, url: str, headers: dict[str, str], data: bytes | None = None) -> tuple[int, bytes]:
        form = dict(urllib.parse.parse_qsl(data.decode())) if data and "form-urlencoded" in headers.get("Content-Type", "") else {}
        with self.lock:
            self.calls.append({"method": method, "url": url, "form": form, "auth": headers.get("Authorization")})
        if url == cg.DISCOVERY_URL:
            return 200, json.dumps({"issuer": ISSUER, "jwks_uri": ISSUER + "/jwks", "revocation_endpoint": ISSUER + "/oauth/revoke"}).encode()
        if url == ISSUER + "/jwks":
            n, e, _ = rsa_key()
            return 200, json.dumps({"keys": [{"kty": "RSA", "kid": "k1", "alg": "RS256", "n": _b64u(n.to_bytes(256, "big")), "e": _b64u(e.to_bytes(3, "big"))}]}).encode()
        if url == cg.TOKEN_URL and form.get("grant_type") == "authorization_code":
            with self.lock:
                tok = self._tokens()
            tok["id_token"] = sign_jwt({"iss": ISSUER, "aud": form["client_id"], "sub": "user-1", "email": "tester@example.com",
                                        "exp": self.clock() + 3600, "nonce": self.nonce_override or self.pending_nonce})
            return 200, json.dumps(tok).encode()
        if url == cg.TOKEN_URL and form.get("grant_type") == "refresh_token":
            with self.lock:
                self.n_refresh += 1
                if self.refresh_fail:
                    return 400, json.dumps({"error": self.refresh_fail}).encode()
                return 200, json.dumps(self._tokens()).encode()
        if url == ISSUER + "/oauth/revoke":
            return self.revoke_status, b""
        if url == cg.API + "/models":
            if headers.get("Authorization") != f"Bearer at-{self.issued}":
                return 401, b'{"detail":"expired"}'
            return 200, json.dumps({"models": self.models}).encode()
        return 404, b"{}"

    def stream(self, url: str, headers: dict[str, str], data: bytes) -> tuple[int, Iterator[bytes]]:
        body = json.loads(data)
        with self.lock:
            self.calls.append({"method": "POST", "url": url, "body": body, "auth": headers.get("Authorization")})
        r = self.responses.pop(0) if self.responses else (500, b"{}")
        if callable(r):
            r = r(body)
        st, raw = r
        return st, iter([raw])

    def api_calls(self) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["url"].startswith(cg.API)]

    def sent_text(self) -> str:
        return json.dumps([c.get("body") for c in self.calls if c.get("body")], ensure_ascii=False)


def connect(auth: cg.ChatGptAuth, fake: FakeOpenAi, model: str = "gpt-test-mini") -> None:
    """브라우저 로그인·승인까지 끝난 것처럼: start → (가짜 auth 서버가 nonce를 받음) → finish."""
    url = auth.start("http://127.0.0.1:8081/auth/callback", "http://localhost:8081/")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    fake.pending_nonce = q["nonce"]
    auth.finish({"code": "c1", "state": q["state"], "client_id": "oaiapp_test", "scope": cg.SCOPE}, "http://127.0.0.1:8081/auth/callback")
    auth.set_model(model)
