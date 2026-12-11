"""검색(R03)·단서 완화(R06)의 판정 규칙 — 순수 함수.

- resolve_period: ‘지난달’ = 사용자 시간대의 이전 달 1일 이상 ~ 이번 달 1일 미만(반열린 구간)
- parse_query: 질의를 텍스트·기간·채널·색·유형 조건으로 분해(수정 가능한 칩)
- plan_relaxations: 1개 완화 → 없으면 2개 조합, 서로 다른 문서 수로 센다
- rrf: 정확·의미 후보 순위 융합
"""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

from inkwell.shared.kernel import compact

SEOUL = ZoneInfo("Asia/Seoul")


# ───────────────────────── 기간 ─────────────────────────
@dataclass(frozen=True)
class Period:
    start: datetime  # 포함
    end: datetime  # 미포함
    basis: str = "captured"  # captured(저장일) / issued(발행일) / effective(적용일)
    label: str = ""
    expr: str = ""

    def contains(self, t: datetime | None) -> bool:
        return t is not None and self.start <= t < self.end

    def to_dict(self) -> dict[str, Any]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "basis": self.basis, "label": self.label, "expr": self.expr}


def _month_start(y: int, m: int, tz: ZoneInfo) -> datetime:
    while m <= 0:
        m += 12
        y -= 1
    while m > 12:
        m -= 12
        y += 1
    return datetime(y, m, 1, tzinfo=tz)


def resolve_period(expr: str, now: datetime, tz: ZoneInfo = SEOUL, basis: str = "captured") -> Period | None:
    """상대·절대 기간 표현을 반열린 구간으로. 모르는 표현이면 None."""
    loc = now.astimezone(tz)
    today = datetime(loc.year, loc.month, loc.day, tzinfo=tz)
    e = expr.replace(" ", "")
    if e in ("지난달", "저번달", "전달"):
        s = _month_start(loc.year, loc.month - 1, tz)
        return Period(s, _month_start(loc.year, loc.month, tz), basis, f"{s:%Y-%m}", expr)
    if e in ("이번달", "이달"):
        s = _month_start(loc.year, loc.month, tz)
        return Period(s, _month_start(loc.year, loc.month + 1, tz), basis, f"{s:%Y-%m}", expr)
    if e in ("오늘",):
        return Period(today, today + timedelta(days=1), basis, f"{today:%Y-%m-%d}", expr)
    if e in ("어제",):
        return Period(today - timedelta(days=1), today, basis, f"{today - timedelta(days=1):%Y-%m-%d}", expr)
    if e in ("지난주", "저번주"):
        monday = today - timedelta(days=today.weekday())
        return Period(monday - timedelta(days=7), monday, basis, "지난주", expr)
    if e in ("이번주",):
        monday = today - timedelta(days=today.weekday())
        return Period(monday, monday + timedelta(days=7), basis, "이번 주", expr)
    if e in ("올해", "금년"):
        return Period(datetime(loc.year, 1, 1, tzinfo=tz), datetime(loc.year + 1, 1, 1, tzinfo=tz), basis, str(loc.year), expr)
    if e in ("작년", "지난해"):
        return Period(datetime(loc.year - 1, 1, 1, tzinfo=tz), datetime(loc.year, 1, 1, tzinfo=tz), basis, str(loc.year - 1), expr)
    m = re.fullmatch(r"지난(\d+)일", e)
    if m:  # 질의 시점 기준
        return Period(now - timedelta(days=int(m.group(1))), now + timedelta(seconds=1), basis, f"지난 {m.group(1)}일", expr)
    m = re.fullmatch(r"지난(\d+)(?:개월|달)", e)
    if m:
        s = _month_start(loc.year, loc.month - int(m.group(1)), tz)
        return Period(s, _month_start(loc.year, loc.month, tz), basis, f"지난 {m.group(1)}개월", expr)
    m = re.fullmatch(r"(?:(\d{4})년)?(\d{1,2})월", e)
    if m:
        mo = int(m.group(2))
        y = int(m.group(1)) if m.group(1) else (loc.year if mo <= loc.month else loc.year - 1)
        s = _month_start(y, mo, tz)
        return Period(s, _month_start(y, mo + 1, tz), basis, f"{y}-{mo:02d}", expr)
    return None


def widen_period(p: Period, months: int = 1) -> Period:
    """완화: 기간을 시작 쪽으로 넓힌다(예: 지난달 → 최근 2개월)."""
    s = p.start
    return replace(p, start=_month_start(s.year, s.month - months, s.tzinfo), label=f"{p.label} 포함 {months + 1}개월")  # type: ignore[arg-type]


# ───────────────────────── 질의 분해 ─────────────────────────
CHANNELS = {
    "카톡": "kakao", "카카오톡": "kakao", "단톡": "kakao", "브라우저": "browser", "웹": "browser", "메일": "email",
    "이메일": "email", "드롭": "drop", "업로드": "drop", "클립보드": "clipboard", "붙여넣기": "clipboard", "촬영": "camera", "카메라": "camera",
}
CHANNEL_LABEL = {"kakao": "카톡", "browser": "브라우저", "email": "메일", "drop": "파일 넣기", "clipboard": "붙여넣기", "camera": "카메라", "url": "링크", "text": "메모"}
TYPES = {
    "pdf": "pdf", "피디에프": "pdf", "엑셀": "sheet", "xlsx": "sheet", "스프레드시트": "sheet", "표": "sheet", "csv": "sheet",
    "이미지": "image", "사진": "image", "캡처": "image", "스크린샷": "image", "슬라이드": "slide", "ppt": "slide", "pptx": "slide",
    "발표자료": "slide", "워드": "doc", "docx": "doc", "한글": "doc", "hwp": "doc", "메모": "memo", "링크": "url", "기사": "url",
    "코드": "code", "영상": "video", "유튜브": "video",
}
FORMAT_WORDS = {"pdf", "피디에프", "엑셀", "xlsx", "csv", "스프레드시트", "ppt", "pptx", "발표자료", "워드", "docx", "한글", "hwp", "유튜브"}
COLORS = {
    "분홍": "pink", "핑크": "pink", "빨간": "red", "빨강": "red", "주황": "orange", "노란": "yellow", "노랑": "yellow",
    "초록": "green", "녹색": "green", "파란": "blue", "파랑": "blue", "하늘": "blue", "보라": "purple", "검은": "black",
    "검정": "black", "흰": "white", "하얀": "white", "회색": "gray",
}
COLOR_LABEL = {"pink": "분홍색", "red": "빨간색", "orange": "주황색", "yellow": "노란색", "green": "초록색", "blue": "파란색", "purple": "보라색", "black": "검은색", "white": "흰색", "gray": "회색"}
TYPE_LABEL = {"pdf": "PDF", "sheet": "표", "image": "이미지", "slide": "슬라이드", "doc": "문서", "memo": "메모", "url": "링크", "code": "코드", "video": "영상"}

_STOP = {
    "찾아줘", "찾아", "보여줘", "알려줘", "있던", "있는", "했던", "본", "받은", "저장한", "저장했던", "넣은", "올린", "것", "거", "그",
    "자료", "파일", "에서", "에서본", "좀", "줘", "언제야", "얼마야", "뭐야", "어디", "에", "의", "을", "를", "이", "가", "은", "는", "만",
    "것만", "중", "모아줘", "모아", "관련", "내가",
}
_PERIOD_PAT = re.compile(r"(지난\s?\d+\s?(?:일|개월|달)|지난\s?달|저번\s?달|이번\s?달|지난\s?주|저번\s?주|이번\s?주|오늘|어제|올해|작년|지난해|(?:\d{4}년\s?)?\d{1,2}월)(?:에)?")


@dataclass(frozen=True)
class Condition:
    """수정 가능한 칩 하나. kind: text / period / channel / type / color / recency."""

    kind: str
    value: Any
    label: str
    relaxable: bool = True

    def key(self) -> str:
        return f"{self.kind}:{self.label}"


@dataclass(frozen=True)
class ParsedQuery:
    raw: str
    terms: tuple[str, ...]
    conditions: tuple[Condition, ...]
    question: bool = False

    def text_terms(self) -> list[str]:
        return [c.value for c in self.conditions if c.kind == "text"]


def _strip_particle(w: str) -> str:
    for suf in ("에서", "으로", "에게", "까지", "부터", "이랑", "하고", "에는", "에", "을", "를", "은", "는", "이", "가", "의", "도", "만", "로"):
        if len(w) > len(suf) + 1 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def parse_query(raw: str, now: datetime, tz: ZoneInfo = SEOUL, explicit: dict[str, Any] | None = None) -> ParsedQuery:
    """질의를 조건 칩으로 분해. explicit은 사용자가 칩으로 고친 값(우선)."""
    conds: list[Condition] = []
    text = raw.strip()
    question = bool(re.search(r"(언제|얼마|몇|무엇|뭐야|어디|누구|\?)", text))
    basis = "issued" if re.search(r"(발행|게시|공지된|작성된)", text) else "captured"
    m = _PERIOD_PAT.search(text)
    if m:
        p = resolve_period(m.group(1), now, tz, basis)
        if p:
            conds.append(Condition("period", p, f"{'저장' if basis == 'captured' else '발행'} {m.group(1).strip()} ({p.label})"))
            text = text.replace(m.group(0), " ")
    if re.search(r"지난번|저번에|최근에", text):
        conds.append(Condition("recency", True, "최근 저장 우선"))
        text = re.sub(r"지난번|저번에|최근에", " ", text)
    words = re.split(r"\s+", text)
    terms: list[str] = []
    for w0 in words:
        w = re.sub(r"[?!.,·]", "", w0)
        if not w:
            continue
        base = _strip_particle(w)
        hit = False
        for k, v in CHANNELS.items():
            if base == k or base == k + "으로" or w.startswith(k + "에서") or w.startswith(k + "으로") or base.startswith(k) and len(base) <= len(k) + 2:
                conds.append(Condition("channel", v, f"채널 {CHANNEL_LABEL.get(v, v)}"))
                hit = True
                break
        if hit:
            continue
        for k, v in COLORS.items():
            if base.startswith(k) and len(base) <= len(k) + 2:
                conds.append(Condition("color", v, COLOR_LABEL[v]))
                hit = True
                break
        if hit:
            continue
        lw = base.lower()
        # 형식 이름(PDF·엑셀·HWP…)은 유형 조건. ‘이미지·사진·표·메모·링크’ 같은 일반 명사는 본문에도 흔하므로
        # ‘이미지만’, ‘사진 파일’처럼 범위를 말할 때만 조건으로 쓰고, 아니면 검색어로 둔다.
        only = w.endswith("만") or w.endswith("파일") or w.endswith("로")
        stem = re.sub(r"(만|파일|로)$", "", lw)
        if stem in TYPES and (stem in FORMAT_WORDS or only):
            conds.append(Condition("type", TYPES[stem], f"유형 {TYPE_LABEL[TYPES[stem]]}"))
            continue
        if base in _STOP or w in _STOP or len(compact(base)) == 0:
            continue
        if base.endswith("줘") or base in ("본", "봤던"):
            continue
        terms.append(base)
    for t in terms:
        conds.append(Condition("text", t, t, relaxable=len(terms) > 1))
    if explicit:
        conds = [c for c in conds if c.kind not in explicit.get("remove_kinds", [])]
    return ParsedQuery(raw, tuple(terms), tuple(conds), question)


# ───────────────────────── 단서 완화 ─────────────────────────
@dataclass(frozen=True)
class Relaxation:
    changes: tuple[str, ...]  # 사람이 읽는 변경 목록
    conditions: tuple[Condition, ...]  # 완화 후 조건
    document_ids: tuple[str, ...]

    @property
    def count(self) -> int:
        return len(self.document_ids)


def _relax_options(c: Condition) -> list[tuple[str, Condition | None]]:
    """조건 하나를 완화하는 방법들. (설명, 바뀐 조건 또는 제거=None)."""
    if not c.relaxable:
        return []
    if c.kind == "period":
        w = widen_period(c.value, 1)
        return [(f"기간 2개월로 확대", Condition("period", w, f"저장 {w.label}" if w.basis == "captured" else f"발행 {w.label}")), ("기간 조건 해제", None)]
    if c.kind == "channel":
        return [("채널 제한 해제", None)]
    if c.kind == "color":
        return [("색 조건 해제", None)]
    if c.kind == "type":
        return [("유형 조건 해제", None)]
    if c.kind == "text":
        return [(f"‘{c.label}’ 빼고 찾기", None)]
    return []


def plan_relaxations(conditions: Iterable[Condition], count: Callable[[tuple[Condition, ...]], Iterable[str]], max_combo: int = 2) -> list[Relaxation]:
    """결과 0건일 때 단서를 하나씩 완화해 실제로 실행한다. 1개로 없으면 최대 2개 조합.

    count는 조건 묶음을 실제로 검색해 document_id 목록을 돌려주는 함수(유스케이스가 주입).
    같은 문서 집합을 내는 안은 한 번만 남기고, 0건인 안은 버린다.
    """
    conds = list(conditions)
    idx = [i for i, c in enumerate(conds) if _relax_options(c)]
    results: list[Relaxation] = []
    seen: set[tuple[str, ...]] = set()
    for size in range(1, max_combo + 1):
        for combo in itertools.combinations(idx, size):
            for picks in itertools.product(*[_relax_options(conds[i]) for i in combo]):
                new = list(conds)
                changes: list[str] = []
                for i, (desc, rep) in zip(combo, picks):
                    new[i] = rep  # type: ignore[call-overload]
                    changes.append(desc)
                nc = tuple(c for c in new if c is not None)
                if not any(c.kind == "text" for c in nc) and any(c.kind == "text" for c in conds):
                    continue  # 검색어를 전부 지우는 완화는 하지 않음
                ids = tuple(sorted(set(count(nc))))
                if ids and ids not in seen:
                    seen.add(ids)
                    results.append(Relaxation(tuple(changes), nc, ids))
        if results:
            break
    results.sort(key=lambda r: (len(r.changes), -r.count))
    return results


# ───────────────────────── 순위 융합 ─────────────────────────
def rrf(*rankings: Iterable[str], k: int = 60) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion. 각 순위 목록 최대 50개를 합친다."""
    score: dict[str, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(list(ranking)[:50]):
            score[key] = score.get(key, 0.0) + 1.0 / (k + rank + 1)
    return sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))


def term_variants(term: str, aliases: dict[str, list[str]] | None = None) -> list[str]:
    """띄어쓰기·한영 별칭 변형. aliases: 정규명→별칭(기술 표기 등)."""
    out = [compact(term)]
    if aliases:
        for k, vs in aliases.items():
            if compact(term) in [compact(k)] + [compact(v) for v in vs]:
                out += [compact(k)] + [compact(v) for v in vs]
    return list(dict.fromkeys(x for x in out if x))
