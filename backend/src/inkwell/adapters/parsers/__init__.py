"""파서 묶음(포트 구현): 유스케이스는 Parsers 객체만 받는다."""
from __future__ import annotations

from typing import Any


class Parsers:
    """형식 판별·파싱·OCR·시각 특징을 한 객체로 묶어 주입한다."""

    def __init__(self, ocr: Any = None) -> None:
        from inkwell.adapters.parsers import formats
        from inkwell.adapters import visual_fetch

        self._f = formats
        self._v = visual_fetch
        self.ocr = ocr or formats.ocr_image

    def detect(self, head: bytes, name: str, mime: str) -> str:
        return self._f.detect_format(head, name, mime)

    def parse(self, fmt: str, data: bytes, name: str) -> Any:
        return self._f.parse_any(fmt, data, name, self.ocr)

    def parse_html(self, html: str) -> Any:
        return self._f.parse_html(html)

    def visual(self, data: bytes) -> Any:
        return self._v.visual_features(data)

    def visual_similarity(self, *a: Any) -> float:
        return self._v.visual_similarity(*a)
