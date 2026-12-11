"""공유 커널(shared kernel): 모든 모듈이 함께 쓰는 값 객체·포트·오류.

설계서 §5: DocumentId·VersionId·Locator·Evidence·Clock·IdGenerator는 shared에 둔다.
도메인 계층은 이 파일과 표준 라이브러리만 import 한다.
"""
from __future__ import annotations

import itertools
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol


# ───────────────────────── 시간·ID 포트 (원칙 6) ─────────────────────────
class Clock(Protocol):
    """현재 시각 포트. 유스케이스는 datetime.now()를 직접 부르지 않는다."""

    def now(self) -> datetime: ...


class IdGenerator(Protocol):
    """안정 ID 포트. 접두어로 객체 종류를 구분한다(doc_, ver_ …)."""

    def new(self, prefix: str) -> str: ...


class SystemClock:
    """운영용 시계. UTC 시간대가 있는 값을 돌려준다."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FixedClock:
    """테스트용 고정 시계. advance()로 TTL 만료 등을 한 줄로 재현한다."""

    def __init__(self, at: datetime | None = None) -> None:
        self._t = at or datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._t

    def advance(self, **kw: float) -> None:
        self._t = self._t + timedelta(**kw)

    def set(self, at: datetime) -> None:
        self._t = at


class UuidIds:
    """운영용 ID 생성기: 시간순 정렬이 가능한 UUIDv7 형식(표준 라이브러리로 직접 구성)."""

    def __init__(self) -> None:
        import os
        import time

        self._os, self._time = os, time

    def new(self, prefix: str) -> str:
        ms = int(self._time.time() * 1000)
        rand = int.from_bytes(self._os.urandom(10), "big")
        v = (ms << 80) | (0x7 << 76) | (rand & ((1 << 76) - 1))
        h = f"{v:032x}"
        return f"{prefix}_{h[:8]}{h[8:12]}{h[12:16]}{h[16:20]}{h[20:]}"


class SequentialIds:
    """테스트용 순번 ID. 결과를 재현할 수 있도록 접두어별로 1부터 센다."""

    def __init__(self) -> None:
        self._c: dict[str, itertools.count] = {}

    def new(self, prefix: str) -> str:
        c = self._c.setdefault(prefix, itertools.count(1))
        return f"{prefix}_{next(c):04d}"


# ───────────────────────── 도메인 오류 (§6 마지막 문단) ─────────────────────────
class DomainError(Exception):
    """도메인 오류의 공통 부모. HTTP 변환은 인바운드 어댑터 한 곳에서만 한다."""

    code = "error"
    status = 400
    retryable = False

    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        self.extra = extra


class Invalid(DomainError):
    code, status = "invalid_input", 422


class NotInScope(DomainError):
    """휴지통·삭제 등으로 현재 조회 범위 밖(404)."""

    code, status = "not_found", 404


class Conflict(DomainError):
    """기대 revision이 오래됨(409). latest에 최신 값을 담는다."""

    code, status = "conflict", 409


class Expired(DomainError):
    """임시 입력 만료(410)."""

    code, status = "expired", 410


class TooLarge(DomainError):
    code, status = "too_large", 413


class DiskFull(DomainError):
    code, status, retryable = "disk_full", 507, True


class NeedsInput(DomainError):
    """판정에 사용자 입력이 필요함(점수 축이 모두 비었을 때 등)."""

    code, status = "needs_input", 422


# ───────────────────────── 원문 위치(Locator)·근거(Evidence) ─────────────────────────
@dataclass(frozen=True)
class Locator:
    """형식별 원문 주소(§9.5). kind에 따라 쓰는 필드가 다르다.

    kind: page(PDF·스캔) / slide(PPTX) / para(DOCX·HWP) / sheet(XLSX·CSV) / image /
          block(TXT·MD·메모·기사) / lines(코드) / time(자막) / field(제목·메모 등 메타)
    """

    kind: str
    page: int | None = None
    rect: tuple[float, float, float, float] | None = None  # 원본 크기 기준 0~1 정규화
    slide: int | None = None
    heading: tuple[str, ...] = ()
    para: int | None = None
    sheet: str | None = None
    range: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    t_start: float | None = None
    t_end: float | None = None
    name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"kind": self.kind}
        for k in ("page", "rect", "slide", "para", "sheet", "range", "line_start", "line_end", "t_start", "t_end", "name"):
            v = getattr(self, k)
            if v is not None:
                d[k] = list(v) if isinstance(v, tuple) else v
        if self.heading:
            d["heading"] = list(self.heading)
        return d

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "Locator":
        d = dict(d)
        if "rect" in d and d["rect"] is not None:
            d["rect"] = tuple(d["rect"])
        if "heading" in d:
            d["heading"] = tuple(d["heading"])
        return Locator(**d)

    def label(self) -> str:
        """화면에 보이는 짧은 위치 표기(예: ‘p.3’, ‘음향!A8:D8’, ‘문단 2’)."""
        k = self.kind
        if k == "page":
            return f"p.{self.page}"
        if k == "slide":
            return f"슬라이드 {self.slide}"
        if k == "para":
            return " › ".join(self.heading + (f"문단 {self.para}",))
        if k == "sheet":
            return f"{self.sheet}!{self.range}" if self.sheet else f"{self.range}"
        if k == "image":
            return "이미지 영역"
        if k == "lines":
            return f"{self.line_start}행" if self.line_start == self.line_end else f"{self.line_start}–{self.line_end}행"
        if k == "time":
            return f"{fmt_seconds(self.t_start or 0)}–{fmt_seconds(self.t_end or 0)}"
        if k == "block":
            return f"블록 {self.para}" if self.para else "본문"
        if k == "field":
            return self.name or "메타데이터"
        return k


def fmt_seconds(s: float) -> str:
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


@dataclass(frozen=True)
class Evidence:
    """근거 = 특정 버전 + 형식별 위치 + 짧은 발췌(원칙 9)."""

    version_id: str
    locator: Locator
    quote: str
    segment_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "segment_id": self.segment_id,
            "locator": self.locator.to_dict(),
            "label": self.locator.label(),
            "quote": self.quote,
        }


# ───────────────────────── 한국어 텍스트 정규화 ─────────────────────────
_WS = re.compile(r"\s+")
_NUM = re.compile(r"(?<![\d.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?")


def norm_text(s: str) -> str:
    """검색용 정규화: NFKC, 소문자, 공백 하나로."""
    return _WS.sub(" ", unicodedata.normalize("NFKC", s or "")).strip().lower()


def compact(s: str) -> str:
    """띄어쓰기 변형을 흡수하기 위한 공백 제거형. 숫자의 천 단위 쉼표도 없앤다."""
    t = norm_text(s)
    t = _NUM.sub(lambda m: m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""), t)
    return t.replace(" ", "")


def normalize_name(s: str) -> str:
    """통 이름·주제 비교용 정규명: 공백·구두점 제거."""
    return re.sub(r"[\s·・\-_/.,'\"“”‘’()\[\]]+", "", norm_text(s))


@dataclass
class Page:
    """커서 페이지 결과."""

    items: list[Any]
    next_cursor: str | None = None
    total: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def roll_ref(name: str) -> str:
    """통 이름 표기: 사용자가 쓴 이름은 그대로 두고, 이름이 이미 ‘통’으로 끝나면 ‘통’을 덧붙이지 않는다(‘QA 발표 검수 통’ 통 방지)."""
    n = (name or "").strip()
    return f"‘{n}’" if n.endswith("통") else f"‘{n}’ 통"
