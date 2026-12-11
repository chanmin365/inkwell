"""구조 추출·작업 큐·AI 단계(R02, R10) — 워커가 호출하는 유스케이스.

단계: url → extract → (embed, profile) → classify. 독립 단계는 따로 임대된다.
같은 단계·입력 지문(fingerprint)은 UNIQUE라 다시 넣어도 중복 효과가 없다.
AI 단계는 모델이 준비되지 않으면 paused가 되고, 이미 만든 색인으로 검색은 계속된다.
"""
from __future__ import annotations

import re
import time
from datetime import timedelta
from typing import Any

import numpy as np

from inkwell.extraction.domain import finalize_summary, is_title_like, merge_profiles, pick_evidence, plan_chunks, summary_ok
from inkwell.classification.domain import DocTopics, TopicClaim, TopicRoll, assign_rolls, explicit_references, grounded, inferred_same_topic, merge_same_center, split_different, tag_pairs, used_as_modifier, weak_members, word_fragment
from inkwell.rolls.domain import ClassifierProposal, MembershipView, plan_reclassify
from inkwell.shared.app import Deps, dumps, loads
from inkwell.shared.kernel import Evidence, Locator, NotInScope, compact, norm_text, normalize_name
from inkwell.versions.domain import Identity, judge_version

AI_STAGES = {"embed", "profile", "summary", "topic"}
# 실측(2026-12-06): 맥 Ollama가 gpt-oss를 context_length 4096 토큰으로 올린다. 입력+추론+출력이 이 안에 들어가야
# JSON이 잘리지 않는다(finish=length). 한국어·영어 혼합 기준 대략 1토큰≈1.5~2자로 잡아 여유를 둔다.
QUICK_CHARS = 2500  # 빠른 요약+대표 주제(호출 한 번)에 쓰는 앞부분 글자 수. 2026-12-08: 짧은 번호 근거로 바꾸고 4000→2500(입력+출력이 4096 토큰 안에)
TOPIC_CHARS = 1500  # 빠른 분류(대표 주제)에 쓰는 앞부분 글자 수(제목 + 첫 부분이면 큰 주제는 충분, 짧을수록 빠름)(그보다 긴 문서는 ‘빠른 요약 · 일부 구간 기준’)
PROFILE_CHUNK_CHARS = 2500  # 묶음 하나 = 모델 호출 하나(지시문 + 본문 + 추론 + JSON 출력이 4096 토큰 안에)
PROFILE_MAX_CALLS = 160  # 묶음마다 큐로 돌아가 다른 요약을 막지 않으므로 상한을 넉넉히(약 40만 자). 넘으면 앞·뒤 포함, 빠진 범위 표시
# 정렬 키 = 단계 순서×2 + (열람 중 우선이면 0, 아니면 1). 우선순위는 **같은 단계 안에서만** 앞당긴다.
# 실측: 우선순위를 단계보다 앞에 두었더니 열람 중인 자료의 긴 분석 묶음이 새 자료의 추출·요약을 계속 앞질렀다.
# 분류(classify)는 AI를 부르지 않아 순식간이므로 추출과 같은 맨 앞(다른 자료의 긴 분석 뒤로 밀리지 않게).
# 2026-12-08: 빠른 요약(=첫 분류, summary)은 다른 자료의 전체 분석·임베딩보다 앞. 지금 열어 둔 자료(priority<5)의 빠른 요약은 맨 앞.
STAGE_ORDER = ("(CASE WHEN j.priority < 5 AND j.stage IN ('summary','topic') THEN -1 ELSE "
               "(CASE j.stage WHEN 'extract' THEN 0 WHEN 'url' THEN 0 WHEN 'classify' THEN 0 WHEN 'topic' THEN 3 WHEN 'summary' THEN 3 WHEN 'profile' THEN 9 WHEN 'embed' THEN 12 ELSE 15 END)"
               " + (CASE WHEN j.priority < 5 THEN 0 WHEN j.priority = 5 THEN 1 ELSE 2 END) END)")  # 6 이상 = 전체 재분류 같은 배경 작업
TYPE_OF = {"pdf": "pdf", "image": "image", "xlsx": "sheet", "csv": "sheet", "pptx": "slide", "docx": "doc", "hwp": "doc", "hwpx": "doc",
           "text": "memo", "md": "memo", "code": "code", "url": "url", "subtitle": "video"}


class AiPaused(Exception):
    pass


def enqueue(tx: Any, d: Deps, version_id: str, stage: str, fingerprint: str, priority: int = 5, request_id: str | None = None) -> None:
    """request_id: 이 작업이 속한 분류 요청(CAT22). 명시적 요청에서 시작했거나 그 파생 작업이면 그 id, 자동 처리면 None."""
    now = d.now()
    tx.x("INSERT OR IGNORE INTO jobs(id, version_id, stage, fingerprint, status, created_at, updated_at, priority, request_id) VALUES (?,?,?,?,?,?,?,?,?)",
         d.ids.new("job"), version_id, stage, fingerprint, "queued", now, now, priority, request_id)


def known_roll_names(tx: Any) -> list[str]:
    """모델에게 알려 줄 기존 통 이름: 자료가 들어 있는 주제 통만(비어서 숨긴 세부 통 이름이 다시 퍼지지 않게)."""
    return [r["name"] for r in tx.q("SELECT DISTINCT r.name FROM rolls r JOIN memberships m ON m.roll_id=r.id JOIN documents d ON d.id=m.document_id "
                                    "WHERE r.kind='topic' AND r.deleted_at IS NULL AND m.state IN ('auto','confirmed') AND d.visibility='active'")]


def known_for(tx: Any, document_id: str, since: str | None = None) -> list[str]:
    """대표 주제를 맞춰 볼 기존 통 이름: 다른 자료가 들어 있는 통만(이 자료 혼자 있던 예전 통이 자기를 붙잡지 않게).
    since(전체 다시 분류 시작 시각)가 있으면 예전 기준의 자동 통 이름에 끌려가지 않도록, 사용자가 이름 붙인 통과
    이번 재분류에서 이미 새 기준으로 분석을 마친 자료가 든 통만 알려 준다.
    실측(12-07): 축제 자료 두 건이 서로의 예전 통 ‘음향 대여’를 알려 받아 계속 그 이름을 썼다."""
    sql = ("SELECT DISTINCT r.name FROM rolls r JOIN memberships m ON m.roll_id=r.id JOIN documents d ON d.id=m.document_id "
           "LEFT JOIN version_profiles p ON p.version_id=d.current_version_id "
           "WHERE r.kind='topic' AND r.deleted_at IS NULL AND m.state IN ('auto','confirmed') AND d.visibility='active' AND d.id<>?")
    if since is None:
        return [r["name"] for r in tx.q(sql, document_id)]
    return [r["name"] for r in tx.q(sql + " AND (r.user_named=1 OR m.state='confirmed' OR (p.profiled=1 AND p.created_at>=?))", document_id, since)]


def ai_items(tx: Any, vid: str, gen: int, with_ctx: bool = False) -> list[dict[str, str]]:
    """모델에 줄 본문 조각. 발표자료는 도형마다 구간이 생겨(실측 362구간) 슬라이드 한 장을 한 조각으로 묶는다(근거는 그 슬라이드 첫 구간)."""
    out: list[dict[str, Any]] = []
    for r in tx.q("SELECT id, raw_text, parent_context, locator FROM segments WHERE version_id=? AND generation=? ORDER BY ordinal", vid, gen):
        loc = loads(r["locator"], {}) or {}
        text = ((r["parent_context"] + " · ") if with_ctx and r["parent_context"] else "") + r["raw_text"]
        slide = loc.get("slide") if loc.get("kind") == "slide" else None
        if slide is not None and out and out[-1]["slide"] == slide and len(out[-1]["text"]) < 1500:
            out[-1]["text"] += " / " + text
        else:
            out.append({"id": r["id"], "text": (f"(슬라이드 {slide}) " if slide is not None else "") + text, "slide": slide})
    return [{"id": o["id"], "text": o["text"]} for o in out]


def ai_states(tx: Any, version_id: str) -> dict[str, Any]:
    """화면 상태: 요약(대기 중/요약 중/빠른 요약/전체 요약/실패)과 분류(분류 대기/미분류/분류됨)를 서버가 판정한다."""
    jobs, attempts = {}, {}
    for r in tx.q("SELECT stage, status, attempts FROM jobs WHERE version_id=? ORDER BY created_at", version_id):
        jobs[r["stage"]] = r["status"]  # 같은 단계의 마지막 작업
        attempts[r["stage"]] = r["attempts"]
    # 자동 재시도(30초 뒤, 3번까지)가 남은 실패는 아직 진행 중으로 본다. 다 쓰면 ‘분석 실패 · 재시도’.
    for k, st in list(jobs.items()):
        if st == "retryable_error" and (attempts[k] or 0) < 3:
            jobs[k] = "queued"
    prof = tx.one("SELECT summary, summary_scope, profiled FROM version_profiles WHERE version_id=?", version_id) or {}
    pending = {"queued", "running", "paused"}
    sj = jobs.get("summary")
    if sj == "running":
        sstate = "running"  # 요약 중
    elif prof.get("summary"):
        sstate = "partial" if prof.get("summary_scope") == "partial" else "full"
    elif sj in ("queued", "paused") or jobs.get("extract") in pending:
        sstate = "queued"  # 대기 중
    elif sj == "retryable_error":
        sstate = "failed"
    else:
        sstate = "none"
    full_pending = any(jobs.get(k) in pending for k in ("profile", "extract", "classify", "topic", "summary"))
    failed = any(jobs.get(k) in ("retryable_error", "failed") for k in ("summary", "profile", "topic", "extract"))
    return {"summary_state": sstate, "summary_scope": prof.get("summary_scope"), "analysis_pending": bool(full_pending), "analysis_failed": failed and not full_pending,
            "quick_pending": jobs.get("summary") in pending or jobs.get("topic") in pending or jobs.get("extract") in pending}


class JobQueue:
    """작업 임대·완료. 임대가 만료된 running 작업은 다시 가져간다(워커 중단·재시작, T04)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def lease(self, stages: set[str] | None = None) -> dict[str, Any] | None:
        d = self.d
        now = d.now_dt()
        with d.db.uow() as tx:
            paused = tx.val("SELECT paused FROM ai_state WHERE id=1")
            # 단계 순서: 추출 → 요약 → 주제·참여 분석 → 임베딩 → 분류. 열람 중인 자료(priority -1)를 먼저.
            # 재시도 가능한 실패는 30초 뒤 최대 3번까지 자동으로 다시(같은 지문이라 중복 효과 없음)
            retry_before = (now - timedelta(seconds=30)).isoformat()
            rows = tx.q(f"SELECT j.* FROM jobs j WHERE j.status='queued' OR (j.status='running' AND j.lease_until < ?) OR (j.status='retryable_error' AND j.attempts < 3 AND j.updated_at < ?) "
                        f"ORDER BY {STAGE_ORDER}, j.created_at, j.id LIMIT 50", now.isoformat(), retry_before)
            for j in rows:
                if stages and j["stage"] not in stages:
                    continue
                if paused and j["stage"] in AI_STAGES:
                    continue
                n = tx.x("UPDATE jobs SET status='running', attempts=attempts+1, lease_until=?, updated_at=?, started_at=? WHERE id=? AND (status IN ('queued','retryable_error') OR (status='running' AND lease_until < ?))",
                         (now + timedelta(seconds=d.settings.lease_seconds)).isoformat(), now.isoformat(), now.isoformat(), j["id"], now.isoformat())
                if n:
                    return tx.one("SELECT * FROM jobs WHERE id=?", j["id"])
        return None

    def finish(self, job_id: str, status: str, error_code: str | None = None, detail: Any = None) -> None:
        with self.d.db.uow() as tx:
            tx.x("UPDATE jobs SET status=?, error_code=?, detail=?, lease_until=NULL, updated_at=?, attempts=CASE WHEN ?='queued' THEN 0 ELSE attempts END WHERE id=?",
                 status, error_code, dumps(detail) if detail is not None else None, self.d.now(), status, job_id)

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        with self.d.db.read() as tx:
            sql = ("SELECT j.*, d.title, d.id AS document_id, v.format, v.original_name FROM jobs j JOIN versions v ON v.id=j.version_id "
                   "JOIN documents d ON d.id=v.document_id WHERE d.visibility='active'")
            rows = tx.q(sql + (" AND j.status=?" if status else "") + " ORDER BY j.updated_at DESC LIMIT 500", *([status] if status else []))
            for r in rows:
                r["detail"] = loads(r["detail"])
            return rows

    def retry(self, job_id: str) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            j = tx.one("SELECT * FROM jobs WHERE id=?", job_id)
            if not j:
                raise NotInScope("작업을 찾지 못했어요")
            if j["status"] == "succeeded":
                return j  # 이미 성공한 같은 입력은 중복 적용하지 않음
            tx.x("UPDATE jobs SET status='queued', error_code=NULL, updated_at=? WHERE id=?", self.d.now(), job_id)
            return tx.one("SELECT * FROM jobs WHERE id=?", job_id)

    def resume_paused(self) -> int:
        with self.d.db.uow() as tx:
            return tx.x("UPDATE jobs SET status='queued', updated_at=? WHERE status='paused' AND COALESCE(error_code,'') NOT IN ('in_trash','in_folder')", self.d.now())


class StageRunner:
    """작업 한 건을 실행한다. 실패는 상태값으로 남기고 원본은 건드리지 않는다."""

    def __init__(self, deps: Deps, queue: JobQueue) -> None:
        self.d = deps
        self.q = queue

    def run(self, job: dict[str, Any]) -> str:
        fn = getattr(self, f"_stage_{job['stage']}", None)
        try:
            with self.d.db.read() as tx:
                vis = tx.val("SELECT d.visibility FROM versions v JOIN documents d ON d.id=v.document_id WHERE v.id=?", job["version_id"])
            if vis is None:
                self.q.finish(job["id"], "unsupported", "gone")
                return "unsupported"
            if vis == "folded":
                # 폴더 카드로 묶인 자료: 낱개 자료로 분석하지 않는다(폴더를 되돌리면 다시 줄을 선다)
                self.q.finish(job["id"], "paused", "in_folder", {"reason": "폴더로 묶인 파일이라 낱개 분석을 하지 않아요"})
                return "paused"
            if vis == "trash" and job["stage"] in AI_STAGES:
                # 휴지통 자료에 로컬 AI 시간을 쓰지 않는다(복원하면 다시 줄을 선다). 추출은 그대로 해 둔다.
                self.q.finish(job["id"], "paused", "in_trash", {"reason": "휴지통 자료라 AI 분석을 미뤘어요"})
                return "paused"
            t0 = time.monotonic()
            pin = getattr(self.d.ai, "pin", None)
            if pin and job["stage"] in (AI_STAGES - {"embed"}) | {"classify"}:
                with pin() as ai:  # 작업 하나는 시작할 때의 모델로 끝까지(모드를 바꿔도 섞이지 않음)
                    status, code, detail = fn(job) if fn else ("unsupported", "unknown_stage", None)
                    detail = {**(detail if isinstance(detail, dict) else {}), "ai": ai.name}
            else:
                status, code, detail = fn(job) if fn else ("unsupported", "unknown_stage", None)
            # 처리 시간(대기 시간은 started_at - created_at). 모델 응답 시간과 대기열 대기를 나눠 보려고 남긴다.
            detail = {**(detail if isinstance(detail, dict) else {}), "run_ms": round((time.monotonic() - t0) * 1000)}
        except AiPaused as e:
            status, code, detail = "paused", "ai_not_ready", {"reason": str(e)}
        except Exception as e:  # noqa: BLE001 — 같은 입력으로 다시 시도할 수 있는 실패
            status, code, detail = "retryable_error", type(e).__name__, {"reason": str(e)[:300]}
            if type(e).__name__ == "ChatGptError":
                # 로그인 만료·한도·권한·인터넷: 멈춰 두고(무한 반복 없음) 재연결·한도 해제 뒤 이 작업만 이어서. 형식 오류·끊김은 제한된 재시도
                k = e.kind  # type: ignore[attr-defined]
                status = "retryable_error" if k in ("stream", "invalid") else "paused"
                code, detail = f"cloud_{k}", {"reason": e.message}  # type: ignore[attr-defined]
            if job["attempts"] >= 5:
                status = "retryable_error"
        self.q.finish(job["id"], status, code, detail)
        if job["stage"] in ("summary", "profile", "topic") and status in ("retryable_error", "failed") and job["attempts"] >= 3:
            # 자동 재시도를 다 쓴 요약·분석 실패: 요약 없이 추출 본문으로 카테고리를 판단하도록 분류 작업을 한 번 둔다(판단 대기에 묶이지 않게)
            with self.d.db.uow() as tx:
                enqueue(tx, self.d, job["version_id"], "classify", f"{job['version_id']}:after-{job['stage']}-failed:{job['fingerprint']}", request_id=job.get("request_id"))
        if job["stage"] in AI_STAGES or job["stage"] == "extract":
            self._roll_up_status(job["version_id"])
        return status

    def _roll_up_status(self, vid: str) -> None:
        with self.d.db.uow() as tx:
            jobs = {r["stage"]: r["status"] for r in tx.q("SELECT stage, status FROM jobs WHERE version_id=? ORDER BY updated_at", vid)}
            ai = [jobs[s] for s in ("summary", "profile", "embed") if s in jobs]
            if ai:
                st = "succeeded" if all(x == "succeeded" for x in ai) else ("paused" if "paused" in ai else ("running" if any(x in ("queued", "running") for x in ai) else ai[0]))
                tx.x("UPDATE versions SET ai_status=? WHERE id=?", st, vid)

    # ─────────────── 단계: 추출 ───────────────
    def _load(self, tx: Any, vid: str) -> tuple[dict[str, Any], bytes | None]:
        v = tx.one("SELECT * FROM versions WHERE id=?", vid)
        if v["blob_id"]:
            b = tx.one("SELECT storage_key FROM blobs WHERE id=?", v["blob_id"])
            return v, self.d.blobs.read(b["storage_key"])
        return v, None

    def _stage_extract(self, job: dict[str, Any]) -> tuple[str, str | None, Any]:
        d = self.d
        with d.db.read() as tx:
            v, data = self._load(tx, job["version_id"])
        if data is None:
            return "needs_input", "no_body", {"reason": "본문이 없어요"}
        if v["format"] == "url":
            res = d.parsers.parse_html(data.decode("utf-8", "replace"))
        else:
            res = d.parsers.parse(v["format"], data, v["original_name"] or "")
        self._write_segments(job["version_id"], res, job.get("request_id"))
        return res.status, None if res.status == "succeeded" else res.status, {"reason": res.reason, "coverage": res.coverage}

    def _write_segments(self, vid: str, res: Any, rq: str | None = None) -> None:
        d = self.d
        now = d.now()
        with d.db.uow() as tx:
            v = tx.one("SELECT * FROM versions WHERE id=?", vid)
            gen = (v["index_generation"] or 0) + 1
            # 새 세대에 색인을 만든 뒤 준비된 세대로 전환(R02-3)
            for i, s in enumerate(res.segments, 1):
                tx.insert("segments", {
                    "id": d.ids.new("seg"), "version_id": vid, "stable_key": s.stable_key, "kind": s.kind, "ordinal": i, "raw_text": s.text,
                    "norm_text": norm_text(s.text), "compact_text": compact(s.text + " " + (s.context or "")), "parent_context": s.context,
                    "locator": dumps(s.locator.to_dict()), "cells": dumps(s.cells) if s.cells else None, "generation": gen,
                })
            tx.x("DELETE FROM segments WHERE version_id=? AND generation<?", vid, gen)
            tx.x("DELETE FROM image_features WHERE version_id=?", vid)
            for img in res.images:
                vf = d.parsers.visual(img.data)
                if vf:
                    tx.insert("image_features", {"id": d.ids.new("img"), "version_id": vid, "locator": dumps(img.locator.to_dict()), "dhash": vf.dhash,
                                                 "hist": vf.hist, "colors": dumps(vf.colors), "has_text": int(img.has_text)})
                    for c in vf.colors:
                        tx.x("INSERT OR IGNORE INTO facets(document_id, facet, value, source) VALUES (?,?,?,?)", v["document_id"], "color", c, "parser")
            # 교정(Override)은 같은 stable_key에 다시 적용, 못 찾으면 ‘위치 재확인 필요’
            keys = {r["stable_key"] for r in tx.q("SELECT stable_key FROM segments WHERE version_id=?", vid)}
            for o in tx.q("SELECT id, stable_key FROM overrides WHERE version_id=? AND target='segment'", vid):
                tx.x("UPDATE overrides SET needs_relocation=? WHERE id=?", 0 if o["stable_key"] in keys else 1, o["id"])
            tx.x("UPDATE versions SET index_generation=?, text_status=?, coverage=? WHERE id=?", gen, res.status,
                 dumps({**res.coverage, "reason": res.reason, **({"sheets": res.meta["sheets"]} if res.meta.get("sheets") else {})}), vid)
            tx.x("INSERT OR IGNORE INTO facets(document_id, facet, value, source) VALUES (?,?,?,?)", v["document_id"], "type", TYPE_OF.get(res.format, res.format), "parser")
            if res.title and tx.val("SELECT kind FROM documents WHERE id=?", v["document_id"]) == "url":
                tx.x("UPDATE documents SET title=? WHERE id=?", res.title[:120], v["document_id"])
            issued = _issued_date(res)
            if issued:
                tx.x("UPDATE versions SET issued_at=? WHERE id=? AND issued_at IS NULL", issued, vid)
            if res.segments:
                from inkwell.versions.application import detect_revisions
                detect_revisions(tx, d, vid)  # 수정본 후보는 추출 직후(AI를 기다리지 않음)
                enqueue(tx, d, vid, "summary", f"{vid}:{gen}", request_id=rq)  # 빠른 요약 + 대표 주제를 호출 한 번으로(→ 바로 필름통). 임베딩·전체 분석은 그 뒤
                enqueue(tx, d, vid, "embed", f"{vid}:{gen}")
                enqueue(tx, d, vid, "profile", f"{vid}:{gen}", request_id=rq)
            else:
                enqueue(tx, d, vid, "classify", f"{vid}:{gen}", request_id=rq)
            tx.x("UPDATE versions SET ai_status=? WHERE id=?", "queued" if res.segments else "succeeded", vid)

    # ─────────────── 단계: 링크 본문 수집 ───────────────
    def _stage_url(self, job: dict[str, Any]) -> tuple[str, str | None, Any]:
        d = self.d
        from inkwell.versions.domain import normalize_url  # 순수 함수

        with d.db.read() as tx:
            v = tx.one("SELECT * FROM versions WHERE id=?", job["version_id"])
        url = v["body_text"] or v["source_id"]
        if re.search(r"(youtube\.com/watch|youtu\.be/|youtube\.com/shorts)", url or ""):
            with d.db.uow() as tx:
                tx.x("UPDATE versions SET text_status='partial', ai_status='succeeded', coverage=? WHERE id=?",
                     dumps({"reason": "자막 미확보 · VTT/SRT를 같은 자료에 넣으면 시점이 연결돼요"}), v["id"])
                tx.x("INSERT OR IGNORE INTO facets VALUES (?,?,?,?)", v["document_id"], "type", "video", "parser")
            return "partial", "no_transcript", {"reason": "자막 미확보"}
        try:
            got = d.fetcher.fetch(url)
        except Exception as e:  # 오프라인·차단: 링크는 이미 보관됨
            with d.db.uow() as tx:
                if not v["blob_id"]:
                    tx.x("UPDATE versions SET text_status='needs_input', coverage=? WHERE id=?", dumps({"reason": f"본문 미확보 · {e}"}), v["id"])
            return "needs_input", "fetch_failed", {"reason": str(e)}
        if got.status >= 400 or not got.body:
            with d.db.uow() as tx:
                tx.x("UPDATE versions SET text_status='needs_input', coverage=? WHERE id=?", dumps({"reason": f"본문 미확보 · HTTP {got.status}"}), v["id"])
            return "needs_input", "http_error", {"status": got.status}
        blob = d.blobs.put_bytes(got.body)
        now = d.now()
        new_text = compact(d.parsers.parse_html(got.body.decode("utf-8", "replace")).segments and " ".join(s.text for s in d.parsers.parse_html(got.body.decode("utf-8", "replace")).segments) or "")
        with d.db.uow() as tx:
            b = tx.one("SELECT id FROM blobs WHERE sha256=?", blob.sha256)
            bid = b["id"] if b else d.ids.new("blob")
            if not b:
                tx.insert("blobs", {"id": bid, "sha256": blob.sha256, "size": blob.size, "mime": "text/html", "storage_key": blob.storage_key, "created_at": now})
            cur = tx.one("SELECT * FROM versions WHERE id=?", v["id"])
            if not cur["blob_id"]:
                tx.x("UPDATE versions SET blob_id=?, ext='.html' WHERE id=?", bid, v["id"])
                enqueue(tx, d, v["id"], "extract", f"{v['id']}:{blob.sha256}")
                return "succeeded", None, None
            old_text = compact(" ".join(r["raw_text"] for r in tx.q("SELECT raw_text FROM segments WHERE version_id=? ORDER BY ordinal", v["id"])))
            if cur["blob_id"] == bid or old_text == new_text:
                return "succeeded", None, {"reason": "같은 본문(재수집)"}
            # 같은 소스 ID에서 본문 변경 확인 → 새 버전(R04 ②)
            nid = d.ids.new("ver")
            tx.insert("versions", {"id": nid, "document_id": v["document_id"], "blob_id": bid, "source_id": cur["source_id"], "predecessor_id": cur["id"],
                                   "created_at": now, "ext": ".html", "mime": "text/html", "format": "url", "body_text": url, "order_basis": "explicit"})
            tx.x("UPDATE documents SET current_version_id=?, revision=revision+1 WHERE id=?", nid, v["document_id"])
            tx.x("UPDATE captures SET version_id=? WHERE document_id=? AND captured_at>=? AND version_id=?", nid, v["document_id"], job["created_at"], cur["id"])
            enqueue(tx, d, nid, "extract", f"{nid}:{blob.sha256}")
        return "succeeded", None, {"reason": "본문이 바뀌어 새 버전을 만들었어요"}

    # ─────────────── 단계: 의미 색인 ───────────────
    def _stage_embed(self, job: dict[str, Any]) -> tuple[str, str | None, Any]:
        d = self.d
        from inkwell.search.semantic_index import embedder_of
        from inkwell.search.semantic_index import SemanticIndex
        e = embedder_of(d)  # 로컬 ONNX 임베더(Ollama·구독 토큰 안 씀)
        if not e.ready():
            raise AiPaused("로컬 임베더가 준비되지 않았어요 · 키워드 검색은 계속돼요")
        with d.db.read() as tx:
            v = tx.one("SELECT * FROM versions WHERE id=?", job["version_id"])
            segs = tx.q("SELECT id, raw_text, parent_context FROM segments WHERE version_id=? AND generation=? ORDER BY ordinal", v["id"], v["index_generation"])
        try:
            SemanticIndex(d).write(segs, e)  # 지금 임베더의 index_id로만 저장(다른 모델 벡터와 섞지 않음)
        except Exception as ex:
            if type(ex).__name__ in ("AiUnavailable", "EmbedderUnavailable"):
                raise AiPaused(str(ex)) from ex
            raise
        return "succeeded", None, {"segments": len(segs), "index": e.index_id}

    # ─────────────── 단계: 요약·태그·참여·기술(로컬 AI) ───────────────
    def _stage_profile(self, job: dict[str, Any]) -> tuple[str, str | None, Any]:
        d = self.d
        with d.db.read() as tx:
            v = tx.one("SELECT * FROM versions WHERE id=?", job["version_id"])
            doc = tx.one("SELECT * FROM documents WHERE id=?", v["document_id"])
            groups = ai_items(tx, v["id"], v["index_generation"], with_ctx=True)
            segs = tx.q("SELECT id, raw_text FROM segments WHERE version_id=? AND generation=? ORDER BY ordinal", v["id"], v["index_generation"])
            since = job["fingerprint"].split(":", 1)[1] if job["fingerprint"].startswith("reclass-all:") else None
            known = known_for(tx, v["document_id"], since)
        # 긴 문서도 끝까지: 호출 예산 크기로 나누되, 한 번 임대에 묶음 하나만 처리하고 결과를 저장한다.
        # 묶음 사이에 작업을 큐로 돌려보내므로 새로 올린 자료의 빠른 요약(우선순위가 더 높음)이 끼어들 수 있다.
        plan = plan_chunks(groups, budget=PROFILE_CHUNK_CHARS, max_calls=PROFILE_MAX_CALLS)
        with d.db.read() as tx:
            saved = {r["idx"]: r["part"] for r in tx.q("SELECT idx, part FROM profile_parts WHERE job_id=?", job["id"])}
        todo = next((i for i in range(len(plan.chunks)) if i not in saved), None)
        if todo is not None:
            part: Any = None
            try:
                part = d.ai.profile({"title": doc["title"], "segments": plan.chunks[todo].items}, known)
            except Exception as e:
                if type(e).__name__ == "AiUnavailable":
                    raise AiPaused(str(e)) from e
                if job["attempts"] < 3:
                    raise  # 30초 뒤 자동 재시도. 진행 중 실패한 AI 결과는 완료 처리하지 않음(R10)
                # 같은 묶음이 3번 실패하면 그 묶음만 건너뛰고 '일부 구간 기준'으로 표시한다(전체로 꾸미지 않음)
            with d.db.uow() as tx:
                tx.x("INSERT OR REPLACE INTO profile_parts VALUES (?,?,?,?)", job["id"], todo, dumps(part) if part is not None else None, d.now())
            saved[todo] = dumps(part) if part is not None else None
            if len(saved) < len(plan.chunks):
                return "queued", None, {"progress": f"{len(saved)}/{len(plan.chunks)}"}
        parts = [loads(saved[i]) for i in range(len(plan.chunks)) if saved.get(i)]
        failed = [plan.chunks[i] for i in range(len(plan.chunks)) if not saved.get(i)]
        plan.skipped = sorted(plan.skipped + [(c.first, c.last) for c in failed])
        plan.chunks = [c for i, c in enumerate(plan.chunks) if saved.get(i)]
        prof = merge_profiles(parts)
        ai_cov = plan.coverage()
        items = [{"id": s["id"], "text": s["raw_text"]} for s in segs]
        with d.db.read() as tx:
            existing = tx.one("SELECT summary, summary_scope, summary_evidence, topics, profiled FROM version_profiles WHERE version_id=?", v["id"])
        # 대표 주제: 전체 분석이 끝나면 빠른 분류의 대표 주제와 전체 묶음의 주제 후보를 함께 놓고 다시 정한다(2026-12-08).
        # 빠른 분류가 비었거나 앞부분만 보고 좁게 정한 경우도 여기서 바로잡고, 분류(classify)가 기존 자동 소속을 다시 평가한다.
        # 빠른 분류 이름을 후보 맨 앞에 둬서 근거가 같으면 그대로 유지된다(통이 오락가락하지 않게). '다시 분류'·전체 재분류는 빠른 분류를 보지 않는다.
        quick_main = None if job["fingerprint"].startswith("reclass") or not existing else next((t for t in loads(existing["topics"], []) if t.get("main")), None)
        cands = ([quick_main] if quick_main else []) + [t for t in prof["topics"] if not quick_main or normalize_name(t["name"]) != normalize_name(quick_main["name"])]
        if cands:
            with d.db.read() as tx:
                kn = known_for(tx, v["document_id"], job["fingerprint"].split(":", 1)[1] if job["fingerprint"].startswith("reclass-all:") else None)
            cands = [{**t, "main": i == 0} for i, t in enumerate(cands)]
            decided = self._decide_primary(doc["title"], (existing or {}).get("summary") or prof.get("summary") or "", cands, kn, always=True)
            main_name = next((t["name"] for t in decided if t.get("main")), "")
            body = " ".join(it["text"] for it in items)
            # 전체 분석은 본문에 낱말로 쓰인 주제로만 대표 주제를 바꾼다. 기존 통 이름에 끌려(‘자바섬’→‘Java’, ‘단백질’→‘음식’)
            # 본문에 없는 이름으로 옮기면 올린 순서에 따라 통이 달라진다. 기준은 빠른 분류, 전체 재분류에서는 직전 대표 주제
            # (재분류는 직전 주제를 후보 목록에 넣지 않아 통은 새로 짜일 수 있다).
            anchor = quick_main or (next((t for t in loads(existing["topics"], []) if t.get("main")), None) if existing else None)
            if anchor and is_title_like(anchor["name"], doc["title"]):
                anchor = None  # 예전 분석이 제목을 대표 주제로 남겼으면 기준으로 삼지 않는다(실측: 미분류가 그대로 굳음)
            others = [t["name"] for t in decided if not t.get("main")] + list(prof.get("tags") or [])
            # 다시 분석해도 같은 자료가 통을 오가지 않도록: 제목을 그대로 옮긴 이름, 기존 대표 주제를 더 좁힌 이름(끝이 같은 더 긴 이름,
            # ‘식물’→‘다육식물’)으로도 바꾸지 않는다(실측: 전체 재분류에서 모델이 제목·좁은 이름을 내 통이 갈라짐).
            na, nm = normalize_name(anchor["name"]) if anchor else "", normalize_name(main_name)
            if anchor and na != nm and (not grounded(main_name, body) or used_as_modifier(main_name, others)
                                        or is_title_like(main_name, doc["title"]) or (nm.endswith(na) and grounded(anchor["name"], body))):
                decided = [{**anchor, "main": True}] + [{**t, "main": False} for t in decided if normalize_name(t["name"]) != normalize_name(anchor["name"])]
                main_name = anchor["name"]
            if word_fragment(main_name, others):  # 기준(직전 주제)마저 다른 주제 낱말의 조각이면(‘식물성 단백질’의 ‘식물’) 본문에 있는 다음 주제로
                alt = next((t for t in decided if not t.get("main") and grounded(t["name"], body) and not word_fragment(t["name"], [o for o in others if o != t["name"]])
                            and not is_title_like(t["name"], doc["title"])), None)
                if alt:
                    decided = [{**alt, "main": True}] + [{**t, "main": False} for t in decided if t is not alt]
                    main_name = alt["name"]
            if quick_main and normalize_name(quick_main["name"]) != normalize_name(main_name):
                prof["tags"] = list(dict.fromkeys([quick_main["name"]] + prof["tags"]))[:10]  # 바뀐 빠른 분류 이름은 세부 태그로
            prof["topics"] = decided
        # 요약: 짧은 문서는 빠른 요약이 곧 전체 요약이라 유지. 긴 문서는 묶음 요약들을 한국어 2~3문장 전체 요약으로 다시 쓴다.
        if existing and existing["summary_scope"] == "full" and summary_ok(existing["summary"]):
            summary, sum_ids, scope = existing["summary"], loads(existing["summary_evidence"], []), "full"
        else:
            sample = [ch.items[0] for ch in plan.chunks][:24]
            draft = " ".join(p.get("summary") or "" for p in parts).strip() or (existing or {}).get("summary") or ""
            summary, sum_ids = self._korean_summary(draft, sample if len(plan.chunks) > 1 else items[:60], items, rewrite=len(plan.chunks) > 1)
            scope = "partial" if ai_cov["ai_partial"] else "full"
            if summary is None and existing and existing["summary"]:
                summary, sum_ids, scope = existing["summary"], loads(existing["summary_evidence"], []), existing["summary_scope"]
        now = d.now()
        with d.db.uow() as tx:
            valid = {r["id"] for r in tx.q("SELECT id FROM segments WHERE version_id=?", v["id"])}
            # 모델이 낸 ID를 자료실에서 다시 확인(어댑터 검증에 더해 유스케이스에서 한 번 더)
            prof["topics"] = [t for t in prof["topics"] if t["segment_id"] in valid]
            prof["skills"] = [s for s in prof["skills"] if s["segment_id"] in valid]
            prof["roles"] = [r for r in prof["roles"] if r["segment_id"] in valid]
            tx.x("DELETE FROM version_profiles WHERE version_id=?", v["id"])
            tx.insert("version_profiles", {
                "version_id": v["id"], "title": prof["title"], "summary": summary, "summary_evidence": [x for x in sum_ids if x in valid],
                "summary_scope": scope if summary else None, "summary_at": now if summary else None, "profiled": 1,
                "topics": prof["topics"], "tags": prof["tags"], "ownership": prof["ownership"], "ownership_segment_id": prof["ownership_segment_id"],
                "ownership_quote": None, "skills": prof["skills"], "roles": prof["roles"], "entity": prof["entity"], "entity_segment_id": prof["entity_segment_id"],
                "model": d.ai.name, "created_at": now,
            })
            tx.x("DELETE FROM facets WHERE document_id=? AND source='ai'", v["document_id"])
            for t in prof["tags"]:
                tx.x("INSERT OR IGNORE INTO facets VALUES (?,?,?,?)", v["document_id"], "tag", t, "ai")
            if prof["entity"]:
                tx.x("INSERT OR IGNORE INTO facets VALUES (?,?,?,?)", v["document_id"], "entity", prof["entity"], "ai")
            cov = loads(tx.val("SELECT coverage FROM versions WHERE id=?", v["id"]), {}) or {}
            tx.x("UPDATE versions SET coverage=? WHERE id=?", dumps({**cov, **ai_cov}), v["id"])
            self._version_candidates(tx, v, prof)
            # 분류 작업 지문: 첫 분석은 버전·세대, '다시 분류'·재분석은 그 작업 지문을 덧붙인다.
            # 실측: 같은 지문이라 이미 끝난 분류로 처리돼 '다시 분류'를 눌러도 통에 들어가지 않았다.
            base = f"{v['id']}:{v['index_generation']}"
            enqueue(tx, d, v["id"], "classify", base if job["fingerprint"] == base else f"{base}:{job['fingerprint']}", request_id=job.get("request_id"))
        return ("partial" if ai_cov["ai_partial"] else "succeeded"), None, {"topics": [t["name"] for t in prof["topics"]], **ai_cov}

    def _decide_primary(self, title: str, summary: str, topics: list[dict[str, Any]], known: list[str], always: bool) -> list[dict[str, Any]]:
        """자료 전체(제목·요약·주제 후보)를 보고 대표 주제 하나를 정한다. 기존 통과 같은 큰 주제면 그 이름(표기 차이 포함).
        always=False면 모델 대표 주제가 기존 통 이름과 이미 같을 때 호출을 생략한다(빠른 분류 시간을 아끼려고)."""
        main = next((t for t in topics if t.get("main")), None)
        if not topics or (main and not always and normalize_name(main["name"]) in {normalize_name(k) for k in known}):
            return topics
        cands = list(dict.fromkeys(([main["name"]] if main else []) + [t["name"] for t in topics]))
        try:
            name = self.d.ai.decide_topic(title, summary or "", cands, known)
        except Exception as e:
            if type(e).__name__ == "AiUnavailable":
                raise AiPaused(str(e)) from e
            return topics  # 판단 호출이 실패하면 본문 분석의 대표 주제를 그대로
        if not name:
            return topics
        same = next((t for t in topics if normalize_name(t["name"]) == normalize_name(name)), None)
        new_main = {**(same or main or topics[0]), "name": name.strip(), "main": True}
        rest = [{**t, "main": False} for t in topics if normalize_name(t["name"]) != normalize_name(name)]
        return [new_main] + rest

    # ─────────────── 단계: 빠른 요약(한국어 2~3문장) ───────────────
    def _korean_summary(self, draft: str, window: list[dict[str, str]], all_items: list[dict[str, str]], first: dict[str, Any] | None = None,
                        rewrite: bool = False) -> tuple[str | None, list[str]]:
        """요약이 한국어·완결 문장이 아니면 한 번 보정한다. 보정해도 안 되면 None(완료 처리하지 않음).
        rewrite=True(여러 묶음 요약을 합칠 때)는 앞 묶음 문장만 남지 않도록 항상 전체를 다시 쓴다."""
        d = self.d
        cand = None if rewrite else finalize_summary(draft)
        ids = list((first or {}).get("segment_ids") or [])
        if not summary_ok(cand):
            try:
                fixed = d.ai.fix_korean(draft or " ".join(x["text"] for x in window)[:3000], window)
            except Exception as e:
                if type(e).__name__ == "AiUnavailable":
                    raise AiPaused(str(e)) from e
                raise
            cand = finalize_summary(fixed.get("summary"))
            ids = fixed.get("segment_ids") or ids
        if not summary_ok(cand):
            return None, []
        valid = {x["id"] for x in all_items}
        ids = [x for x in ids if x in valid] or pick_evidence(cand, window)
        return cand, ids

    def _stage_summary(self, job: dict[str, Any]) -> tuple[str, str | None, Any]:
        d = self.d
        with d.db.read() as tx:
            v = tx.one("SELECT * FROM versions WHERE id=?", job["version_id"])
            doc = tx.one("SELECT * FROM documents WHERE id=?", v["document_id"])
            items = ai_items(tx, v["id"], v["index_generation"])
            done = tx.one("SELECT summary_scope, profiled, topics FROM version_profiles WHERE version_id=?", v["id"])
            known = known_for(tx, v["document_id"])
        if done and done["profiled"] and done["summary_scope"] == "full" and not job["fingerprint"].startswith("redo:"):
            return "succeeded", None, {"reason": "전체 분석 요약이 이미 있음"}
        # 첫 분류도 같은 호출에서(전체 분석이 이미 대표 주제를 정했으면 요약만)
        want_topics = not (done and (done["profiled"] or any(t.get("main") for t in loads(done["topics"], []))))
        window, size = [], 0
        for it in items:
            if window and size + len(it["text"]) > QUICK_CHARS:
                break
            window.append({"id": it["id"], "text": it["text"][:QUICK_CHARS]})
            size += len(it["text"])
        total = sum(len(it["text"]) for it in items)
        scope = "full" if size >= total else "partial"
        try:
            first = d.ai.summarize(doc["title"], window, known if want_topics else None)
        except Exception as e:
            if type(e).__name__ == "AiUnavailable":
                raise AiPaused(str(e)) from e
            raise
        topics = [t for t in first.get("topics") or [] if t.get("segment_id")] if want_topics else []
        summary, ids = self._korean_summary(first.get("summary") or "", window, items, first)
        now = d.now()
        with d.db.uow() as tx:
            cur = tx.one("SELECT profiled, summary_scope, topics FROM version_profiles WHERE version_id=?", v["id"])
            if cur is None:
                tx.insert("version_profiles", {"version_id": v["id"], "title": None, "summary": summary, "summary_evidence": ids if summary else [], "summary_scope": scope if summary else None,
                                               "summary_at": now if summary else None, "profiled": 0, "topics": topics, "tags": [], "skills": [], "roles": [], "model": d.ai.name, "created_at": now})
            else:
                if summary and (job["fingerprint"].startswith("redo:") or not (cur["profiled"] and cur["summary_scope"] == "full" and scope == "partial")):
                    tx.x("UPDATE version_profiles SET summary=?, summary_evidence=?, summary_scope=?, summary_at=? WHERE version_id=?", summary, dumps(ids), scope, now, v["id"])
                if topics and not cur["profiled"]:
                    tx.x("UPDATE version_profiles SET topics=? WHERE version_id=?", dumps(topics), v["id"])
            if any(t.get("main") for t in topics):
                enqueue(tx, d, v["id"], "classify", f"{v['id']}:quick", request_id=job.get("request_id"))  # 첫 분류: 요약과 같은 호출의 대표 주제로 바로 필름통
        if summary is None:
            return "retryable_error", "summary_not_korean", {"reason": "한국어 완결 문장 요약을 만들지 못했어요", "topics": [t["name"] for t in topics]}
        return "succeeded", None, {"scope": scope, "window_chars": size, "total_chars": total, "items": len(window), "topics": [t["name"] for t in topics]}

    # ─────────────── 단계: 대표 주제(빠른 분류) ───────────────
    def _stage_topic(self, job: dict[str, Any]) -> tuple[str, str | None, Any]:
        """앞부분만 보고 대표 주제·세부 주제를 정해 곧바로 필름통에 넣는다(짧은 출력이라 빠름).
        실측(12-07): 전체 분석 뒤 분류는 29쪽 PDF에서 8.5분, 요약과 함께 정하면 10개 일괄 업로드에서 마지막 파일이 수 분 대기.
        전체 분석이 끝나도 여기서 정한 대표 주제는 유지한다(통이 오락가락하지 않게)."""
        d = self.d
        with d.db.read() as tx:
            v = tx.one("SELECT * FROM versions WHERE id=?", job["version_id"])
            doc = tx.one("SELECT * FROM documents WHERE id=?", v["document_id"])
            segs = [{"id": x["id"], "raw_text": x["text"]} for x in ai_items(tx, v["id"], v["index_generation"])]
            cur = tx.one("SELECT topics, profiled FROM version_profiles WHERE version_id=?", v["id"])
            known = known_for(tx, v["document_id"])
        if cur and cur["profiled"]:
            return "succeeded", None, {"reason": "전체 분석이 이미 있음"}
        window, size = [], 0
        for s_ in segs:
            if window and size + len(s_["raw_text"]) > TOPIC_CHARS:
                break
            window.append({"id": s_["id"], "text": s_["raw_text"][:TOPIC_CHARS]})
            size += len(s_["raw_text"])
        try:
            topics = d.ai.quick_topics(doc["title"], window, known)  # 기존 통 이름 맞추기(same_roll)까지 한 번의 호출로
        except Exception as e:
            if type(e).__name__ == "AiUnavailable":
                raise AiPaused(str(e)) from e
            raise
        topics = [t for t in topics if t.get("segment_id")]
        now = d.now()
        with d.db.uow() as tx:
            row = tx.one("SELECT profiled FROM version_profiles WHERE version_id=?", v["id"])
            if row is None:
                tx.insert("version_profiles", {"version_id": v["id"], "title": None, "summary": None, "summary_evidence": [], "summary_scope": None,
                                               "summary_at": None, "profiled": 0, "topics": topics, "tags": [], "skills": [], "roles": [], "model": d.ai.name, "created_at": now})
            elif not row["profiled"]:
                tx.x("UPDATE version_profiles SET topics=? WHERE version_id=?", dumps(topics), v["id"])
            if any(t.get("main") for t in topics):
                enqueue(tx, d, v["id"], "classify", f"{v['id']}:quick", request_id=job.get("request_id"))
        return "succeeded", None, {"topics": [t["name"] for t in topics], "window_chars": size}

    def _version_candidates(self, tx: Any, v: dict[str, Any], prof: dict[str, Any]) -> None:
        """R04 ③: 같은 업체·문서번호·대상·시기 단서가 맞지만 확정할 수 없으면 ‘수정본 후보’."""
        def ident(ver: dict[str, Any], p: dict[str, Any] | None) -> Identity:
            text = " ".join(r["raw_text"] for r in tx.q("SELECT raw_text FROM segments WHERE version_id=? LIMIT 40", ver["id"]))
            num = re.search(r"(?:견적\s*번호|문서\s*번호|No\.?)\s*[:#]?\s*([A-Z0-9\-]{3,})", text)
            period = re.search(r"(20\d{2})[.\-/년]\s*(\d{1,2})", text)
            b = tx.one("SELECT sha256 FROM blobs WHERE id=?", ver["blob_id"]) if ver["blob_id"] else None
            return Identity(b["sha256"] if b else ver["id"], ver["source_id"], (p or {}).get("entity"), num.group(1) if num else None,
                            (p or {}).get("title"), f"{period.group(1)}-{int(period.group(2)):02d}" if period else None)

        me = ident(v, prof)
        if not me.vendor:
            return
        for o in tx.q("SELECT v.*, p.entity, p.title AS ptitle FROM versions v JOIN documents d ON d.id=v.document_id AND d.current_version_id=v.id "
                      "JOIN version_profiles p ON p.version_id=v.id WHERE d.visibility='active' AND v.document_id<>?", v["document_id"]):
            rejected = tx.val("SELECT COUNT(*) FROM version_candidates WHERE old_document_id=? AND new_version_id IN (SELECT id FROM versions WHERE document_id=?) AND state='separated'",
                              o["document_id"], v["document_id"])
            j = judge_version(me, ident(o, {"entity": o["entity"], "title": o["ptitle"]}), rejected_before=bool(rejected))
            if j.verdict == "candidate":
                tx.x("INSERT OR IGNORE INTO version_candidates(id, new_version_id, old_document_id, clues, state, created_at) VALUES (?,?,?,?,?,?)",
                     self.d.ids.new("vc"), v["id"], o["document_id"], dumps(list(j.clues)), "pending", self.d.now())

    # ─────────────── 단계: 자동 주제 통·관계 ───────────────
    def _stage_classify(self, job: dict[str, Any]) -> tuple[str, str | None, Any]:
        """분류는 자료실 전체를 한 번에 다시 본다. 줄 서 있는 다른 분류 작업은 이번 실행에 합친다(같은 결과라 중복 실행이 낭비).
        실측(12-07): 폴더 하나로 1,000개가 들어오자 자료마다 전체 재분류가 돌아 DB 잠금이 길어지고 업로드 2만 건이 실패했다."""
        from inkwell.classification.placement import request_of
        with self.d.db.uow() as tx:
            merged = tx.q("SELECT version_id, request_id FROM jobs WHERE stage='classify' AND status='queued' AND id<>?", job["id"])
            tx.x("UPDATE jobs SET status='succeeded', detail=?, updated_at=? WHERE stage='classify' AND status='queued' AND id<>?",
                 dumps({"merged_into": job["id"]}), self.d.now(), job["id"])
            # 자료마다 합친 작업들의 요청 id(CAT22): 그중 현재 요청과 같은 것이 있으면 그 요청으로 실행, 없으면 작업이 가진 id 그대로(→ decide가 건너뜀)
            got: dict[str, set[str | None]] = {}
            for m in [{"version_id": job["version_id"], "request_id": job.get("request_id")}, *merged]:
                got.setdefault(m["version_id"], set()).add(m["request_id"])
            reqs = {}
            for vid, ids in got.items():
                cur = request_of(tx, vid)
                reqs[vid] = cur if cur in ids else (job.get("request_id") if vid == job["version_id"] else next(iter(ids)))
        return reclassify(self.d, set(got), reqs)


def _same_center_pairs(d: Deps, docs: list[DocTopics], proposals: list[Any], version_of: dict[str, str]) -> dict[tuple[str, str], str]:
    """세부 태그가 겹치는 다른 통의 두 자료를 모델에 보여 ‘같은 중심 내용’인지 묻는다(태그는 후보 단서일 뿐).
    판단은 버전 쌍마다 저장하고 다시 묻지 않는다(재분류 결과가 실행마다 바뀌지 않게). 모델을 쓸 수 없으면 이번에는 건너뛴다."""
    group_of = {doc: (p.roll_id or f"new:{p.name}") for p in proposals for doc in p.documents}
    return {k: v for k, v in _judge(d, docs, tag_pairs(docs, group_of), version_of).items() if v is not None}


def _judge(d: Deps, docs: list[DocTopics], pairs: list[tuple[str, str]], version_of: dict[str, str]) -> dict[tuple[str, str], str | None]:
    """쌍마다 모델 판단(저장된 판단 우선). 반환: 같으면 공통 주제 이름, 다르면 None. 판단 못 한 쌍은 빠진다."""
    by_id = {x.document_id: x for x in docs}
    out: dict[tuple[str, str], str | None] = {}
    for a, b in pairs[:20]:  # ponytail: 한 번에 최대 20쌍, 나머지는 다음 분류 때
        va, vb = sorted((version_of[a], version_of[b]))
        with d.db.read() as tx:
            row = tx.one("SELECT same, name FROM topic_pairs WHERE a_version=? AND b_version=?", va, vb)
            if row is None:
                info = {x: {"title": by_id[x].titles.split("\n")[0], "text": by_id[x].text,
                            "summary": tx.val("SELECT summary FROM version_profiles WHERE version_id=?", version_of[x]) or ""} for x in (a, b)}
        if row is None:
            try:
                v = d.ai.same_center(info[a], info[b])
            except Exception:  # 모델 중단·형식 오류: 저장하지 않고 다음 분류 때 다시
                continue
            with d.db.uow() as tx:
                tx.x("INSERT OR REPLACE INTO topic_pairs VALUES (?,?,?,?,?,?)", va, vb, int(v["same"]), v["name"], d.ai.name, d.now())
            row = {"same": int(v["same"]), "name": v["name"]}
        out[(a, b)] = row["name"] if row["same"] else None
    return out


def reclassify(d: Deps, changed: set[str] | None = None, reqs: dict[str, str | None] | None = None) -> tuple[str, str | None, Any]:
    """전체 활성 자료를 공통 분류 기준(classification.domain 참고)으로 재평가해 자동 소속만 갱신하고, 근거 관계를 만든다(R02-6, R05, R11)."""
    with d.db.read() as tx:
        rows = tx.q("SELECT d.id AS document_id, d.title, d.title_override, d.current_version_id AS vid, p.topics, p.tags FROM documents d JOIN version_profiles p ON p.version_id=d.current_version_id WHERE d.visibility='active' AND (p.profiled=1 OR EXISTS (SELECT 1 FROM json_each(p.topics) WHERE json_extract(value, '$.main')=1))")
        claims: list[TopicClaim] = []
        docs_in: list[DocTopics] = []
        tags_of: dict[str, list[str]] = {}
        for r in rows:
            names = "\n".join(x["original_name"] or "" for x in tx.q("SELECT original_name FROM captures WHERE document_id=?", r["document_id"]))
            text = " ".join(x["raw_text"] for x in tx.q("SELECT raw_text FROM segments WHERE version_id=? ORDER BY ordinal LIMIT 80", r["vid"]))  # 통 이름 확인용이면 앞부분으로 충분
            topics = loads(r["topics"], [])
            # 대표 주제: main 표시(새 분석). 예전 분석 결과에 main이 없으면 첫 주제를 대표로(다시 분석하면 새 기준으로 바뀜)
            prim = next((t for t in topics if t.get("main")), topics[0] if topics else None)
            pev = None
            for t in topics:
                seg = tx.one("SELECT id, raw_text, locator FROM segments WHERE id=?", t["segment_id"])
                if not seg:
                    continue
                ev = Evidence(r["vid"], Locator.from_dict(loads(seg["locator"])), seg["raw_text"][:160], seg["id"])
                claims.append(TopicClaim(r["document_id"], t["name"], ev, t is prim))
                if t is prim:
                    pev = ev
            tags = list(dict.fromkeys([t["name"] for t in topics if t is not prim] + loads(r["tags"], [])))
            tags_of[r["document_id"]] = tags
            docs_in.append(DocTopics(r["document_id"], prim["name"] if prim else None, pev, tuple(tags),
                                     (r["title_override"] or r["title"]) + "\n" + names, text,
                                     tuple((prim or {}).get("qualifiers") or ()), (prim or {}).get("field") or ""))
        mem_rows = tx.q("SELECT m.roll_id, m.document_id FROM memberships m JOIN documents d ON d.id=m.document_id WHERE m.state IN ('auto','confirmed') AND d.visibility='active'")
        members: dict[str, list[str]] = {}
        for m in mem_rows:
            members.setdefault(m["roll_id"], []).append(m["document_id"])
        rolls = [TopicRoll(r["id"], r["name"], tuple(loads(r["keywords"], [])), bool(r["user_named"]), tuple(members.get(r["id"], [])),
                           tuple(t for doc in members.get(r["id"], []) for t in tags_of.get(doc, [])))
                 for r in tx.q("SELECT * FROM rolls WHERE kind='topic' AND deleted_at IS NULL")]
        titles: dict[str, tuple[str, Evidence]] = {}
        for r in tx.q("SELECT d.id, d.title, d.title_override, d.current_version_id FROM documents d WHERE d.visibility='active'"):
            t = r["title_override"] or r["title"]
            titles[r["current_version_id"]] = (t, Evidence(r["current_version_id"], Locator("field", name="제목"), t))
        # 직접 지목 관계는 바뀐 자료만: (가) 바뀐 자료 본문이 다른 자료 제목을 지목, (나) 다른 자료 본문이 바뀐 자료 제목을 지목(SQL로 찾음).
        # 예전에는 모든 자료의 모든 구간 × 모든 제목을 쓰기 트랜잭션 안에서 비교해 자료가 많으면 DB가 오래 잠겼다.
        changed_v = set(changed or ()) & {r["vid"] for r in rows}
        seg_texts: dict[str, list[tuple[str, Evidence]]] = {}
        def _segs(vid: str, sql_extra: str = "", *args: Any) -> list[tuple[str, Evidence]]:
            return [(s["raw_text"], Evidence(vid, Locator.from_dict(loads(s["locator"])), s["raw_text"][:160], s["id"]))
                    for s in tx.q("SELECT id, raw_text, locator FROM segments WHERE version_id=? " + sql_extra, vid, *args)]
        for vid in changed_v:
            seg_texts[vid] = _segs(vid)
        for vid in changed_v:
            t = compact(titles.get(vid, ("", None))[0])
            if len(t) >= 4:
                for r in tx.q("SELECT DISTINCT version_id FROM segments WHERE instr(compact_text, ?) > 0 AND version_id<>?", t, vid):
                    if r["version_id"] in titles and r["version_id"] not in seg_texts:
                        seg_texts[r["version_id"]] = _segs(r["version_id"], "AND instr(compact_text, ?) > 0", t)
    # 고정 카테고리(2026-12-10): 세부 주제로 통을 만들지 않는다. 바뀐 자료(+전환 준비 중이면 판단 없는 모든 자료)의 목적 카테고리를 판단하고
    # 자동 소속만 갱신한다(사용자가 정한 위치 우선). 세부 주제는 version_profiles의 topics/tags로 남아 검색·통 안 필터에 쓰인다.
    from inkwell.classification import placement
    with d.db.read() as tx:
        want = {r["current_version_id"] for r in tx.q("SELECT current_version_id FROM documents WHERE visibility='active'")}
        targets = set(changed or ()) & want
        if loads(tx.val("SELECT value FROM settings WHERE key='category_prepare'"), False):
            targets |= {v for v in want if not tx.val("SELECT 1 FROM category_decisions WHERE version_id=?", v)}
        # 작업마다 자기 자료만: 신규 업로드·개별 재시도가 예전 배치의 ‘다시 판단 요청’이나 끝난 실패를 다시 부르지 않는다(2026-12-10 CAT20-02).
        # ‘모든 자료 다시 분류’ 요청분은 자료마다 다시 분석(profile)이 끝날 때 그 자료의 분류 작업으로 한 번씩 판단된다.
    try:
        decided = placement.decide(d, targets, reqs)
    except placement.CategoryPaused as e:
        raise AiPaused(f"카테고리 판단 대기: {e}") from e
    placed = placement.apply(d)
    now = d.now()
    with d.db.uow() as tx:
        # 관계: 직접 지목(explicit)과 같은 주제(inferred). 같은 근거의 숨긴 관계는 부활시키지 않는다
        version_of = {r["document_id"]: r["vid"] for r in rows}
        cands = inferred_same_topic([c for c in claims if c.main], version_of)  # 같은 대표 주제끼리만 ‘의미 유사’ 제안
        for vid, segs in seg_texts.items():
            cands += explicit_references(segs, titles, vid)
        n_new = 0
        for c in cands:
            fp = c.fingerprint()
            if tx.val("SELECT 1 FROM relations WHERE fingerprint=?", fp):
                continue
            tx.insert("relations", {"id": d.ids.new("rel"), "source_version_id": c.source_version_id, "target_version_id": c.target_version_id,
                                    "relation_type": c.relation_type, "origin": c.origin, "review_state": "suggested",
                                    "source_evidence": c.source_evidence.to_dict(), "target_evidence": c.target_evidence.to_dict(), "fingerprint": fp, "created_at": now})
            n_new += 1
    return "succeeded", None, {"categories": decided, "placed": placed, "relations_added": n_new}


def _issued_date(res: Any) -> str | None:
    """문서에 적힌 게시·발행일(‘게시일 2026.5.10’ 등)을 찾는다. 없으면 None(추측하지 않음)."""
    for s in res.segments[:30]:
        m = re.search(r"(?:게시|공고|작성|발행|등록)\s*일?\s*[:：]?\s*(20\d{2})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})", s.text)
        if m:
            return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return None
