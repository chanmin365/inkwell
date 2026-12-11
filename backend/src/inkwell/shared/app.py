"""유스케이스 공통 도구: 의존성 묶음(Deps)과 조회 범위 검사.

Deps는 컴포지션 루트(bootstrap/container.py)에서만 만든다. 유스케이스는 생성자로 받는다(원칙 3).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from inkwell.shared.kernel import Clock, IdGenerator, NotInScope


@dataclass
class Settings:
    data_dir: str = "/data"
    max_upload_mb: int = 200
    posting_ttl_seconds: int = 3600
    query_input_ttl_seconds: int = 3600
    timezone: str = "Asia/Seoul"
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "testserver")
    lease_seconds: int = 120
    worker_id: str = "worker"


@dataclass
class Deps:
    db: Any  # Database(영구)
    tempdb: Any  # Database(임시, 백업 제외)
    blobs: Any  # FileBlobStore
    tempfiles: Any  # TempFiles
    ai: Any  # LocalAi
    clock: Clock
    ids: IdGenerator
    fetcher: Any
    parsers: Any  # 형식 판별·파싱·OCR·시각 특징 묶음(adapters/parsers)
    settings: Settings = field(default_factory=Settings)
    renderer: Any = None  # 공개 공고 페이지 렌더링 캡처(adapters.renderer.PageRenderer), 없으면 None
    embedder: Any = None  # 의미 검색 임베더(adapters.embedder.LocalEmbedder, Docker 안 ONNX). 없으면 ai.embed
    cloud: Any = None  # ChatGPT 구독 연동(adapters.ai.chatgpt.ChatGptService). 공고 요건 추출·AI 요청 계획에만 쓴다

    def now(self) -> str:
        return self.clock.now().isoformat()

    def now_dt(self) -> datetime:
        return self.clock.now()


def dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def active_document(tx: Any, document_id: str) -> dict[str, Any]:
    """조회 범위 공통 규칙: 휴지통·삭제된 자료는 모든 파생 API에서 404(R09, T29)."""
    d = tx.one("SELECT * FROM documents WHERE id=? AND visibility='active'", document_id)
    if not d:
        raise NotInScope("현재 볼 수 없는 자료예요(휴지통이거나 삭제됨)")
    return d


def active_version(tx: Any, version_id: str) -> dict[str, Any]:
    v = tx.one("SELECT v.*, d.visibility FROM versions v JOIN documents d ON d.id=v.document_id WHERE v.id=?", version_id)
    if not v or v["visibility"] != "active":
        raise NotInScope("현재 볼 수 없는 자료예요(휴지통이거나 삭제됨)")
    return v


def display_title(doc: dict[str, Any]) -> str:
    return doc.get("title_override") or doc["title"]


def loads(s: Any, default: Any = None) -> Any:
    """JSON 열 해석. 비어 있으면 default."""
    if s is None or s == "":
        return default
    if isinstance(s, (dict, list)):
        return s
    return json.loads(s)
