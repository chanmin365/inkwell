"""AI 실행 방식.

두 단계로 나눈다.
1) 앱 전체 모드(settings.ai_mode): local(이 맥의 Ollama) / chatgpt(GPT 판단 전부를 ChatGPT 구독으로, Ollama를 부르지 않음).
   chatgpt 모드로 바꾸려면 ‘자동 요약·분류에서도 추출 텍스트가 OpenAI로 전송’에 대한 확인이 필요하다. 바꿔도 기존 자료를 보내거나
   전체 재분류를 시작하지 않는다. 남아 있던 Ollama 대기 작업은 mode_switched로 멈춰 두고 사용자가 고르면 ChatGPT로 다시 처리한다.
2) 공고 분석·AI에게 요청의 실행별 방식(ai_provider, 시작할 때 기록). local 모드에서만 실행마다 고를 수 있다.

임베딩(의미 검색)은 모드와 무관하게 로컬 ONNX 임베더(adapters.embedder)가 맡는다.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

from inkwell.shared.app import Deps, dumps, loads
from inkwell.shared.kernel import Invalid

PROVIDERS = ("local", "chatgpt")
MODES = ("local", "chatgpt")
CONSENT = "ChatGPT 모드에서는 새로 넣는 자료의 자동 요약·분류·기술 분석, 공고 요건 추출, 검색 의도 해석, AI 요청 계획에 필요한 추출 텍스트가 OpenAI로 전송돼요."


class UserPaused(Exception):
    """처리함의 ‘일시 중지’: 새 GPT 호출(공고·요청·검색 해석·요약·분류)을 시작하지 않는다. 재개하면 대기 작업을 그대로 이어서."""


def user_paused(d: Deps) -> bool:
    with d.db.read() as tx:
        return bool(tx.val("SELECT paused FROM ai_state WHERE id=1"))


def ensure_running(d: Deps) -> None:
    if user_paused(d):
        raise UserPaused("일시 중지 중이에요 · 처리함에서 ‘다시 시작’을 누르면 이어서 처리해요")


def waiting_reason(d: Deps, provider: str | None) -> str | None:
    """대기 사유(지금 모드·기록된 방식 기준): 사용자 일시 중지 / 로그인·한도·인터넷 / 로컬 AI 미준비."""
    import json as _j
    with d.db.read() as tx:
        st = tx.one("SELECT status, paused, detail FROM ai_state WHERE id=1")
        mode = get_mode(tx)
    if st["paused"]:
        return "일시 중지 중 · 처리함에서 ‘다시 시작’을 누르면 이어서 처리해요"
    if provider == "chatgpt" or mode == "chatgpt":
        if d.cloud is not None:
            cs = d.cloud.auth.status()
            if not cs["connected"]:
                return "ChatGPT 다시 로그인 필요 · 처리함에서 다시 연결해 주세요" if cs["state"] == "needs_login" else "ChatGPT 연결 안 됨"
            if cs.get("hold"):
                return cs["hold"]
        return None
    if st["status"] != "ready":
        return "로컬 AI 대기 중 · " + ((_j.loads(st["detail"] or "{}").get("detail")) or "준비 중")
    return None


class ModeSwitched(Exception):
    """기록된 방식(local)이 지금 모드(chatgpt)에서 쓸 수 없음 → Ollama를 부르지 않고 사용자에게 다시 처리를 묻는다."""


def get_mode(tx: Any) -> str:
    r = tx.one("SELECT value FROM settings WHERE key='ai_mode'")
    v = loads(r["value"], "local") if r else "local"
    return v if v in MODES else "local"


def get_default(tx: Any) -> str:
    if get_mode(tx) == "chatgpt":
        return "chatgpt"
    r = tx.one("SELECT value FROM settings WHERE key='ai_provider'")
    v = loads(r["value"], "local") if r else "local"
    return v if v in PROVIDERS else "local"


def set_default(d: Deps, provider: str) -> dict[str, Any]:
    if provider not in PROVIDERS:
        raise Invalid("AI 방식은 local 또는 chatgpt예요")
    with d.db.read() as tx:
        if get_mode(tx) == "chatgpt" and provider == "local":
            raise Invalid("ChatGPT 모드에서는 로컬 AI(Ollama)를 쓰지 않아요")
    if provider == "chatgpt":
        _need_cloud(d)
    with d.db.uow() as tx:
        tx.x("INSERT INTO settings(key, value) VALUES ('ai_provider', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", dumps(provider))
    return {"provider": provider}


def set_mode(d: Deps, mode: str, confirm: bool = False) -> dict[str, Any]:
    """앱 전체 모드 전환. chatgpt로 갈 때는 전송 범위 확인(confirm) 필수. 진행 중 작업은 섞지 않는다."""
    if mode not in MODES:
        raise Invalid("모드는 local 또는 chatgpt예요")
    held = 0
    if mode == "chatgpt":
        if not confirm:
            raise Invalid("자동 요약·분류에서도 추출 텍스트가 OpenAI로 전송된다는 점을 확인해 주세요")
        _need_cloud(d)
    with d.db.uow() as tx:
        before = get_mode(tx)
        tx.x("INSERT INTO settings(key, value) VALUES ('ai_mode', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", dumps(mode))
        if mode == "chatgpt":
            tx.x("INSERT INTO settings(key, value) VALUES ('ai_provider', '\"chatgpt\"') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        if before != mode:
            # 전환 전에 줄 서 있던 GPT 판단 작업은 새 방식으로 자동 처리하지 않고 멈춰 둔다(사용자가 ‘다시 처리’를 고름). 실행 중인 것은 그 방식으로 끝낸다.
            held = tx.x("UPDATE jobs SET status='paused', error_code='mode_switched', detail=?, updated_at=? WHERE stage IN ('summary','topic','profile') "
                        "AND status IN ('queued','paused','retryable_error') AND COALESCE(error_code,'') NOT IN ('in_trash','in_folder')",
                        dumps({"reason": f"{'로컬 AI' if before == 'local' else 'ChatGPT'}로 기다리던 작업 · 지금 방식으로 다시 처리할지 골라 주세요", "from": before}), d.now())
    d.ai.invalidate() if hasattr(d.ai, "invalidate") else None
    return {"mode": mode, "held_jobs": held}


def resume_switched(d: Deps) -> dict[str, Any]:
    """전환 전 대기 작업을 지금 방식으로 다시 처리(같은 지문 행을 queued로 → 중복 자료·요약·통 없음)."""
    with d.db.uow() as tx:
        n = tx.x("UPDATE jobs SET status='queued', error_code=NULL, attempts=0, updated_at=? WHERE status='paused' AND error_code='mode_switched'", d.now())
    return {"requeued": n}


def _need_cloud(d: Deps) -> dict[str, Any]:
    if d.cloud is None:
        raise Invalid("ChatGPT 연동을 쓸 수 없는 설치예요")
    st = d.cloud.auth.status()
    if not st["connected"]:
        raise Invalid("ChatGPT가 연결되지 않았어요. 설정에서 ‘ChatGPT 연결’을 먼저 해 주세요")
    if not st.get("model"):
        raise Invalid("ChatGPT 모델을 먼저 골라 주세요")
    return st


def choose(d: Deps, requested: str | None) -> tuple[str, str | None]:
    """실행을 시작할 때 한 번: (방식, 모델). chatgpt 모드에서는 항상 chatgpt(로컬 요청은 거절)."""
    with d.db.read() as tx:
        mode = get_mode(tx)
        if requested is None:
            requested = get_default(tx)
    if requested not in PROVIDERS:
        raise Invalid("AI 방식은 local 또는 chatgpt예요")
    if mode == "chatgpt" and requested == "local":
        raise Invalid("ChatGPT 모드에서는 로컬 AI(Ollama)로 실행하지 않아요")
    if requested == "local":
        local = getattr(d.ai, "local", d.ai)
        return "local", getattr(local, "chat_model", None) or local.name
    return "chatgpt", _need_cloud(d)["model"]


def choose_retry(d: Deps, provider: str | None, recorded: str | None) -> tuple[str, str | None]:
    """‘다시 시도’(provider=None)는 기록된 방식으로. 단 chatgpt 모드에서 local로 기록된 예전 실행은 ChatGPT로(Ollama 안 부름)."""
    if provider is None:
        with d.db.read() as tx:
            mode = get_mode(tx)
        provider = "chatgpt" if mode == "chatgpt" else (recorded or "local")
    return choose(d, provider)


def ai_for(d: Deps, provider: str | None, model: str | None) -> Any:
    """기록된 방식의 모델. 일시 중지면 UserPaused, chatgpt 모드에서 local로 기록된 예전 실행은 Ollama를 부르지 않고 ModeSwitched."""
    ensure_running(d)
    if provider == "chatgpt":
        if d.cloud is None:
            from inkwell.adapters.ai.chatgpt import ChatGptError
            raise ChatGptError("config", "연동 없음")
        return d.cloud.ai(model or "")
    with d.db.read() as tx:
        if get_mode(tx) == "chatgpt":
            raise ModeSwitched("로컬 AI로 기다리던 실행이에요 · ChatGPT로 다시 실행할 수 있어요")
    return getattr(d.ai, "local", d.ai)


def is_cloud_error(e: Exception) -> bool:
    return type(e).__name__ == "ChatGptError"


class ModeAi:
    """Deps.ai 자리에 들어가는 전환기. 모드에 따라 로컬(Ollama) 또는 ChatGPT 모델로 넘긴다.
    작업 하나는 pin()으로 시작 시점의 모델에 고정해 중간에 방식이 섞이지 않게 한다. chatgpt 모드에서는 Ollama에 연결을 시도하지 않는다."""

    def __init__(self, db: Any, local: Any, cloud: Any) -> None:
        self.db, self.local, self.cloud = db, local, cloud
        self._cache: tuple[float, str] = (0.0, "local")
        self._pin = threading.local()

    def invalidate(self) -> None:
        self._cache = (0.0, self._cache[1])

    def mode(self) -> str:
        t, m = self._cache
        if time.monotonic() - t > 3:
            with self.db.read() as tx:
                m = get_mode(tx)
            self._cache = (time.monotonic(), m)
        return m

    def current(self) -> Any:
        pinned = getattr(self._pin, "ai", None)
        if pinned is not None:
            return pinned
        if self.mode() == "chatgpt" and self.cloud is not None:
            return self.cloud.ai(self.cloud.auth.status().get("model") or "")
        return self.local

    @contextmanager
    def pin(self) -> Iterator[Any]:
        ai = self.current()
        self._pin.ai = ai
        try:
            yield ai
        finally:
            self._pin.ai = None

    @property
    def name(self) -> str:
        return self.current().name

    def __getattr__(self, k: str) -> Any:
        return getattr(self.current(), k)
