"""테스트 도구: 실제 SQLite(임시 폴더) + ScriptedAi + FixedClock 컨테이너와 시나리오 DSL.

ScriptedAi의 profile 규칙은 ‘모델이 이렇게 답했다’를 흉내 내는 개발용 페이크다(운영 기본 화면에는 쓰지 않음).
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

from inkwell.adapters.ai.local_ai import ScriptedAi
from inkwell.bootstrap.container import Container, build_container, test_deps
from inkwell.bootstrap.worker import Worker
from inkwell.catalog.application import CaptureItem
from inkwell.shared.kernel import FixedClock

SKILLS = ["React", "TypeScript", "Docker", "Figma", "Vue", "JavaScript", "Python", "Spring"]
ROLES = ["프론트엔드", "UI 디자인", "디자인", "백엔드", "기획"]
OWN = re.compile(r"(나는|내가|제가).{0,40}(맡|만들|담당|개발|구현|디자인|작성|설계)")
REF = re.compile(r"(강사|교안|예제|특강|강의자료|가이드|스크랩)")
OTHER = re.compile(r"(다른 팀원|팀원이 담당|팀원 .{0,6}담당)")


def scripted_profile(topics: dict[str, list[str]]):
    """주제 사전(정규명 → 표현들)을 받아 본문 규칙으로 profile을 만드는 페이크 모델."""

    def fn(doc: dict[str, Any], known: list[str]) -> dict[str, Any]:
        segs = doc["segments"]
        out: dict[str, Any] = {"title": doc["title"], "summary": (segs[0]["text"][:80] if segs else None),
                               "summary_segment_ids": [segs[0]["id"]] if segs else [], "topics": [], "skills": [], "roles": [], "tags": []}
        for name, words in topics.items():
            s = next((s for s in segs if any(w in s["text"] for w in words)), None)
            if s:
                out["topics"].append({"name": name, "segment_id": s["id"], "main": not out["topics"]})  # 첫 주제를 중심 주제로
        own = next((s for s in segs if OWN.search(s["text"])), None)
        ref = next((s for s in segs if REF.search(s["text"])), None)
        if own:
            out["ownership"], out["ownership_segment_id"] = "own", own["id"]
        elif ref:
            out["ownership"], out["ownership_segment_id"] = "reference", ref["id"]
        else:
            out["ownership"] = "review"
        for sk in SKILLS:
            s = next((s for s in segs if re.search(rf"(?<![A-Za-z]){sk}(?![A-Za-z])", s["text"])), None)
            if s:
                status = "considered" if "검토" in s["text"] else ("other" if OTHER.search(s["text"]) else "used")
                mine = True if (OWN.search(s["text"]) or (own and status == "used" and out["ownership"] == "own")) else (False if status == "other" else None)
                out["skills"].append({"name": sk, "status": status, "mine": mine, "segment_id": s["id"]})
        for ro in ROLES:
            s = next((s for s in segs if ro in s["text"]), None)
            if s and not any(r["name"] in ro or ro in r["name"] for r in out["roles"]):
                out["roles"].append({"name": ro, "mine": True if OWN.search(s["text"]) else None, "segment_id": s["id"]})
        ent = next(((s, m) for s in segs for m in [re.search(r"([A-Z가-힣]\S*업체)", s["text"])] if m), None)
        if ent:
            out["entity"], out["entity_segment_id"] = ent[1].group(1), ent[0]["id"]
        return out

    return fn


CAT_ORDER = ("work", "school", "dev", "career", "life", "finance", "reference")


def topic_categories(topics: dict[str, list[str]]) -> dict[str, str]:
    """시험 주제 → 고정 카테고리(주제마다 서로 다른 카테고리, 순서대로). 서로 다른 주제가 한 통에 섞이지 않게."""
    return {name: CAT_ORDER[i % len(CAT_ORDER)] for i, name in enumerate(topics)}


def scripted_category(topics: dict[str, list[str]], cat: dict[str, str] | None = None):
    """카테고리 판단 페이크: 본문에서 처음 발견한 시험 주제(없으면 프로필의 대표 주제 = 첫 태그)의 카테고리, 근거는 본문 구간.
    새 주제 이름은 처음 보인 순서대로 아직 안 쓴 카테고리에 배정(cat을 App과 공유). 주제가 없으면 unsorted(근거 부족)."""
    cat = cat if cat is not None else topic_categories(topics)

    def fn(doc: dict[str, Any]) -> dict[str, Any]:
        for s in doc["segments"]:
            for name, words in topics.items():
                if any(w in s["text"] for w in words):
                    return {"category": cat[name], "confidence": "high", "reason": f"본문이 {name} 목적의 자료임", "segment_ids": [s["id"]]}
        name = (doc.get("tags") or [None])[0]
        if name and doc["segments"] and not doc["segments"][0]["id"].startswith("path"):
            cat.setdefault(name, CAT_ORDER[len(cat) % len(CAT_ORDER)])
            return {"category": cat[name], "confidence": "high", "reason": f"대표 주제 {name}", "segment_ids": [doc["segments"][0]["id"]]}
        return {"category": "unsorted", "confidence": "low", "reason": "목적 근거 부족", "segment_ids": []}
    return fn


def scripted_posting(text: str) -> dict[str, Any]:
    """공고 문장 규칙: ‘필수:’, ‘우대:’, ‘역할:’ 줄을 읽는다(개발용)."""
    out: dict[str, list[dict[str, str]]] = {"roles": [], "required": [], "preferred": []}
    for ln in text.splitlines():
        m = re.match(r"\s*(필수|우대|역할)\s*[:：]\s*(.*)", ln)
        if not m:
            continue
        key = {"필수": "required", "우대": "preferred", "역할": "roles"}[m.group(1)]
        for item in re.split(r"[,·]", m.group(2)):
            if item.strip():
                out[key].append({"name": item.strip(), "evidence": ln.strip()})
    return out


def scripted_intent(text: str) -> dict[str, Any]:
    """요청 해석 페이크(운영은 로컬 AI가 한다)."""
    t = text
    intent = "collect" if re.search(r"모아|담아", t) else ("match" if "이 공고" in t else "find")
    own = "own" if re.search(r"내가 만든|내 작업|지원할", t) else ("all" if re.search(r"참고 자료도|참고자료도|전부", t) else "unspecified")
    topic = None
    m = re.search(r"(학교 축제|졸업프로젝트|포트폴리오|장학금)", t)
    if m:
        topic = m.group(1)
    target = re.search(r"[‘'\"]([^’'\"]+)[’'\"]", t)
    q = re.sub(r"(찾아줘|모아줘|에 모아줘|을|를|내가 만든|파일만|관련 자료|에서)", " ", t).strip()
    return {"intent": intent, "query": (topic or "") if intent == "collect" else (topic or q), "topic": topic if intent == "collect" else None, "ownership": own,
            "target_roll_name": target.group(1) if target else None, "data_scope": {}}


class App:
    """시나리오 DSL: given_* → when_* → then_*."""

    def __init__(self, tmp: Path, topics: dict[str, list[str]] | None = None, ocr: Any = None) -> None:
        self.topic_cat = topic_categories(topics or {})
        self.ai = ScriptedAi(profiles=scripted_profile(topics or {}), postings=scripted_posting, intents=scripted_intent,
                             categories=scripted_category(topics or {}, self.topic_cat))
        self.clock = FixedClock()
        self.c: Container = build_container(test_deps(tmp, self.ai, self.clock, ocr=ocr or (lambda data: ([], (1, 1)))))
        self.w = Worker(self.c)
        self.c.ai_control.refresh()

    # ─────────────── given ───────────────
    def put_text(self, text: str, key: str | None = None, rid: str | None = None, channel: str = "text") -> dict[str, Any]:
        r = self.c.capture.execute(rid or str(uuid.uuid4()), [CaptureItem(key or "k", "text", channel, text=text)])[0]
        assert r.status in ("saved", "existing"), r
        return r.to_dict()

    def put_file(self, name: str, data: bytes, rid: str | None = None, key: str = "f", channel: str = "drop", document_id: str | None = None) -> dict[str, Any]:
        r = self.c.capture.execute(rid or str(uuid.uuid4()), [CaptureItem(key, "file", channel, filename=name, chunks=[data], document_id=document_id)])[0]
        return r.to_dict()

    def settle(self) -> int:
        self.c.ai_control.refresh()
        return self.w.drain(2000)

    # ─────────────── 조회 도우미 ───────────────
    def q(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        with self.c.deps.db.read() as tx:
            return tx.q(sql, *a)

    def val(self, sql: str, *a: Any) -> Any:
        with self.c.deps.db.read() as tx:
            return tx.val(sql, *a)

    def counts(self) -> dict[str, int]:
        return {t: self.val(f"SELECT COUNT(*) FROM {t}") for t in ("blobs", "documents", "versions", "captures", "memberships", "rolls")}

    def roll_named(self, name: str) -> dict[str, Any] | None:
        """이름이 같은 통. 2026-12-10부터 세부 주제는 통이 아니라 태그라, 시험 주제 이름이면 그 주제가 배정된 고정 카테고리 통."""
        r = self.q("SELECT * FROM rolls WHERE name=? AND deleted_at IS NULL", name)
        if not r and name in self.topic_cat:
            r = self.q("SELECT * FROM rolls WHERE id=?", f"cat_{self.topic_cat[name]}")
        return r[0] if r else None

    def members(self, roll_id: str) -> list[str]:
        return [r["document_id"] for r in self.q("SELECT document_id FROM memberships WHERE roll_id=? AND state IN ('auto','confirmed') ORDER BY document_id", roll_id)]

    def run(self, text: str | None = None, key: str | None = None, **kw: Any) -> dict[str, Any]:
        r = self.c.runs.start(key or str(uuid.uuid4()), text, **kw)
        self.w.drain(50)
        return self.c.runs.get(r["run_id"])


def tok(app, cid):
    """변경점 화면이 받은 비교 확인값(버전 쌍·추출 세대) — 최신본 확정에 필수."""
    return app.c.version_candidates.get(cid)["token"]
