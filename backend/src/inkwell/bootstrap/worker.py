"""워커 루프: 작업 큐·요청 실행·공고 분석을 처리한다. 로컬 AI를 부르는 것은 워커뿐이다(설계서 §4)."""
from __future__ import annotations

import json
import logging
import signal
import time
from typing import Any

from inkwell.bootstrap.container import Container

log = logging.getLogger("inkwell.worker")


class Worker:
    def __init__(self, c: Container) -> None:
        self.c = c
        self._last_ai = 0.0
        self._last_sweep = 0.0
        self.stop = False

    def heartbeat(self) -> None:
        with self.c.deps.db.uow() as tx:
            tx.x("INSERT INTO settings(key, value) VALUES ('worker_heartbeat', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", self.c.deps.now())

    def ai_ready(self) -> bool:
        """GPT 판단(요약·분류·분석) 가능 여부: 지금 모드의 모델(ChatGPT 구독 또는 로컬 AI) 상태."""
        with self.c.deps.db.read() as tx:
            s = tx.one("SELECT status, paused FROM ai_state WHERE id=1")
        return s["status"] == "ready" and not s["paused"]

    def embed_ready(self) -> bool:
        from inkwell.search.semantic_index import embedder_of
        return embedder_of(self.c.deps).ready()

    def run_once(self, refresh_ai: bool = True) -> bool:
        """한 바퀴. 처리한 일이 있으면 True(테스트는 False가 될 때까지 돌린다)."""
        did = False
        now = time.monotonic()
        if refresh_ai and now - self._last_ai > 15:
            self._last_ai = now
            try:
                self.c.ai_control.refresh()
            except Exception:  # noqa: BLE001
                log.exception("ai status")
        if now - self._last_sweep > 60:
            self._last_sweep = now
            self.c.query_inputs.sweep()
            self.c.postings.sweep()
            self.c.intake.sweep_assets()
        ready = self.ai_ready()
        with self.c.deps.db.read() as tx:
            paused = bool(tx.val("SELECT paused FROM ai_state WHERE id=1"))  # 사용자 일시 중지: 모든 새 GPT 호출을 멈춤
        for mid in self.c.intake.pending_fetch():  # 공고 링크 가져오기(인터넷은 이 단계만, OCR은 맥 안)
            self.c.intake.process_fetch(mid)
            did = True
        if ready:
            for b in self.c.intake.pending_entries():  # 추천 범위 폴더 안 후보 파일 읽기
                did = self.c.intake.process_entry(b) != "waiting_ai" or did
        for mid in self.c.postings.pending():
            if not paused and (ready or self.c.postings.provider(mid) == "chatgpt"):  # ChatGPT로 시작한 공고는 로컬 AI 상태와 무관(일시 중지는 공통)
                did = self.c.postings.process_ai(mid) in ("evaluated", "failed") or did
                continue
            with self.c.deps.tempdb.read() as tx:  # 사용자가 요건을 직접 고친 세션은 모델 없이 평가
                s = tx.one("SELECT requirements FROM posting_sessions WHERE id=?", mid)
            if s and s["requirements"]:
                self.c.postings.evaluate(mid)
                did = True
        try:  # 내 프로젝트에 맞는 공고: 대기 중인 ‘공고 찾기’·자동 갱신 하나(수집은 인터넷, 평가는 맥 안)
            did = self.c.jobrecs.step() or did
        except Exception:  # noqa: BLE001
            log.exception("job recs")
        rid = self.c.runs.lease(ready, paused)
        if rid:
            self.c.runs.process(rid)
            did = True
        job = self.c.queue.lease()
        if job:
            if job["stage"] == "embed" and not self.embed_ready():
                self.c.queue.finish(job["id"], "paused", "ai_not_ready", {"reason": "로컬 임베더 준비 중 · 키워드 검색은 계속돼요"})
            elif job["stage"] in ("profile", "summary", "topic") and not ready:
                with self.c.deps.db.read() as tx:
                    why = tx.val("SELECT detail FROM ai_state WHERE id=1")
                self.c.queue.finish(job["id"], "paused", "ai_not_ready", {"reason": (json.loads(why or "{}").get("detail") or "AI 준비 중")})
            else:
                self.c.stages.run(job)
            did = True
        if not did and self.c.semantic is not None:  # 한가할 때 의미 색인을 배경에서 다시 만듦(재시작하면 이어서)
            try:
                did = self.c.semantic.step() > 0
            except Exception:  # noqa: BLE001
                log.exception("semantic index")
        return did

    def drain(self, limit: int = 500, refresh_ai: bool = False) -> int:
        n = 0
        while n < limit and self.run_once(refresh_ai):
            n += 1
        return n

    def forever(self) -> None:
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stop", True))
        last_hb = 0.0
        while not self.stop:
            if time.monotonic() - last_hb > 10:
                self.heartbeat()
                last_hb = time.monotonic()
            try:
                busy = self.run_once()
            except Exception:  # noqa: BLE001
                log.exception("worker tick")
                busy = False
            if not busy:
                time.sleep(1.0)


def main() -> None:
    from inkwell.bootstrap.container import build_container, production_deps

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    w = Worker(build_container(production_deps()))
    log.info("worker started")
    w.forever()


if __name__ == "__main__":
    main()
