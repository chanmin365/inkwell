"""긴 문서·긴 공고를 로컬 AI에 나눠 보내는 규칙(순수 함수).

예전에는 앞 120개 구간 × 500자, 공고는 앞 8,000자만 모델에 보냈다. 그러면 마지막 쪽의 금액이나 공고 하단의
지원 조건이 분석에서 빠진다. 이제는 전부를 호출 예산 크기의 묶음으로 나눠 보내고 결과를 합친다.
호출 수 상한을 넘는 아주 긴 문서는 앞부분과 **마지막 부분을 반드시 포함**하고, 빠진 범위를 coverage로 남겨 화면에 표시한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from inkwell.shared.kernel import normalize_name

SEG_PIECE = 1500  # 구간 하나가 이보다 길면 같은 segment_id로 나눠 보낸다(문장이 잘려 사라지지 않게)


@dataclass
class Chunk:
    items: list[dict[str, str]]  # [{"id": segment_id, "text": ...}]
    first: int  # 원래 구간 순번(0부터)
    last: int


@dataclass
class ChunkPlan:
    chunks: list[Chunk]
    total_segments: int
    total_chars: int
    skipped: list[tuple[int, int]] = field(default_factory=list)  # 빠진 구간 순번 범위(포함)

    def coverage(self) -> dict[str, Any]:
        done = sum(c.last - c.first + 1 for c in self.chunks)
        return {"ai_segments": done, "ai_total_segments": self.total_segments, "ai_calls": len(self.chunks),
                "ai_partial": bool(self.skipped), "ai_skipped": [{"from": a + 1, "to": b + 1} for a, b in self.skipped]}


def plan_chunks(segments: list[dict[str, str]], budget: int = 16000, max_calls: int = 24, tail_calls: int = 2) -> ChunkPlan:
    """구간을 순서대로 budget 글자 안에 채운다. 상한을 넘으면 앞쪽 (max_calls - tail_calls)개 + 마지막 tail_calls개."""
    pieces: list[tuple[int, dict[str, str]]] = []
    for i, s in enumerate(segments):
        t = s["text"]
        for k in range(0, max(1, len(t)), SEG_PIECE):
            pieces.append((i, {"id": s["id"], "text": t[k:k + SEG_PIECE]}))
    chunks: list[Chunk] = []
    cur: list[dict[str, str]] = []
    size, first = 0, 0
    for i, p in pieces:
        if cur and size + len(p["text"]) > budget:
            chunks.append(Chunk(cur, first, prev))
            cur, size = [], 0
        if not cur:
            first = i
        cur.append(p)
        size += len(p["text"]) + 12
        prev = i
    if cur:
        chunks.append(Chunk(cur, first, prev))
    total_chars = sum(len(s["text"]) for s in segments)
    if len(chunks) <= max_calls:
        return ChunkPlan(chunks, len(segments), total_chars)
    head, tail = chunks[: max_calls - tail_calls], chunks[-tail_calls:] if tail_calls else []
    skipped = [(head[-1].last + 1, tail[0].first - 1)] if tail and tail[0].first - 1 >= head[-1].last + 1 else []
    return ChunkPlan(head + tail, len(segments), total_chars, skipped)


_STATUS_RANK = {"used": 3, "considered": 2, "other": 1}


def _same(a: str, b: str) -> bool:
    ta, tb = topic_tokens(a), topic_tokens(b)
    return normalize_name(a) == normalize_name(b) or (bool(ta) and bool(tb) and (ta <= tb or tb <= ta))


def merge_profiles(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """묶음별 분석 결과를 하나로. 근거(segment_id)가 있는 값만 이미 검증되어 들어온다."""
    if not parts:
        return {"title": None, "summary": None, "summary_segment_ids": [], "topics": [], "tags": [], "ownership": "review",
                "ownership_segment_id": None, "skills": [], "roles": [], "entity": None, "entity_segment_id": None}
    out: dict[str, Any] = {"title": next((p["title"] for p in parts if p.get("title")), None)}
    sums = [p["summary"] for p in parts if p.get("summary")]
    if len(sums) <= 1:
        out["summary"] = sums[0] if sums else None
    else:  # 첫 묶음 요약 + 뒷부분 요약(마지막 쪽의 금액·조건이 요약에서 빠지지 않게)
        out["summary"] = (sums[0] + " … 뒷부분: " + sums[-1])[:900]
    out["summary_segment_ids"] = list(dict.fromkeys(x for p in parts for x in p.get("summary_segment_ids", [])))[:8]
    # 대표 주제: 묶음마다 나온 대표 주제를 같은 주제끼리 모아 가장 많이 나온 것(동률이면 앞 묶음). 이름은 그 무리에서 가장 넓은 것.
    groups: list[list[dict[str, Any]]] = []
    for p in parts:
        for t in p.get("topics", []):
            if t.get("main"):
                g = next((g for g in groups if _same(g[0]["name"], t["name"])), None)
                (g.append(t) if g is not None else groups.append([t]))
    main = None
    if groups:
        best = max(groups, key=lambda g: (len(g), -groups.index(g)))
        name = min((t["name"] for t in best), key=lambda n: (len(topic_tokens(n)) or 99, len(n)))
        main = {"name": name, "segment_id": best[0]["segment_id"], "main": True}
    detail: dict[str, dict[str, Any]] = {}
    for p in parts:
        for t in p.get("topics", []):
            k = normalize_name(t["name"])
            if main and _same(t["name"], main["name"]) and len(topic_tokens(t["name"])) <= len(topic_tokens(main["name"])):
                continue
            detail.setdefault(k, {"name": t["name"], "segment_id": t["segment_id"], "main": False})
    out["topics"] = ([main] if main else []) + list(detail.values())[:8]
    out["tags"] = list(dict.fromkeys([t["name"] for t in detail.values()] + [t for p in parts for t in p.get("tags", [])]))[:10]
    own = next((p for p in parts if p.get("ownership") == "own" and p.get("ownership_segment_id")), None)
    ref = next((p for p in parts if p.get("ownership") == "reference"), None)
    pick = own or ref or parts[0]
    out["ownership"] = "own" if own else ("reference" if ref else "review")
    out["ownership_segment_id"] = pick.get("ownership_segment_id")
    skills: dict[str, dict[str, Any]] = {}
    for p in parts:
        for s in p.get("skills", []):
            k = s["name"].lower()
            cur = skills.get(k)
            better = cur is None or _STATUS_RANK.get(s["status"], 0) > _STATUS_RANK.get(cur["status"], 0) or (
                s["status"] == cur["status"] and s.get("mine") is True and cur.get("mine") is not True)
            if better:
                skills[k] = s
    out["skills"] = list(skills.values())
    roles: dict[str, dict[str, Any]] = {}
    for p in parts:
        for r in p.get("roles", []):
            k = normalize_name(r["name"])
            if k not in roles or (r.get("mine") is True and roles[k].get("mine") is not True):
                roles[k] = r
    out["roles"] = list(roles.values())
    ent = next((p for p in parts if p.get("entity")), None)
    out["entity"], out["entity_segment_id"] = (ent["entity"], ent.get("entity_segment_id")) if ent else (None, None)
    return out


def plan_text_windows(text: str, size: int = 6000, overlap: int = 300, max_calls: int = 8, tail_calls: int = 2) -> tuple[list[str], dict[str, Any]]:
    """공고 본문을 줄 경계에서 겹치게 나눈다. 상한을 넘으면 앞부분 + 마지막 부분(하단 지원 조건)을 포함."""
    if len(text) <= size:
        return [text], {"chars": len(text), "analyzed_chars": len(text), "windows": 1, "partial": False}
    wins: list[tuple[int, int]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            nl = text.rfind("\n", start + size // 2, end)
            end = nl + 1 if nl > 0 else end
        wins.append((start, end))
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    skipped = []
    if len(wins) > max_calls:
        head, tail = wins[: max_calls - tail_calls], wins[-tail_calls:]
        if tail[0][0] > head[-1][1]:
            skipped = [{"from_char": head[-1][1] + 1, "to_char": tail[0][0]}]
        wins = head + tail
    analyzed = sum(b - a for a, b in wins) - overlap * (len(wins) - 1)
    return [text[a:b] for a, b in wins], {"chars": len(text), "analyzed_chars": min(len(text), analyzed), "windows": len(wins),
                                          "partial": bool(skipped), "skipped": skipped}


def merge_postings(parts: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """창별 요건을 합친다. 같은 기술이 여러 창에 나오면 한 번만(필수·우대 정리는 build_requirements가 한다)."""
    out: dict[str, list[dict[str, str]]] = {"roles": [], "required": [], "preferred": []}
    seen: dict[str, set[str]] = {k: set() for k in out}
    for p in parts:
        for k in out:
            for it in p.get(k, []):
                key = normalize_name(it["name"])
                if key not in seen[k]:
                    seen[k].add(key)
                    out[k].append(it)
    return out


# ───────────────────────── 한국어 요약 검사(요청: 영어 원문도 한국어 2~3문장) ─────────────────────────
import re as _re

_END = _re.compile(r"(다|요|음|함|임|됨|니다|습니다|세요)[.!?]?\s*$|[.!?。]\s*$")


def hangul_ratio(text: str) -> float:
    """요약 글자 중 한글 비율. 영어 **문장**을 가려내는 용도라, 이름처럼 보이는 낱말(대문자로 시작·대소문자 섞임·숫자·
    기호 포함: Java, useState, JFrame, React.js, C++)은 세지 않고 소문자 영어 낱말만 센다. 주제별 기술명 목록은 두지 않는다.
    실측(12-07): useState·useEffect가 많은 React 요약이 기술명 목록에 없어 ‘한국어 아님’으로 두 번 실패했다."""
    words = _re.findall(r"[A-Za-z][A-Za-z0-9+#._\-]*", text)
    latin = sum(len(w) for w in words if _re.fullmatch(r"[a-z]+", w.strip(".")))
    hangul = len(_re.findall(r"[가-힣]", text))
    return hangul / max(1, hangul + latin)


def split_sentences(text: str) -> list[str]:
    t = _re.sub(r"\s+", " ", _re.sub(r"[*#`>]+", " ", text)).strip()
    t = _re.sub(r"(^|\s)\d+\.\s", r"\1", t)  # 목록 번호 제거
    parts = _re.split(r"(?<=[.!?。])\s+|(?<=다\.)|(?<=요\.)", t)
    return [p.strip() for p in parts if p and p.strip()]


def finalize_summary(text: str | None, max_chars: int = 600, max_sentences: int = 3) -> str | None:
    """문장 단위로 자른다(글자 수 때문에 문장 중간에서 끊지 않음). 완결된 문장이 없으면 None."""
    if not text:
        return None
    out: list[str] = []
    for s in split_sentences(text):
        if not _END.search(s):
            continue  # 끝맺지 않은 조각은 버린다
        if len(" ".join(out + [s])) > max_chars or len(out) >= max_sentences:
            break
        out.append(s)
    return " ".join(out) or None


def summary_ok(text: str | None) -> bool:
    """완료로 처리해도 되는 요약: 한국어(기술명 제외 한글 비율 60% 이상), 완결된 문장 1~3개."""
    if not text:
        return False
    sents = split_sentences(text)
    return hangul_ratio(text) >= 0.6 and 1 <= len(sents) <= 3 and all(_END.search(s) for s in sents)


def pick_evidence(summary: str, segments: list[dict[str, str]], k: int = 2) -> list[str]:
    """모델이 근거 id를 주지 않았을 때: 요약과 글자 2-gram이 가장 많이 겹치는 원문 구간(같은 버전)."""
    def grams(t: str) -> set[str]:
        c = _re.sub(r"\s+", "", t.lower())
        return {c[i:i + 2] for i in range(len(c) - 1)}

    g = grams(summary)
    scored = sorted(((len(g & grams(s["text"])), i, s["id"]) for i, s in enumerate(segments)), reverse=True)
    return [sid for score, _, sid in scored[:k] if score > 0]


# ───────────────────────── 주제 이름(재사용 가능한 통 이름) ─────────────────────────
# 주제별 별칭표는 두지 않는다(2026-12-07 공통 기준). 같은 주제의 다른 표기는 모델에게 기존 통 이름을 알려 맞추게 하고,
# 서버는 낱말 포함 관계·통 별칭·소속 자료 태그로 재사용을 판단한다.


def topic_tokens(name: str) -> set[str]:
    t = name.lower()
    t = _re.sub(r"([a-z])([가-힣])|([가-힣])([a-z])", r"\1\3 \2\4", t)
    toks = {x for x in _re.split(r"[\s·_/\-,()]+", t) if x and x not in ("및", "와", "과", "기초", "개론", "입문")}
    return toks


def similar_topic(a: str, b: str) -> bool:
    """‘Java GUI’ ≈ ‘자바 GUI’ ≈ ‘Java Swing GUI’: 별칭 정규화 뒤 토큰이 포함 관계이거나 절반 이상 겹치면 같은 주제."""
    ta, tb = topic_tokens(a), topic_tokens(b)
    if not ta or not tb:
        return False
    if ta <= tb or tb <= ta:
        return True
    return len(ta & tb) / len(ta | tb) >= 0.5


def is_title_like(topic: str, title: str) -> bool:
    """자료 한 건의 제목·파일명을 그대로 통 이름으로 쓰지 않는다."""
    nt, ntl = normalize_name(topic), normalize_name(_re.sub(r"\.[a-z0-9]{2,5}$", "", title.lower()))
    return bool(nt) and (nt == ntl or (len(nt) >= 8 and nt in ntl and len(nt) >= 0.7 * len(ntl)))
