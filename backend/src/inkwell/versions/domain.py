"""중복·버전·유사 자료(R04) — 순수 함수.

judge_version: R04 표의 순서(1 동일 실물 → 2 명시적 수정본 → 3 후보 → 4 독립). 제목·벡터 유사도만으로 병합 금지.
compare_tables: 시트·항목 키·단위로 행을 맞춘 뒤 추가/삭제/변경. 행 삽입·정렬은 금액 변경이 아니다.
normalize_url: 알려진 추적 매개변수만 제거.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from inkwell.shared.kernel import compact

_TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id", "fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "spm", "ref_src", "si"}


def normalize_url(url: str) -> str:
    """추적 매개변수만 제거한다. 문서를 식별하는 쿼리·Google 파일 ID는 보존."""
    parts = urlsplit(url.strip())
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in _TRACKING]
    host = parts.netloc.lower()
    path = parts.path or "/"
    return urlunsplit((parts.scheme.lower(), host, path, urlencode(q), ""))


@dataclass(frozen=True)
class Identity:
    """문서 신원 단서: 업체·문서번호·대상·시기·출처 ID."""

    sha256: str
    source_id: str | None = None  # 같은 자료를 지칭하는 안정적인 소스 ID(정규화 URL, 드라이브 파일 ID)
    vendor: str | None = None
    doc_number: str | None = None
    subject: str | None = None
    period: str | None = None
    text_hash: str | None = None


@dataclass(frozen=True)
class VersionJudgement:
    verdict: str  # same / revision / candidate / independent
    reason: str
    clues: tuple[str, ...] = ()


def judge_version(new: Identity, old: Identity, user_says_revision: bool = False, rejected_before: bool = False) -> VersionJudgement:
    if new.sha256 == old.sha256 or (new.source_id and new.source_id == old.source_id and new.text_hash and new.text_hash == old.text_hash):
        return VersionJudgement("same", "같은 실물(바이트 해시 또는 동일 소스의 동일 본문)")
    if user_says_revision:
        return VersionJudgement("revision", "사용자가 ‘수정본 추가’를 선택")
    if new.source_id and old.source_id and new.source_id == old.source_id:
        return VersionJudgement("revision", "같은 소스 ID에서 본문 변경 확인")
    if new.vendor and old.vendor and compact(new.vendor) != compact(old.vendor):
        return VersionJudgement("independent", "업체가 달라 독립 자료")
    if new.doc_number and old.doc_number and new.doc_number != old.doc_number:
        return VersionJudgement("independent", "문서번호가 달라 독립 자료")
    clues = []
    if new.vendor and old.vendor and compact(new.vendor) == compact(old.vendor):
        clues.append(f"업체 {new.vendor}")
    if new.doc_number and new.doc_number == old.doc_number:
        clues.append(f"문서번호 {new.doc_number}")
    if new.subject and old.subject and compact(new.subject) == compact(old.subject):
        clues.append(f"대상 {new.subject}")
    if new.period and new.period == old.period:
        clues.append(f"시기 {new.period}")
    if len(clues) >= 2 and not rejected_before:
        return VersionJudgement("candidate", "식별 단서가 맞지만 확정할 수 없어 수정본 후보", tuple(clues))
    return VersionJudgement("independent", "동일성을 입증할 수 없음", tuple(clues))


# ───────────────────────── 표 비교 ─────────────────────────
@dataclass(frozen=True)
class Row:
    sheet: str
    item: str
    spec: str
    unit: str
    values: dict[str, str]  # 열 이름 → 표시값
    range: str  # A1 범위


@dataclass
class RowChange:
    kind: str  # added / removed / changed / same / ambiguous
    key: str
    left: Row | None
    right: Row | None
    deltas: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        def r(x: Row | None) -> dict | None:
            return None if x is None else {"sheet": x.sheet, "item": x.item, "values": x.values, "range": x.range}

        return {"kind": self.kind, "key": self.key, "left": r(self.left), "right": r(self.right), "deltas": self.deltas}


def _num(s: str) -> Decimal | None:
    t = re.sub(r"[^\d.\-]", "", s or "")
    if not t or t in ("-", "."):
        return None
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def pair_tables(left: Iterable[str], right: Iterable[str]) -> dict[str, str]:
    """버전 사이 표의 동일성(QA-02): 오른쪽 표 이름 → 비교할 왼쪽 표 이름. 표시 이름(CSV는 파일명)과 분리한다.
    같은 이름끼리 먼저 맞추고, 양쪽 모두 표가 하나뿐이면(CSV·단일 시트) 이름이 달라도 같은 표로 본다.
    시트가 여러 개인 엑셀은 이름이 같은 시트만 맞춘다(다른 시트를 합치지 않음)."""
    ls, rs = list(dict.fromkeys(left)), list(dict.fromkeys(right))
    out = {r: r for r in rs if r in ls}
    if len(ls) == 1 and len(rs) == 1 and rs[0] not in out:
        out[rs[0]] = ls[0]
    return out


def compare_tables(left: Iterable[Row], right: Iterable[Row]) -> list[RowChange]:
    """항목 키(+규격·단위 보조 키)로 행을 맞춘다. 키가 모호하면 ambiguous로 양쪽 후보를 표시."""
    left, right = list(left), list(right)
    pair = pair_tables([r.sheet for r in left], [r.sheet for r in right])

    def index(rows: Iterable[Row], key_of: Any = lambda s: s) -> dict[str, list[Row]]:
        d: dict[str, list[Row]] = {}
        for r in rows:
            d.setdefault(f"{key_of(r.sheet)}|{compact(r.item)}", []).append(r)
        return d

    L, R = index(left), index(right, lambda s: pair.get(s, "→" + s))
    out: list[RowChange] = []
    for key in list(dict.fromkeys(list(L) + list(R))):
        ls, rs = L.get(key, []), R.get(key, [])
        if len(ls) > 1 or len(rs) > 1:
            # 보조 키(규격·단위)로 다시 맞춘다
            sub_l = {f"{compact(r.spec)}|{compact(r.unit)}": r for r in ls}
            sub_r = {f"{compact(r.spec)}|{compact(r.unit)}": r for r in rs}
            if len(sub_l) == len(ls) and len(sub_r) == len(rs):
                for sk in dict.fromkeys(list(sub_l) + list(sub_r)):
                    out.append(_diff_rows(key + "|" + sk, sub_l.get(sk), sub_r.get(sk)))
            else:
                out.append(RowChange("ambiguous", key, ls[0] if ls else None, rs[0] if rs else None))
            continue
        out.append(_diff_rows(key, ls[0] if ls else None, rs[0] if rs else None))
    return out


def _diff_rows(key: str, l: Row | None, r: Row | None) -> RowChange:
    if l is None:
        return RowChange("added", key, None, r)
    if r is None:
        return RowChange("removed", key, l, None)
    deltas: dict[str, dict[str, Any]] = {}
    for col in dict.fromkeys(list(l.values) + list(r.values)):
        lv, rv = l.values.get(col, ""), r.values.get(col, "")
        if compact(lv) == compact(rv):
            continue
        d: dict[str, Any] = {"before": lv, "after": rv}
        delta = num_delta(str(col), lv, rv)
        if delta:
            d["delta"] = delta
        deltas[col] = d
    return RowChange("changed" if deltas else "same", key, l, r, deltas)


def compare_paragraphs(left: list[str], right: list[str]) -> list[dict[str, Any]]:
    """제목/문단 단위 비교(difflib). 추가·삭제·변경 문단과 양쪽 위치(1부터)를 돌려준다."""
    sm = difflib.SequenceMatcher(a=[compact(x) for x in left], b=[compact(x) for x in right], autojunk=False)
    out: list[dict[str, Any]] = []
    for op, a0, a1, b0, b1 in sm.get_opcodes():
        if op == "equal":
            continue
        out.append({"kind": {"replace": "changed", "delete": "removed", "insert": "added"}[op],
                    "left": [{"para": i + 1, "text": left[i]} for i in range(a0, a1)],
                    "right": [{"para": j + 1, "text": right[j]} for j in range(b0, b1)]})
    return out


# ───────────────────────── 수정본 단서(2026-12-08) ─────────────────────────
# 업체명이 없는 일반 문서·발표자료·표도 같은 규칙으로 본다. 결정은 늘 사용자가 한다(후보만 제안, 자동 병합 없음).
_MARK = re.compile(r"(?i)(?:[\s_\-.]*(?:v|ver|rev)\.?\s*\d+(?:\.\d+)*|[\s_\-.]*(?:최종|수정본|수정|final|draft|초안|copy|사본)\d*|\s*\(\d+\)|[\s_\-.]+\d{6,8}|[\s_\-.]+\d{1,2})$")


def version_mark(name: str | None) -> tuple[str, str]:
    """파일 이름 → (기본 이름, 끝에 붙은 버전 표기). ‘졸업계획_v2.txt’ → (‘졸업계획’, ‘v2’).
    맥 파일명은 한글이 풀어쓴 자모(NFD)로 올 수 있어, 표기를 찾기 전에 NFC로 맞춘다(‘수정본’이 자모로 쪼개져 놓치던 문제)."""
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", unicodedata.normalize("NFC", (name or "").strip()))
    marks = []
    while True:
        m = _MARK.search(stem)
        if not m or m.start() == 0:
            break
        marks.insert(0, m.group(0).strip(" _-."))
        stem = stem[: m.start()]
    return compact(stem.lower()), " ".join(marks)


def text_similarity(a: str, b: str) -> float:
    """본문 글자 3-gram 겹침(Jaccard). 띄어쓰기·쉼표 차이는 흡수."""
    def grams(t: str) -> set[str]:
        c = compact(t)[:40000]
        return {c[i:i + 3] for i in range(max(0, len(c) - 2))}
    ga, gb = grams(a), grams(b)
    return len(ga & gb) / len(ga | gb) if ga and gb else 0.0


@dataclass(frozen=True)
class RevisionClues:
    candidate: bool
    clues: tuple[str, ...]
    similarity: float


def one_char_apart(a: str, b: str) -> tuple[str, str] | None:
    """두 이름이 한 글자만 다르면(바뀜·빠짐·더함) 그 글자 쌍. 아니면 None."""
    if a == b or abs(len(a) - len(b)) > 1:
        return None
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    if len(a) == len(b):
        return (a[i], b[i]) if a[i + 1:] == b[i + 1:] else None
    longer, shorter = (a, b) if len(a) > len(b) else (b, a)
    return (longer[i], "") if longer[i + 1:] == shorter[i:] else None


def revision_clues(new_name: str | None, old_name: str | None, new_text: str, old_text: str) -> RevisionClues:
    """일반 업로드의 수정본 후보 판단. 이름이 같아도 본문이 다르면 후보가 아니다(파일명만 비슷한 다른 문서는 묶지 않음).
    - 기본 이름 같음 + 본문 35% 이상, 또는 본문 70% 이상(기존 규칙 그대로)
    - 2026-12-09: 한글 기본 이름이 한 글자만 다르고(오타) 한쪽에 버전 표기(수정본·v2 등)가 있으며 본문 35% 이상이면 후보.
      세 단서가 모두 있어야 한다(이름만 비슷하거나 표기만 있는 다른 보고서는 올리지 않음). 결정은 늘 사용자."""
    (bn, mn), (bo, mo) = version_mark(new_name), version_mark(old_name)
    sim = text_similarity(new_text, old_text)
    same_base = bool(bn) and bn == bo
    typo = None if same_base else one_char_apart(bn, bo)
    typo_ok = bool(typo) and min(len(bn), len(bo)) >= 4 and bool(re.search(r"[가-힣]", bn + bo)) and bool(mn or mo)
    clues = []
    if same_base:
        clues.append(f"기본 파일명 같음 ‘{bn}’")
    elif typo_ok and typo:
        clues.append(f"파일명 한 글자 차이 ‘{typo[1] or '∅'}’ → ‘{typo[0] or '∅'}’(오타 가능)")
    if (same_base or typo_ok) and (mn or mo):
        clues.append(f"버전 표기 {mo or '없음'} → {mn or '없음'}")
    clues.append(f"본문 {round(sim * 100)}% 겹침")
    return RevisionClues(((same_base or typo_ok) and sim >= 0.35) or sim >= 0.7, tuple(clues), sim)


# ───────────────────────── 변경점 요약 ─────────────────────────
def _inline(a: str, b: str, limit: int = 3) -> list[str]:
    """두 문장의 달라진 낱말을 ‘발표일 5월 10일 → 5월 17일’처럼 앞 낱말과 함께 보여준다."""
    ta, tb = a.split(), b.split()
    ops = [o for o in difflib.SequenceMatcher(a=ta, b=tb, autojunk=False).get_opcodes() if o[0] != "equal"]
    if not ops or len(ops) > limit:
        return [f"‘{a[:60]}’ → ‘{b[:60]}’"]
    out = []
    for op, i1, i2, j1, j2 in ops:
        ctx = ta[max(0, i1 - 2):i1]
        before, after = ta[i1:i2], tb[j1:j2]
        # 숫자 단위가 이어지면(5월 10일) 앞 낱말을 바뀐 값에 함께 넣어 읽기 쉽게
        if ctx and re.search(r"\d", ctx[-1]) and re.search(r"\d", " ".join(before + after)):
            before, after, ctx = [ctx[-1]] + before, [ctx[-1]] + after, ctx[:-1]
        lead = " ".join(ctx)
        if op == "insert":
            out.append(f"{lead + ' 뒤에 ' if lead else ''}‘{' '.join(after)}’ 추가")
        elif op == "delete":
            out.append(f"{lead + ' ' if lead else ''}‘{' '.join(before)}’ 삭제")
        else:
            out.append(f"{lead + ' ' if lead else ''}{' '.join(before)} → {' '.join(after)}")
    return out


def _units(segs: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """비교 단위: 슬라이드·쪽은 한 장씩 묶고, 나머지는 구간 하나씩."""
    kinds = {s["locator"].get("kind") for s in segs}
    key = "slide" if "slide" in kinds else ("page" if "page" in kinds else None)
    if key is None:
        return "para", [{"no": i + 1, "text": s["text"], "id": s["id"], "label": s.get("label") or f"문단 {i + 1}"} for i, s in enumerate(segs)]
    by: dict[int, dict[str, Any]] = {}
    for s in segs:
        n = int(s["locator"].get(key) or 0)
        u = by.setdefault(n, {"no": n, "text": "", "id": s["id"], "label": f"{n}번 슬라이드" if key == "slide" else f"p.{n}"})
        u["text"] = (u["text"] + "\n" + s["text"]).strip()
    return key, [by[k] for k in sorted(by)]


def summarize_changes(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """무엇이 달라졌는지 먼저: ‘발표일 5월 10일 → 5월 17일’, ‘8번 슬라이드 추가 · 결과표’, ‘시트 견적 3행 단가 350,000 → 420,000’.
    입력 구간: {id, text, locator(dict), cells, label}. 출력 항목마다 양쪽 위치(구간 id·표시)를 붙여 원문을 열 수 있게 한다."""
    if any(s["locator"].get("kind") == "sheet" for s in left + right):
        return _sheet_changes(left, right)
    kind, lu = _units(left)
    _, ru = _units(right)
    side = lambda u: {"segment_id": u["id"], "label": u["label"]}  # noqa: E731
    first = lambda u: u["text"].strip().splitlines()[0][:50] if u["text"].strip() else ""  # noqa: E731
    pairs, ambiguous = match_units([u["text"] for u in lu], [u["text"] for u in ru])
    moved = moved_pairs(pairs)
    out: list[dict[str, Any]] = []
    for i, j, exact in pairs:
        note = "같은 문장이 여러 번 있어 대응이 불확실해요" if (i, j) in ambiguous else None
        if exact and (i, j) not in moved:
            continue
        mv = (i, j) in moved
        if exact:  # 위치만 바뀜
            it = {"kind": "moved", "text": f"이동 · ‘{first(ru[j])}’ ({lu[i]['label']} → {ru[j]['label']})", "left": side(lu[i]), "right": side(ru[j]), "_r": j}
            if note:
                it["ambiguous"] = note
            out.append(it)
            continue
        for t in _inline(" ".join(lu[i]["text"].split()), " ".join(ru[j]["text"].split())):
            it = {"kind": "changed", "text": (f"{ru[j]['label']}: " if kind != "para" else "") + t, "left": side(lu[i]), "right": side(ru[j]), "_r": j}
            if mv:  # 이동하면서 내용도 바뀜: 두 사실을 함께
                it["moved"] = True
                it["text"] = f"이동하며 수정 ({lu[i]['label']} → {ru[j]['label']}) · {t}"
            if note:
                it["ambiguous"] = note
            out.append(it)
    lp, rp = {i for i, _, _ in pairs}, {j for _, j, _ in pairs}
    for j, u in enumerate(ru):
        if j not in rp:
            what = f"{u['label']}에 ‘{first(u)}’ 추가" if kind == "slide" else f"{u['label']} 추가 · ‘{first(u)}’"
            out.append({"kind": "added", "text": what, "left": None, "right": side(u), "_r": j})
    rem = [{"kind": "removed", "text": f"{u['label']} 삭제 · ‘{first(u)}’", "left": side(u), "right": None, "_r": -1, "_l": i}
           for i, u in enumerate(lu) if i not in lp]
    out.sort(key=lambda x: x["_r"])
    out += sorted(rem, key=lambda x: x["_l"])
    for x in out:
        x.pop("_r", None)
        x.pop("_l", None)
    return out


def match_units(left: list[str], right: list[str], min_ratio: float = 0.55) -> tuple[list[tuple[int, int, bool]], set[tuple[int, int]]]:
    """순서와 무관하게 대응 찾기: 1) 글자가 같은 문단(띄어쓰기 무시) 2) 남은 것끼리 가장 비슷한 문단(비율 min_ratio 이상).
    반환: (왼쪽 번호, 오른쪽 번호, 글자 같음) 목록과, 같은 글이 여러 번 있어 대응이 불확실한 쌍."""
    lc, rc = [compact(x) for x in left], [compact(x) for x in right]
    pairs: list[tuple[int, int, bool]] = []
    used_r: set[int] = set()
    amb: set[tuple[int, int]] = set()
    for i, t in enumerate(lc):
        if not t:
            continue
        cand = [j for j, u in enumerate(rc) if u == t and j not in used_r]
        if cand:
            j = cand[0]
            pairs.append((i, j, True))
            used_r.add(j)
            if lc.count(t) > 1 or rc.count(t) > 1:
                amb.add((i, j))
    used_l = {i for i, _, _ in pairs}
    scored = []
    for i, t in enumerate(lc):
        if i in used_l or len(t) < 2:
            continue
        for j, u in enumerate(rc):
            if j in used_r or len(u) < 2:
                continue
            r = difflib.SequenceMatcher(a=t, b=u, autojunk=False).ratio()
            if r >= min_ratio:
                scored.append((-r, abs(i - j), i, j))
    for _, _, i, j in sorted(scored):  # 가장 비슷한 쌍부터(같으면 가까운 위치)
        if i in used_l or j in used_r:
            continue
        pairs.append((i, j, False))
        used_l.add(i)
        used_r.add(j)
    return sorted(pairs), amb


def moved_pairs(pairs: list[tuple[int, int, bool]]) -> set[tuple[int, int]]:
    """순서를 지킨 가장 긴 쌍 줄(LIS)에 들지 못한 쌍 = 이동. 왼쪽 순서대로 오른쪽 번호의 최장 증가 부분열."""
    seq = [j for _, j, _ in pairs]
    import bisect
    tails: list[int] = []
    idx: list[int] = []
    prev = [-1] * len(seq)
    for k, v in enumerate(seq):
        p = bisect.bisect_left(tails, v)
        if p == len(tails):
            tails.append(v)
            idx.append(k)
        else:
            tails[p] = v
            idx[p] = k
        prev[k] = idx[p - 1] if p else -1
    keep, k = set(), idx[-1] if idx else -1
    while k != -1:
        keep.add(k)
        k = prev[k]
    return {(pairs[k][0], pairs[k][1]) for k in range(len(pairs)) if k not in keep}


KEY_HEAD = re.compile(r"(?i)(코드|code|sku|품번|모델\s*번호|part\s*no|^id$|_id$)")
PURE_NUM = re.compile(r"^\s*[-+]?[\d,]+(?:\.\d+)?\s*(?:원|개|%|₩)?\s*$")


def num_delta(header: str, a: str, b: str) -> str:
    """증감은 수치로 해석할 열(양쪽이 순수한 숫자, 식별 열 아님)에만. ‘OLD-21’ 같은 코드·문자열 속 숫자에는 붙이지 않는다."""
    if KEY_HEAD.search(header or "") or not (PURE_NUM.match(a or "") and PURE_NUM.match(b or "")):
        return ""
    ln, rn = _num(a), _num(b)
    if ln is None or rn is None:
        return ""
    return f"{'+' if rn - ln >= 0 else ''}{rn - ln:,}"


def _key_col(lr: list[dict[str, Any]], rr: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    """양쪽에 같은 식별 열(품목코드·SKU 등)이 있으면 그 열 이름. 값이 비었거나 한쪽에서 겹치면 (열, 모호 사유)."""
    lr, rr = [x for x in lr if x["cl"]], [x for x in rr if x["cl"]]  # 머리글 행(셀 정보 없음)은 빼고
    heads = lambda rows: [c.get("header") for c in (rows[0]["cl"] if rows else []) if c.get("header")]
    common = [h for h in heads(lr) if h in heads(rr) and KEY_HEAD.search(h)]
    if not common:
        return None, None
    h = common[0]
    for rows in (lr, rr):
        vals = [compact(str(next((c.get("display", "") for c in x["cl"] if c.get("header") == h), ""))) for x in rows]
        dup = sorted({v for v in vals if vals.count(v) > 1 or not v})
        if dup:
            return h, f"‘{h}’ 값이 비었거나 겹쳐요({', '.join(d or '빈 칸' for d in dup)[:40]}) · 행 순서로 맞췄어요"
    return h, None


def _sheet_changes(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """표: 시트마다 행을 맞춘 뒤 같은 열 제목의 값이 바뀐 셀을 보여준다.
    품목코드·SKU 같은 식별 열이 양쪽에 있고 값이 고유하면 행 위치보다 식별값으로 맞춘다(다른 코드 = 삭제+추가).
    식별 열이 없거나 모호하면 내용 순서로 맞추고, 이름이 다른 행을 짝지었으면 그 근거를 함께 보여준다."""
    def rows(segs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        d: dict[str, list[dict[str, Any]]] = {}
        for s in segs:
            cells = (s.get("cells") or {}).get("cells") or []
            label = next((c["display"] for c in cells if c.get("display") and not PURE_NUM.match(str(c["display"]))), "")
            d.setdefault(s["locator"].get("sheet") or "", []).append({**s, "cl": cells, "name": label})
        return d
    L, R0 = rows(left), rows(right)
    pair = pair_tables(L, R0)  # 표시는 새 버전의 표 이름, 비교는 짝지은 표끼리
    R = {pair.get(k, "→" + k): v for k, v in R0.items()}
    shown = {pair.get(k, "→" + k): k for k in R0}
    out: list[dict[str, Any]] = []
    side = lambda s: {"segment_id": s["id"], "label": s.get("label") or s["locator"].get("range", "")}

    def cell(s: dict[str, Any], c: dict[str, Any]) -> dict[str, Any]:
        """바뀐 셀 하나의 원문 위치: ‘견적!C2’."""
        row = (s.get("cells") or {}).get("row")
        if not (c.get("col") and row):
            return side(s)
        return {"segment_id": s["id"], "label": f"{s['locator'].get('sheet') or ''}!{c['col']}{row}", "cell": f"{c['col']}{row}"}

    def cells_changed(sheet: str, a: dict[str, Any], b: dict[str, Any], note: str | None) -> None:
        bc = {c.get("header") or c.get("col"): c for c in b["cl"]}
        for c in a["cl"]:
            k = c.get("header") or c.get("col")
            d = bc.get(k)
            if d is not None and compact(str(c.get("display", ""))) != compact(str(d.get("display", ""))):
                delta = num_delta(str(k), str(c.get("display", "")), str(d.get("display", "")))
                it = {"kind": "changed", "text": f"시트 ‘{sheet}’ {b['name'] or b['locator'].get('range', '')} · {k} {c.get('display')} → {d.get('display')}{f' ({delta})' if delta else ''}",
                      "left": cell(a, c), "right": cell(b, d)}
                if note:
                    it["ambiguous"] = note
                out.append(it)

    removed = lambda sheet, x: out.append({"kind": "removed", "text": f"시트 ‘{sheet}’ 행 삭제 · {x['text'][:60]}", "left": side(x), "right": None})
    added = lambda sheet, x: out.append({"kind": "added", "text": f"시트 ‘{sheet}’ 행 추가 · {x['text'][:60]}", "left": None, "right": side(x)})
    for key in dict.fromkeys(list(L) + list(R)):
        lr, rr = L.get(key, []), R.get(key, [])
        sheet = shown.get(key, key)
        kc, why = _key_col(lr, rr)
        if kc and not why:  # 식별값으로 맞춤
            kv = lambda x: compact(str(next((c.get("display", "") for c in x["cl"] if c.get("header") == kc), "")))
            lh, rh = [x for x in lr if not x["cl"]], [x for x in rr if not x["cl"]]  # 머리글 행: 글자가 바뀌었을 때만
            if [compact(x["text"]) for x in lh] != [compact(x["text"]) for x in rh]:
                for x in lh:
                    removed(sheet, x)
                for x in rh:
                    added(sheet, x)
            lr, rr = [x for x in lr if x["cl"]], [x for x in rr if x["cl"]]
            rk = {kv(x): x for x in rr}
            lk = {kv(x) for x in lr}
            for x in lr:
                if kv(x) in rk:
                    cells_changed(sheet, x, rk[kv(x)], None)
                else:
                    removed(sheet, x)
            for x in rr:
                if kv(x) not in lk:
                    added(sheet, x)
            continue
        sm = difflib.SequenceMatcher(a=[compact(x["name"]) or compact(x["text"]) for x in lr], b=[compact(x["name"]) or compact(x["text"]) for x in rr], autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            pairs = list(zip(range(i1, i2), range(j1, j2))) if op in ("equal", "replace") else []
            for i, j in pairs:
                note = why if why else ("이름이 다른 행을 같은 자리라서 맞췄어요(식별 열 없음) · 다른 품목일 수 있어요" if op == "replace" else None)
                cells_changed(sheet, lr[i], rr[j], note)
            for i in range(i1 + len(pairs), i2):
                removed(sheet, lr[i])
            for j in range(j1 + len(pairs), j2):
                added(sheet, rr[j])
    return out
