"""검색(R03)·단서 완화(R06)·답(R07) 유스케이스.

정확 검색(띄어쓰기·천 단위 쉼표를 흡수한 compact 문자열 포함 검사 + 별칭·교정·메모·제목)과
로컬 의미 검색(임베딩 코사인)을 각각 최대 50개 받아 RRF로 합치고, 문서별로 카드 하나로 묶는다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import re

import numpy as np

from inkwell.answers.domain import Fact, extract_row_facts, extract_text_facts, parse_question, resolve_fact
from inkwell.posting.domain import _SKILL_ALIASES
from inkwell.search.domain import CHANNEL_LABEL, COLOR_LABEL, TYPE_LABEL, Condition, ParsedQuery, Period, parse_query, plan_relaxations, rrf
from inkwell.shared.app import Deps, display_title, loads
from inkwell.shared.kernel import Evidence, Invalid, Locator, compact

SEM_MIN = 0.55  # 의미 후보 최소 코사인(그 아래는 결과로 보지 않음)
SEM_STRONG = 0.65  # 이보다 약한 의미 유사만으로 걸린 자료는 키워드·제목 일치 자료 뒤에
_CONTENT = re.compile(r"[0-9A-Za-z가-힣]")


def contentful(text: str) -> bool:
    """의미 근거로 보일 만한 구간인가: 글자·숫자가 2개 이상(‘~~’, ‘---’ 같은 구간은 근거에서 뺌)."""
    return len(_CONTENT.findall(text or "")) >= 2


def _skill_variants(term: str) -> list[str]:
    """한영 별칭: ‘리액트’ ↔ ‘react’ 등 기술 표기."""
    c = compact(term)
    canon = _SKILL_ALIASES.get(c)
    if not canon:
        return [c]
    return list(dict.fromkeys([c] + [k for k, v in _SKILL_ALIASES.items() if v == canon] + [compact(canon)]))


def conditions_from_client(raw: list[dict[str, Any]], now: datetime, tz: ZoneInfo) -> tuple[Condition, ...]:
    """화면의 칩을 고친 결과를 조건으로 복원(사용자가 지운 칩은 빠져서 온다)."""
    from inkwell.search.domain import resolve_period

    out = []
    for c in raw:
        k, v = c.get("kind"), c.get("value")
        if k == "period":
            if isinstance(v, dict) and v.get("start"):
                p = Period(datetime.fromisoformat(v["start"]), datetime.fromisoformat(v["end"]), v.get("basis", "captured"), v.get("label", ""), v.get("expr", ""))
            else:
                p = resolve_period(str(v), now, tz, c.get("basis", "captured"))
                if p is None:
                    raise Invalid(f"기간을 해석하지 못했어요: {v}")
            out.append(Condition("period", p, c.get("label") or f"저장 {p.label}"))
        elif k in ("text", "channel", "type", "color", "recency", "roll"):
            out.append(Condition(k, v, c.get("label") or str(v), c.get("relaxable", True)))
    return tuple(out)


def chip(c: Condition) -> dict[str, Any]:
    v = c.value.to_dict() if isinstance(c.value, Period) else c.value
    return {"kind": c.kind, "value": v, "label": c.label, "relaxable": c.relaxable}


@dataclass
class _Doc:
    id: str
    title: str
    current_version_id: str
    captured: list[str]
    channels: set[str]
    facets: dict[str, set[str]]
    issued_at: str | None


class SearchLibrary:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    # ─────────────── 범위·필터 ───────────────
    def _docs(self, tx: Any, scope_roll: str | None = None, doc_ids: set[str] | None = None) -> dict[str, _Doc]:
        rows = tx.q("SELECT id, title, title_override, current_version_id FROM documents WHERE visibility='active'")
        caps: dict[str, list[tuple[str, str]]] = {}
        for c in tx.q("SELECT document_id, captured_at, channel FROM captures"):
            caps.setdefault(c["document_id"], []).append((c["captured_at"], c["channel"]))
        facets: dict[str, dict[str, set[str]]] = {}
        for f in tx.q("SELECT document_id, facet, value FROM facets"):
            facets.setdefault(f["document_id"], {}).setdefault(f["facet"], set()).add(f["value"])
        issued = {r["id"]: r["issued_at"] for r in tx.q("SELECT id, issued_at FROM versions")}
        members = None
        if scope_roll:
            members = {r["document_id"] for r in tx.q("SELECT document_id FROM memberships WHERE roll_id=? AND state IN ('auto','confirmed')", scope_roll)}
        out = {}
        for r in rows:
            if members is not None and r["id"] not in members:
                continue
            if doc_ids is not None and r["id"] not in doc_ids:
                continue
            cs = caps.get(r["id"], [])
            out[r["id"]] = _Doc(r["id"], r["title_override"] or r["title"], r["current_version_id"], [c[0] for c in cs], {c[1] for c in cs},
                                facets.get(r["id"], {}), issued.get(r["current_version_id"]))
        return out

    @staticmethod
    def _passes(doc: _Doc, conds: tuple[Condition, ...], color_text: set[str] | None = None) -> bool:
        for c in conds:
            if c.kind == "period":
                p: Period = c.value
                if p.basis == "captured":
                    if not any(p.contains(datetime.fromisoformat(t)) for t in doc.captured):
                        return False
                else:
                    if not doc.issued_at or not p.contains(datetime.fromisoformat(doc.issued_at + ("T00:00:00+09:00" if len(doc.issued_at) == 10 else ""))):
                        return False
            elif c.kind == "channel" and c.value not in doc.channels:
                return False
            elif c.kind == "type" and c.value not in doc.facets.get("type", set()):
                return False
            elif c.kind == "color" and c.value not in doc.facets.get("color", set()) and doc.id not in (color_text or set()):
                return False  # 색은 이미지 대표 색 또는 본문·별칭에 적힌 색 이름으로 확인
        return True

    def _color_text(self, tx: Any, docs: dict[str, _Doc], conds: tuple[Condition, ...]) -> set[str]:
        out: set[str] = set()
        for c in conds:
            if c.kind == "color":
                out |= set(self._keyword(tx, docs, [c.label.replace("색", "")]))
        return out

    # ─────────────── 정확 검색 ───────────────
    def _keyword(self, tx: Any, docs: dict[str, _Doc], terms: list[str]) -> dict[str, dict[str, Any]]:
        """문서별 일치 근거. 모든 검색어가 문서 어딘가(구간·별칭·교정·메모·제목)에 있어야 한다."""
        if not terms or not docs:
            return {}
        ids = list(docs)
        ph = ",".join("?" * len(ids))
        variants = [_skill_variants(t) for t in terms]
        flat = [v for vs in variants for v in vs]
        like = " OR ".join("instr(s.compact_text, ?) > 0" for _ in flat)
        segs = tx.q(f"SELECT s.id, s.version_id, s.raw_text, s.compact_text, s.locator, s.kind, s.cells, v.document_id, v.id AS vid, v.index_generation "
                    f"FROM segments s JOIN versions v ON v.id=s.version_id WHERE v.document_id IN ({ph}) AND s.generation=v.index_generation AND ({like})", *ids, *flat)
        ovs = tx.q(f"SELECT o.value, o.version_id, o.stable_key, v.document_id FROM overrides o JOIN versions v ON v.id=o.version_id WHERE v.document_id IN ({ph}) AND o.target='segment'", *ids)
        anns = tx.q(f"SELECT a.id, a.body, a.version_id, a.segment_id, v.document_id FROM annotations a JOIN versions v ON v.id=a.version_id WHERE v.document_id IN ({ph})", *ids)
        als = tx.q(f"SELECT id, term, compact_term, document_id FROM aliases WHERE document_id IN ({ph})", *ids)
        hits: dict[str, dict[str, Any]] = {}

        def add(doc: str, ti: set[int], ev: dict[str, Any], why: str) -> None:
            h = hits.setdefault(doc, {"terms": set(), "evidence": [], "why": set()})
            h["terms"] |= ti
            h["why"].add(why)
            if ev and len(h["evidence"]) < 6:
                h["evidence"].append(ev)

        def which(text: str) -> set[int]:
            return {i for i, vs in enumerate(variants) if any(v in text for v in vs)}

        phrase = compact("".join(terms))
        for s in segs:
            ti = which(s["compact_text"])
            if ti:
                loc = Locator.from_dict(loads(s["locator"]))
                add(s["document_id"], ti, {"segment_id": s["id"], "version_id": s["vid"], "quote": s["raw_text"][:200], "locator": loc.to_dict(), "label": loc.label(),
                                           "score": len(ti) / len(terms) + (1.0 if len(terms) > 1 and phrase in s["compact_text"] else 0.0)}, "본문")
        for o in ovs:
            ti = which(compact(o["value"]))
            if ti:
                seg = tx.one("SELECT s.id, s.locator FROM segments s JOIN versions v ON v.id=s.version_id WHERE s.version_id=? AND s.stable_key=? AND s.generation=v.index_generation", o["version_id"], o["stable_key"])
                loc = Locator.from_dict(loads(seg["locator"])) if seg else Locator("field", name="교정")
                add(o["document_id"], ti, {"segment_id": seg["id"] if seg else None, "version_id": o["version_id"], "quote": o["value"][:200], "locator": loc.to_dict(), "label": loc.label() + " · 교정값", "score": 1}, "교정")
        for a in anns:
            ti = which(compact(a["body"]))
            if ti:
                add(a["document_id"], ti, {"segment_id": a["segment_id"], "version_id": a["version_id"], "quote": a["body"][:200], "locator": {"kind": "field", "name": "내 메모"}, "label": "내 메모", "annotation_id": a["id"], "score": 1}, "메모")
        for al in als:
            ti = which(al["compact_term"])
            if ti:
                add(al["document_id"], ti, {"version_id": docs[al["document_id"]].current_version_id, "quote": al["term"], "locator": {"kind": "field", "name": "개인 검색어"}, "label": "개인 검색어", "alias_id": al["id"], "score": 1}, "개인 검색어")
        # 세부 주제 태그도 검색어로(통을 만들지 않는 장·절 제목·세부 개념). 근거 구간이 있으면 그 위치로 연결
        cur = {doc.current_version_id: doc.id for doc in docs.values()}
        vph = ",".join("?" * len(cur))
        for pr in tx.q(f"SELECT version_id, topics, tags FROM version_profiles WHERE version_id IN ({vph}) AND profiled=1", *cur) if cur else []:
            for t in loads(pr["topics"], []):
                ti = which(compact(t["name"]))
                if not ti:
                    continue
                seg = tx.one("SELECT id, locator FROM segments WHERE id=?", t.get("segment_id"))
                loc = Locator.from_dict(loads(seg["locator"])) if seg else Locator("field", name="주제")
                add(cur[pr["version_id"]], ti, {"segment_id": seg["id"] if seg else None, "version_id": pr["version_id"], "quote": t["name"], "locator": loc.to_dict(),
                                                "label": ("대표 주제 · " if t.get("main") else "세부 주제 · ") + loc.label(), "score": 0.9}, "주제")
            for t in loads(pr["tags"], []):
                ti = which(compact(t))
                if ti:
                    add(cur[pr["version_id"]], ti, {"version_id": pr["version_id"], "quote": t, "locator": {"kind": "field", "name": "태그"}, "label": "태그", "score": 0.7}, "태그")
        for doc in docs.values():
            ti = which(compact(doc.title))
            if ti:
                add(doc.id, ti, {"version_id": doc.current_version_id, "quote": doc.title, "locator": {"kind": "field", "name": "제목"}, "label": "제목", "score": 0.8}, "제목")
        return {d: h for d, h in hits.items() if len(h["terms"]) == len(terms)}

    # ─────────────── 의미 검색 ───────────────
    def _semantic(self, tx: Any, docs: dict[str, _Doc], text: str) -> tuple[dict[str, dict[str, Any]], str]:
        from inkwell.search.semantic_index import active_index, embedder_of
        e = embedder_of(self.d)
        if not text.strip() or not docs:
            return {}, "off"
        if not e.ready():
            return {}, "paused"
        act = active_index(tx)
        if not act or act.get("id") != e.index_id:  # 검증 후 전환된 색인과 같은 모델·전처리일 때만(차원만 같아서는 안 됨)
            return {}, "indexing"
        try:
            q = e.embed([text])[0]
        except Exception:
            return {}, "paused"
        q = q / (np.linalg.norm(q) or 1)
        ids = [d.current_version_id for d in docs.values()]
        ph = ",".join("?" * len(ids))
        rows = tx.q(f"SELECT sv.vec, s.id, s.raw_text, s.locator, s.version_id, v.document_id FROM seg_vectors2 sv JOIN segments s ON s.id=sv.segment_id "
                    f"JOIN versions v ON v.id=s.version_id WHERE sv.index_id=? AND s.version_id IN ({ph}) AND s.generation=v.index_generation", act["id"], *ids)
        if not rows:
            return {}, "on"
        mat = np.stack([np.frombuffer(r["vec"], dtype=np.float32) for r in rows if len(r["vec"]) == len(q) * 4]) if rows else np.zeros((0, len(q)))
        rows = [r for r in rows if len(r["vec"]) == len(q) * 4]
        keep = [i for i, r in enumerate(rows) if contentful(r["raw_text"])]  # 내용 없는 구간은 근거·순위에서 제외
        mat, rows = mat[keep] if keep else mat[:0], [rows[i] for i in keep]
        if not rows:
            return {}, "on"
        sims = mat @ q
        order = np.argsort(-sims)[:50]
        out: dict[str, dict[str, Any]] = {}
        for i in order:
            if sims[i] < SEM_MIN:
                break
            r = rows[int(i)]
            h = out.setdefault(r["document_id"], {"evidence": [], "score": float(sims[i])})
            if len(h["evidence"]) < 3:
                loc = Locator.from_dict(loads(r["locator"]))
                h["evidence"].append({"segment_id": r["id"], "version_id": r["version_id"], "quote": r["raw_text"][:200], "locator": loc.to_dict(), "label": loc.label(), "score": float(sims[i])})
        return out, "on"

    # ─────────────── 실행 ───────────────
    def run_ids(self, tx: Any, conds: tuple[Condition, ...], scope_roll: str | None = None) -> list[str]:
        """조건 묶음으로 문서 ID만(완화안 개수 세기·모으기 후보용). 의미 후보는 쓰지 않는다."""
        all_docs = self._docs(tx, scope_roll)
        docs = {k: v for k, v in all_docs.items() if self._passes(v, conds, self._color_text(tx, all_docs, conds))}
        terms = [c.value for c in conds if c.kind == "text"]
        if not terms:
            return sorted(docs)
        return sorted(self._keyword(tx, docs, terms))

    def execute(self, query: str, conditions: list[dict[str, Any]] | None = None, scope_roll: str | None = None,
                cursor: str | None = None, limit: int | None = 20, with_semantic: bool = True, doc_ids: set[str] | None = None) -> dict[str, Any]:
        now = self.d.now_dt()
        tz = ZoneInfo(self.d.settings.timezone)
        if conditions is not None:
            conds = conditions_from_client(conditions, now, tz)
            pq = ParsedQuery(query, tuple(c.value for c in conds if c.kind == "text"), conds, False)
        else:
            pq = parse_query(query, now, tz)
            conds = pq.conditions
        if not query.strip() and not conds:
            raise Invalid("검색어를 입력해 주세요")
        with self.d.db.read() as tx:
            all_docs = self._docs(tx, scope_roll, doc_ids)
            docs = {k: v for k, v in all_docs.items() if self._passes(v, conds, self._color_text(tx, all_docs, conds))}
            terms = [c.value for c in conds if c.kind == "text"]
            kw = self._keyword(tx, docs, terms) if terms else ({d: {"terms": set(), "evidence": [], "why": {"조건"}} for d in docs} if conds else {})
            sem, sem_status = self._semantic(tx, docs, " ".join(terms) or query) if with_semantic and terms else ({}, "off")
            kw_rank = sorted(kw, key=lambda d: (-max([e.get("score", 0) for e in kw[d]["evidence"]] or [0]), d))
            sem_rank = sorted(sem, key=lambda d: -sem[d]["score"])
            fused = rrf(kw_rank, sem_rank)
            # 정확한 제목·고유 코드 일치 → 키워드 일치·강한 의미 유사 → 약한 의미 유사만(같은 묶음 안은 융합 순위 그대로)
            qn = compact(query)

            def tier(did: str) -> int:
                tn = compact(all_docs[did].title)
                if qn and (tn == qn or (len(qn) >= 3 and re.search(r"[0-9A-Za-z]", qn) and qn in tn)):
                    return 0
                if did in kw or (sem.get(did, {}).get("score", 0) >= SEM_STRONG):
                    return 1
                return 2
            fused = sorted(fused, key=lambda x: tier(x[0]))
            if any(c.kind == "recency" for c in conds):
                last = {d: max(all_docs[d].captured or [""]) for d, _ in fused}
                fused = sorted(fused, key=lambda x: (-(x[1] * 0.5 + (1 if last[x[0]] else 0) * 0), last[x[0]]), reverse=False)
                fused = sorted(fused, key=lambda x: last[x[0]], reverse=True)
            total = len(fused)
            start = int(cursor or 0)
            page = fused if limit is None else fused[start:start + limit]
            hits = [self._card(tx, did, kw.get(did), sem.get(did), all_docs[did]) for did, _ in page]
            relax = []
            if total == 0 and conds:
                relax = [{"changes": list(r.changes), "count": r.count, "conditions": [chip(c) for c in r.conditions], "document_ids": list(r.document_ids)}
                         for r in plan_relaxations(conds, lambda cs: self.run_ids(tx, cs, scope_roll))]
            return {
                "query": query, "applied_filters": [chip(c) for c in conds], "hits": hits, "total": total,
                "next_cursor": None if limit is None or start + limit >= total else str(start + limit), "relaxations": relax,
                "semantic": sem_status, "result_ids": [d for d, _ in fused] if limit is None else None,
                "question": pq.question,
            }

    def _card(self, tx: Any, did: str, kw: dict[str, Any] | None, sem: dict[str, Any] | None, doc: _Doc) -> dict[str, Any]:
        evidence = sorted((kw or {}).get("evidence", []), key=lambda e: -e.get("score", 0)) + [e for e in (sem or {}).get("evidence", []) if not kw]
        cur = doc.current_version_id
        cur_ev = [e for e in evidence if e.get("version_id") == cur]
        old_only = bool(evidence) and not cur_ev and any(e.get("version_id") not in (None, cur) for e in evidence)
        best = (cur_ev or evidence)[:3]
        v = tx.one("SELECT format, ext, text_status, ai_status FROM versions WHERE id=?", cur) or {}
        prof = tx.one("SELECT summary FROM version_profiles WHERE version_id=?", cur) or {}
        rolls = tx.q("SELECT r.id, r.name FROM memberships m JOIN rolls r ON r.id=m.roll_id WHERE m.document_id=? AND m.state IN ('auto','confirmed') AND r.deleted_at IS NULL", did)
        return {
            "document_id": did, "title": doc.title, "version_id": (best[0]["version_id"] if best else cur), "current_version_id": cur,
            "old_version_only": old_only, "match_type": "exact" if kw else "semantic", "why": sorted((kw or {}).get("why", set())) or (["의미 유사"] if sem else []),
            "evidence": best, "format": v.get("format"), "ext": v.get("ext"), "summary": prof.get("summary"), "rolls": rolls,
            "last_captured_at": max(doc.captured) if doc.captured else None, "text_status": v.get("text_status"),
        }


class AnswerQuestion:
    """POST /answers: 근거 사실을 모아 resolved/conflict/insufficient. 인용 ID는 자료실에 있는지 확인한다."""

    def __init__(self, deps: Deps, search: SearchLibrary) -> None:
        self.d = deps
        self.search = search

    def execute(self, query: str) -> dict[str, Any]:
        q = parse_question(query)
        year = self.d.now_dt().astimezone(ZoneInfo(self.d.settings.timezone)).year
        facts: list[Fact] = []
        with self.d.db.read() as tx:
            docs = tx.q("SELECT d.*, v.id AS vid, v.issued_at, v.format FROM documents d JOIN versions v ON v.id=d.current_version_id WHERE d.visibility='active'")
            for doc in docs:
                segs = tx.q("SELECT * FROM segments WHERE version_id=? AND generation=(SELECT index_generation FROM versions WHERE id=?) ORDER BY ordinal", doc["vid"], doc["vid"])
                text_all = compact(" ".join(s["raw_text"] for s in segs) + " " + (doc["title_override"] or doc["title"]))
                if q.subject_terms and not any(t in text_all for t in q.subject_terms if len(t) >= 2):
                    continue
                prof = tx.one("SELECT entity, entity_segment_id FROM version_profiles WHERE version_id=?", doc["vid"]) or {}
                chans = {r["channel"] for r in tx.q("SELECT channel FROM captures WHERE document_id=?", doc["id"])}
                entity, ent_ev = prof.get("entity"), None
                if entity and prof.get("entity_segment_id"):
                    es = tx.one("SELECT * FROM segments WHERE id=?", prof["entity_segment_id"])
                    if es:
                        ent_ev = Evidence(doc["vid"], Locator.from_dict(loads(es["locator"])), es["raw_text"][:120], es["id"])
                if not entity:  # 문서 안에 업체명이 적힌 위치를 근거로(모델 없이도 확인 가능한 값만)
                    import re as _re
                    for s in segs[:15]:
                        m = _re.search(r"([A-Za-z가-힣0-9]+(?:업체|상사|렌탈|음향))", s["raw_text"])
                        if m:
                            entity, ent_ev = m.group(1), Evidence(doc["vid"], Locator.from_dict(loads(s["locator"])), s["raw_text"][:120], s["id"])
                            break
                cap = tx.val("SELECT MAX(captured_at) FROM captures WHERE document_id=?", doc["id"])
                meta = {"id": doc["id"], "title": doc["title_override"] or doc["title"], "context": " ".join(s["raw_text"] for s in segs[:3]),
                        "entity": entity, "entity_evidence": ent_ev, "issued_at": doc["issued_at"], "captured_at": cap,
                        "official": not (chans & {"kakao", "clipboard"}) and doc["format"] != "image"}
                for s in segs:
                    ev = Evidence(doc["vid"], Locator.from_dict(loads(s["locator"])), s["raw_text"][:200], s["id"])
                    cells = loads(s["cells"])
                    if cells and cells.get("semantics"):
                        facts += extract_row_facts(cells["semantics"], ev, meta)
                    else:
                        facts += extract_text_facts(s["raw_text"], ev, meta, year)
            res = resolve_fact(q, facts)
            out = res.to_dict()
            # 인용 근거가 실제로 있는지 다시 확인(R03)
            for f in [res.applied] + res.candidates if res.applied else res.candidates:
                if f and not tx.val("SELECT 1 FROM segments WHERE id=?", f.evidence.segment_id):
                    out["status"] = "insufficient"
        hits = self.search.execute(query, limit=5, with_semantic=False) if res.status == "insufficient" else None
        out["citations"] = [c["evidence"] for c in out["candidates"]]
        out["search"] = hits
        return out
