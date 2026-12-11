"""의미 색인 관리: 새 임베더(index_id)로 기존 자료의 벡터를 배경에서 다시 만들고, 검증한 뒤에만 검색에 쓰도록 전환한다.

- 대상: 현재 버전의 현재 세대 구간(재업로드·재분석 없음, 이미 추출한 구간 텍스트만 다시 벡터화).
- 재시작하면 빠진 구간부터 이어서(행 단위로 저장하므로 진행분이 남는다).
- 전환 전 검증: 대상 구간 100% 벡터화, 차원 일치, 정규화(노름≈1), 임베더 자체 시험(같은 뜻의 한국어 문장이 다른 뜻보다 가까움).
- 검색은 settings.semantic_index(전환된 index_id)와 지금 임베더의 index_id가 같을 때만 의미 검색을 켠다(차원만 보지 않음).
"""
from __future__ import annotations

from typing import Any

import numpy as np

from dataclasses import dataclass

from inkwell.shared.app import Deps, dumps, loads

POP = ("FROM segments s JOIN versions v ON v.id=s.version_id AND s.generation=v.index_generation "
       "JOIN documents d ON d.current_version_id=v.id AND d.visibility='active'")  # 휴지통·폴더로 묶인 자료는 낱개 색인 안 함(임베딩 단계와 같은 규칙)
SELF_TEST = [("강아지와 공원을 산책했다", "반려견이랑 공원에서 걸었다", "분기 매출 보고서를 제출했다"),
             ("회의 일정을 다음 주로 미뤘다", "미팅 날짜를 다음 주로 연기했다", "새 노트북을 샀다")]


def active_index(tx: Any) -> dict[str, Any] | None:
    r = tx.one("SELECT value FROM settings WHERE key='semantic_index'")
    return loads(r["value"]) if r else None


class SemanticIndex:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def state(self) -> dict[str, Any]:
        e = embedder_of(self.d)
        ready = e.ready()
        target = e.index_id if ready else None
        with self.d.db.read() as tx:
            act = active_index(tx)
            total = tx.val(f"SELECT COUNT(*) {POP}")
            done = tx.val(f"SELECT COUNT(*) {POP} JOIN seg_vectors2 sv ON sv.segment_id=s.id AND sv.index_id=?", target) if target else 0
        on = bool(ready and act and act.get("id") == target)
        return {"embedder_ready": ready, "target": target, "active": (act or {}).get("id"), "done": done, "total": total, "semantic": on,
                "checks": (act or {}).get("checks")}

    def step(self, limit: int = 64) -> int:
        """워커가 틈틈이: 빠진 벡터를 최대 limit개 만들고, 다 되면 검증 후 전환. 반환: 처리한 구간 수."""
        e = embedder_of(self.d)
        if not e.ready():
            return 0
        target = e.index_id
        with self.d.db.read() as tx:
            rows = tx.q(f"SELECT s.id, s.raw_text, s.parent_context {POP} WHERE NOT EXISTS (SELECT 1 FROM seg_vectors2 sv WHERE sv.segment_id=s.id AND sv.index_id=?) "
                        f"ORDER BY s.rowid DESC LIMIT ?", target, limit)
            act = active_index(tx)
        if rows:
            self.write(rows, e)
            return len(rows)
        if not act or act.get("id") != target:
            self.activate(target, e)
        return 0

    def write(self, rows: list[dict[str, Any]], e: Any) -> None:
        for i in range(0, len(rows), 16):
            batch = rows[i:i + 16]
            vecs = e.embed([text_of(s) for s in batch])
            with self.d.db.uow() as tx:
                for s, v in zip(batch, vecs):
                    v = v / (np.linalg.norm(v) or 1)
                    tx.x("INSERT OR REPLACE INTO seg_vectors2(segment_id, index_id, vec) VALUES (?,?,?)", s["id"], e.index_id, v.astype(np.float32).tobytes())

    def activate(self, target: str, e: Any) -> dict[str, Any]:
        """검증을 통과해야만 전환. 실패하면 예전 상태(의미 검색 준비 중) 그대로."""
        with self.d.db.read() as tx:
            total = tx.val(f"SELECT COUNT(*) {POP}")
            vecs = [np.frombuffer(r["vec"], dtype=np.float32) for r in tx.q(f"SELECT sv.vec {POP} JOIN seg_vectors2 sv ON sv.segment_id=s.id AND sv.index_id=? LIMIT 200", target)]
            done = tx.val(f"SELECT COUNT(*) {POP} JOIN seg_vectors2 sv ON sv.segment_id=s.id AND sv.index_id=?", target)
        dims = {len(v) for v in vecs}
        norms_ok = all(abs(float(np.linalg.norm(v)) - 1) < 0.01 for v in vecs)
        test = self_test(e)
        checks = {"coverage": f"{done}/{total}", "dims": sorted(dims), "norms_ok": norms_ok, "self_test": test}
        ok = done == total and len(dims) <= 1 and (not e.dim or not dims or dims == {e.dim}) and norms_ok and test["ok"]
        if ok:
            with self.d.db.uow() as tx:
                tx.x("INSERT INTO settings(key, value) VALUES ('semantic_index', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     dumps({"id": target, "activated_at": self.d.now(), "checks": checks}))
        return {"ok": ok, "checks": checks}


def text_of(s: dict[str, Any]) -> str:
    """문서 색인과 같은 전처리(검색어는 질의 문장 그대로)."""
    return (s["parent_context"] + " · " if s["parent_context"] else "") + s["raw_text"]


def self_test(e: Any) -> dict[str, Any]:
    if getattr(e, "dim", None) is None:  # 시험용 해시 임베더 등: 의미 시험 대상 아님
        return {"ok": True, "skipped": True}
    rows = []
    for a, b, c in SELF_TEST:
        va, vb, vc = [v / (np.linalg.norm(v) or 1) for v in e.embed([a, b, c])]
        rows.append({"same": round(float(va @ vb), 3), "other": round(float(va @ vc), 3)})
    return {"ok": all(r["same"] > r["other"] + 0.05 for r in rows), "pairs": rows}


@dataclass
class AiEmbedder:
    """테스트·예전 구성: LocalAi(ScriptedAi 등)의 embed를 그대로 쓰는 어댑터."""

    ai: Any

    def ready(self) -> bool:
        return bool(getattr(self.ai, "embed_ready", lambda: True)())

    @property
    def index_id(self) -> str:
        return f"ai:{getattr(self.ai, 'embed_model', None) or self.ai.name}"

    @property
    def dim(self) -> int | None:
        return None

    def embed(self, texts: list[str]) -> list[np.ndarray]:
        return self.ai.embed(texts)


def embedder_of(d: Any) -> Any:
    """Deps.embedder(운영: Docker 안 ONNX), 없으면 LocalAi.embed(시험용)."""
    return d.embedder if getattr(d, "embedder", None) is not None else AiEmbedder(getattr(d.ai, "local", d.ai))
