"""다른 값과 적용 근거(R07) — 사실 추출과 적용값 판정. 순수 함수.

원칙: 저장일·다수결·AI 신뢰 점수로 승자를 고르지 않는다. 명시적 정정·연장·대체 문구가 있을 때만
그 값을 적용값으로 채택하고, 아니면 conflict. 금액·날짜 파싱 실패를 0원·당일로 채우지 않는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from inkwell.shared.kernel import Evidence, compact

# ───────────────────────── 사실 ─────────────────────────


@dataclass(frozen=True)
class Fact:
    subject: str  # 대상(예: ‘한빛장학금’, ‘무선 마이크 대여’)
    attribute: str  # 마감일 / 단가 / 수량 / 합계 / 금액 / 날짜
    value: Any  # date 또는 Decimal
    raw: str
    evidence: Evidence
    document_id: str = ""
    title: str = ""
    unit: str | None = None  # KRW / USD / 개 …
    period: str | None = None  # ‘2026-1학기’ 등 대상 시기
    qualifier: str | None = None  # 예상 / 확정
    kind: str | None = None  # extension / correction / replacement (명시 문구)
    entity: str | None = None  # 업체 등 문서 주체
    entity_evidence: Evidence | None = None
    issued_at: str | None = None
    captured_at: str | None = None
    official: bool = True  # 공식 공지·문서인지(단톡 캡처 등은 False)

    def key(self) -> tuple:
        return (compact(self.subject), self.attribute, self.period, self.unit, self.qualifier)

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject, "attribute": self.attribute,
            "value": self.value.isoformat() if isinstance(self.value, date) else str(self.value),
            "raw": self.raw, "unit": self.unit, "period": self.period, "qualifier": self.qualifier, "kind": self.kind,
            "entity": self.entity, "document_id": self.document_id, "title": self.title,
            "issued_at": self.issued_at, "captured_at": self.captured_at, "official": self.official,
            "evidence": self.evidence.to_dict(),
            "entity_evidence": self.entity_evidence.to_dict() if self.entity_evidence else None,
        }


_DATE_PATS = [
    re.compile(r"(?:(20\d{2})[.\-/년]\s*)?(\d{1,2})\s*(?:월|[./])\s*(\d{1,2})\s*일?"),
]
_MONEY = re.compile(r"(?:(₩|\$|USD|KRW)\s*)?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(만\s*원|원|달러|USD|KRW|엔)?")
_SEMESTER = re.compile(r"(?:(20\d{2})\s*(?:년|학년도)?\s*)?([12])\s*학기")


def parse_date(text: str, default_year: int) -> tuple[date, str] | None:
    for p in _DATE_PATS:
        m = p.search(text)
        if m:
            y = int(m.group(1)) if m.group(1) else default_year
            try:
                return date(y, int(m.group(2)), int(m.group(3))), m.group(0).strip()
            except ValueError:
                return None
    return None


def parse_money(text: str) -> tuple[Decimal, str, str] | None:
    """금액 파싱. 단위가 없으면 금액으로 보지 않는다(0원으로 채우지 않음)."""
    for m in _MONEY.finditer(text):
        pre, num, suf = m.group(1), m.group(2), m.group(3)
        if not pre and not suf:
            continue
        try:
            v = Decimal(num.replace(",", ""))
        except InvalidOperation:
            continue
        cur = "KRW"
        if pre in ("$", "USD") or suf in ("달러", "USD"):
            cur = "USD"
        elif suf == "엔":
            cur = "JPY"
        if suf and suf.replace(" ", "") == "만원":
            v = v * 10000
        return v, cur, m.group(0).strip()
    return None


def detect_kind(text: str) -> str | None:
    if re.search(r"연장", text):
        return "extension"
    if re.search(r"정정|수정\s*공지|바로잡", text):
        return "correction"
    if re.search(r"대체|변경", text):
        return "replacement"
    return None


def detect_qualifier(text: str) -> str | None:
    if re.search(r"예상|예정|추정|예산", text):
        return "예상"
    if re.search(r"확정|실제\s*지출|최종", text):
        return "확정"
    return None


def detect_period(text: str, default_year: int) -> str | None:
    m = _SEMESTER.search(text)
    if not m:
        return None
    y = m.group(1) or str(default_year)
    return f"{y}-{m.group(2)}학기"


_SUBJECT = re.compile(r"([가-힣A-Za-z0-9]+(?:장학금|장학|공모전|지원사업|프로그램|축제|대회))")
_DEADLINE = re.compile(r"마감|기한|까지|접수\s*종료|제출")


def extract_text_facts(seg_text: str, evidence: Evidence, doc: dict[str, Any], default_year: int) -> list[Fact]:
    """문단·블록 하나에서 날짜형 사실을 뽑는다. 원문에서 확인 가능한 값만 채택."""
    facts: list[Fact] = []
    full = doc.get("context", "") + " " + seg_text
    subj_m = _SUBJECT.search(seg_text) or _SUBJECT.search(doc.get("context", "")) or _SUBJECT.search(doc.get("title", ""))
    subject = subj_m.group(1) if subj_m else doc.get("title", "")
    period = detect_period(seg_text, default_year) or detect_period(doc.get("context", ""), default_year)
    if _DEADLINE.search(seg_text):
        # 연장 문구가 있으면 ‘~까지 연장’의 날짜(마지막 날짜)를 적용값으로 본다
        dates = []
        for m in re.finditer(r"(?:(20\d{2})[.\-/년]\s*)?(\d{1,2})\s*(?:월|[./])\s*(\d{1,2})\s*일?", seg_text):
            try:
                dates.append((date(int(m.group(1)) if m.group(1) else default_year, int(m.group(2)), int(m.group(3))), m.group(0).strip()))
            except ValueError:
                pass
        if dates:
            kind = detect_kind(seg_text)
            d, raw = dates[-1] if kind else dates[0]
            facts.append(Fact(subject, "마감일", d, raw, evidence, doc.get("id", ""), doc.get("title", ""), None, period,
                              detect_qualifier(seg_text), kind, doc.get("entity"), doc.get("entity_evidence"),
                              doc.get("issued_at"), doc.get("captured_at"), doc.get("official", True)))
    money = parse_money(seg_text)
    if money and re.search(r"금액|비용|예산|지출|가격|원|달러", seg_text):
        v, cur, raw = money
        facts.append(Fact(subject, "금액", v, raw, evidence, doc.get("id", ""), doc.get("title", ""), cur, period,
                          detect_qualifier(full), detect_kind(seg_text), doc.get("entity"), doc.get("entity_evidence"),
                          doc.get("issued_at"), doc.get("captured_at"), doc.get("official", True)))
    return facts


def extract_row_facts(row: dict[str, Any], evidence: Evidence, doc: dict[str, Any]) -> list[Fact]:
    """표 한 행(품목·수량·단가·합계)을 사실로. 같은 행 안의 값만 묶는다(R08: 먼 행을 줍지 않음)."""
    out: list[Fact] = []
    item = row.get("item")
    if not item:
        return out
    for attr in ("수량", "단가", "합계"):
        raw = row.get(attr)
        if raw in (None, ""):
            continue
        num = re.sub(r"[^\d.\-]", "", str(raw))
        try:
            v = Decimal(num)
        except InvalidOperation:
            continue
        unit = "개" if attr == "수량" else ("USD" if "$" in str(raw) else "KRW")
        out.append(Fact(item, attr, v, str(raw), evidence, doc.get("id", ""), doc.get("title", ""), unit, None,
                        detect_qualifier(doc.get("context", "")), None, doc.get("entity"), doc.get("entity_evidence"),
                        doc.get("issued_at"), doc.get("captured_at"), True))
    return out


# ───────────────────────── 질문 해석·적용값 판정 ─────────────────────────
@dataclass(frozen=True)
class Question:
    attribute: str | None
    subject_terms: tuple[str, ...]
    entity: str | None


_ENTITY = re.compile(r"([A-Za-z가-힣0-9]+(?:업체|상사|기획|컴퍼니|스튜디오|음향|렌탈))")


def parse_question(q: str) -> Question:
    attr = None
    if re.search(r"마감|언제|기한|까지", q):
        attr = "마감일"
    elif "단가" in q:
        attr = "단가"
    elif re.search(r"수량|몇\s*(개|대)", q):
        attr = "수량"
    elif re.search(r"합계|총액", q):
        attr = "합계"
    elif re.search(r"얼마|금액|비용|가격", q):
        attr = "금액"
    ent = _ENTITY.search(q)
    entity = ent.group(1) if ent else None
    words = [w for w in re.split(r"[\s?]+", q) if w]
    stop = {"언제야", "언제", "얼마야", "얼마", "마감", "단가", "수량", "합계", "금액", "알려줘", "뭐야", "몇", "개야", "대야", "이", "가"}
    terms = tuple(compact(re.sub(r"(은|는|이|가|의|을|를)$", "", w)) for w in words if w not in stop and w != entity)
    return Question(attr, tuple(t for t in terms if t), entity)


@dataclass
class FactResolution:
    status: str  # resolved / conflict / insufficient
    applied: Fact | None = None
    reason: str = ""
    candidates: list[Fact] = field(default_factory=list)
    groups: list["FactResolution"] = field(default_factory=list)  # 다른 학기·통화·예상/확정은 따로
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "reason": self.reason, "label": self.label,
            "applied": self.applied.to_dict() if self.applied else None,
            "candidates": [f.to_dict() for f in self.candidates],
            "groups": [g.to_dict() for g in self.groups],
        }


def _same_value(facts: list[Fact]) -> bool:
    return len({str(f.value) for f in facts}) == 1


def _resolve_group(facts: list[Fact]) -> FactResolution:
    explicit = [f for f in facts if f.kind in ("extension", "correction", "replacement") and f.official]
    if explicit:
        # 명시 문구가 여러 개면 서로 다른 값일 때 우선을 정할 수 없다
        if _same_value(explicit):
            a = explicit[0]
            word = {"extension": "연장", "correction": "정정", "replacement": "변경"}[a.kind or "extension"]
            return FactResolution("resolved", a, f"‘{a.title}’에 {word}을 명시한 문구가 있어 이 값을 적용했어요", facts)
        return FactResolution("conflict", None, "정정·연장 문구가 서로 다른 값을 가리켜 적용값을 정할 수 없어요", facts)
    official = [f for f in facts if f.official]
    pool = official or facts
    if _same_value(pool):
        return FactResolution("resolved", pool[0], "확인한 자료의 값이 모두 같아요", facts)
    return FactResolution("conflict", None, "근거로 우선순위를 정할 수 없어 적용값 미확인이에요", facts)


def resolve_fact(question: Question, facts: Iterable[Fact]) -> FactResolution:
    """같은 대상의 후보를 대상·시기·항목·단위·예상/확정으로 나눈 뒤 각각 판정한다."""
    fs = [f for f in facts if question.attribute is None or f.attribute == question.attribute or (question.attribute == "금액" and f.attribute in ("단가", "합계", "금액"))]
    if question.subject_terms:
        def subj_hit(f: Fact) -> bool:
            s = compact(f.subject + " " + f.title + " " + (f.entity or ""))
            return any(t in s or s in t for t in question.subject_terms if len(t) >= 2)

        hit = [f for f in fs if subj_hit(f)]
        fs = hit or fs
    if question.entity:
        ent = compact(question.entity)
        with_entity = [f for f in fs if f.entity and compact(f.entity) == ent]
        if not with_entity:
            return FactResolution("insufficient", None, f"{question.entity} 문서에서 확인한 값이 없어요(업체를 확인할 수 없음)", [])
        fs = with_entity
    if not fs:
        return FactResolution("insufficient", None, "근거가 있는 값을 찾지 못했어요 · 미확인", [])
    groups: dict[tuple, list[Fact]] = {}
    for f in fs:
        groups.setdefault(f.key(), []).append(f)
    res = []
    for key, g in groups.items():
        r = _resolve_group(g)
        r.label = " · ".join(x for x in [g[0].subject, key[2] or "", g[0].qualifier or "", g[0].unit or ""] if x)
        res.append(r)
    if len(res) == 1:
        return res[0]
    # 여러 묶음: 시기·통화·예상/확정이 다르면 같은 수치의 모순이 아니다 → 후보별로 나눠 보여준다
    primary = next((r for r in res if r.status == "resolved"), res[0])
    out = FactResolution(primary.status, primary.applied, primary.reason, primary.candidates, [r for r in res if r is not primary], primary.label)
    if any(r.status == "conflict" for r in res):
        out.status = "conflict" if primary.status == "conflict" else out.status
    return out
