"""로컬 임베더(의미 검색). Ollama·외부 API 키 없이 Docker 안의 embed 서비스(BAAI/bge-m3 공식 ONNX)가 벡터를 만든다.

index_id = 모델 파일 해시 + 전처리(풀링·정규화·최대 길이) 식별자. 차원이 같아도 index_id가 다르면 섞지 않는다.
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

import numpy as np


class EmbedderUnavailable(Exception):
    pass


@dataclass
class LocalEmbedder:
    url: str = "http://embed:8100"
    timeout: float = 120
    _info: tuple[float, dict[str, Any]] = field(default=(0.0, {}))

    def info(self) -> dict[str, Any]:
        t, i = self._info
        if time.monotonic() - t < 30 and i:
            return i
        try:
            with urllib.request.urlopen(self.url + "/info", timeout=3) as r:
                i = json.loads(r.read())
        except (urllib.error.URLError, OSError, ValueError):
            i = {}
        self._info = (time.monotonic(), i)
        return i

    def ready(self) -> bool:
        return bool(self.info().get("ready"))

    @property
    def index_id(self) -> str | None:
        return self.info().get("index_id")

    @property
    def dim(self) -> int | None:
        return self.info().get("dim")

    def embed(self, texts: list[str]) -> list[np.ndarray]:
        req = urllib.request.Request(self.url + "/embed", data=json.dumps({"texts": texts}).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                j = json.loads(r.read())
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise EmbedderUnavailable(f"로컬 임베더에 연결하지 못했어요({type(e).__name__})") from e
        if j.get("index_id") != self.index_id:
            self._info = (0.0, {})
            raise EmbedderUnavailable("임베더 모델이 바뀌었어요(색인 식별자 불일치)")
        arr = np.frombuffer(base64.b64decode(j["vectors"]), dtype=np.float32).reshape(len(texts), j["dim"])
        return [arr[i].copy() for i in range(len(texts))]
