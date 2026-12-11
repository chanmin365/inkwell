"""수집·카탈로그 유스케이스(R01, R03 편집, R04 일부, R09 휴지통).

CaptureItems는 항목마다 트랜잭션이 따로다. 원본 파일이 영구 경로에 있고 DB 커밋까지 끝나야 ‘저장됨’이다.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from inkwell.shared.app import Deps, active_document, active_version, display_title, dumps, loads
from inkwell.shared.kernel import Conflict, DomainError, Invalid, Locator, NotInScope, compact, norm_text
from inkwell.versions.domain import normalize_url

URL_RE = re.compile(r"https?://[^\s<>\"'）)]+")
STAGES_FOR = {"url": ["url"], "default": ["extract"]}


@dataclass
class CaptureItem:
    key: str
    kind: str  # file / text / url
    channel: str = "drop"
    filename: str | None = None
    mime: str = ""
    chunks: Iterable[bytes] | None = None
    text: str | None = None
    url: str | None = None
    document_id: str | None = None  # ‘수정본 추가’ 또는 보완 입력 대상
    sender: str | None = None
    note: str | None = None
    source_path: str | None = None  # 폴더 업로드의 원래 상대 경로(출처 참고 정보, 분류에는 쓰지 않음)
    revision_of: str | None = None  # 자료 상세의 ‘수정본 추가’: 새 자료로 저장하고 이 문서와의 수정본 후보를 바로 만든다(결정은 사용자)


@dataclass
class ItemResult:
    key: str
    status: str  # saved / existing / failed
    capture_id: str | None = None
    document_id: str | None = None
    version_id: str | None = None
    stages: dict[str, str] = field(default_factory=dict)
    code: str | None = None
    message: str | None = None
    retryable: bool = False
    http_status: int = 200
    children: list["ItemResult"] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = {k: v for k, v in self.__dict__.items() if v not in (None, [], {}) and k != "children"}
        if self.children:
            d["children"] = [c.to_dict() for c in self.children]
        return d


def _ext(name: str | None) -> str:
    return ("." + name.rsplit(".", 1)[-1].lower()) if name and "." in name else ""


def _title_from(name: str | None, fallback: str) -> str:
    if name:
        return name.rsplit(".", 1)[0] if "." in name else name
    return fallback


class CaptureItems:
    """POST /captures. 항목별 결과를 돌려준다(일괄 입력, 실패 항목만 재시도)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, client_request_id: str, items: list[CaptureItem]) -> list[ItemResult]:
        if not client_request_id:
            raise Invalid("client_request_id가 필요해요")
        out = []
        for it in items:
            try:
                out.append(self._one(client_request_id, it))
            except DomainError as e:
                out.append(ItemResult(it.key, "failed", code=e.code, message=e.message, retryable=e.retryable or e.status in (507, 500), http_status=e.status))
        return out

    # ─────────────── 항목 하나 ───────────────
    def _one(self, rid: str, it: CaptureItem) -> ItemResult:
        d = self.d
        if it.kind == "url" or (it.kind == "text" and it.text and URL_RE.fullmatch(it.text.strip())):
            return self._url(rid, it, (it.url or it.text or "").strip())
        if it.kind == "text":
            if not (it.text or "").strip():
                raise Invalid("빈 메모는 저장하지 않아요")
            data = it.text.encode("utf-8")
            blob = d.blobs.put_bytes(data)
            res = self._commit_file(rid, it, blob, mime="text/plain", name=it.filename or None, doc_kind="memo", body=it.text)
            # 붙여넣은 문장 속 링크: 문장과 링크의 수집 경위를 함께 보존(R01)
            for j, u in enumerate(dict.fromkeys(URL_RE.findall(it.text))):
                sub = CaptureItem(f"{it.key}#link{j + 1}", "url", it.channel, url=u, sender=it.sender, note=it.text[:500])
                try:
                    res.children.append(self._url(rid, sub, u))
                except DomainError as e:
                    res.children.append(ItemResult(sub.key, "failed", code=e.code, message=e.message))
            return res
        if it.chunks is None:
            raise Invalid("파일 내용이 없어요")
        blob = d.blobs.put_stream(it.chunks)
        return self._commit_file(rid, it, blob, mime=it.mime or "application/octet-stream", name=it.filename, doc_kind="file")

    def _existing(self, tx: Any, rid: str, key: str, fp: str) -> ItemResult | None:
        c = tx.one("SELECT * FROM captures WHERE client_request_id=? AND item_key=?", rid, key)
        if not c:
            return None
        if c["item_fingerprint"] != fp:
            raise Conflict("같은 요청 키로 다른 내용을 보냈어요. 새 요청으로 보내 주세요")
        return ItemResult(key, "existing", c["id"], c["document_id"], c["version_id"], self._stages(tx, c["version_id"]))

    def _stages(self, tx: Any, vid: str) -> dict[str, str]:
        return {r["stage"]: r["status"] for r in tx.q("SELECT stage, status FROM jobs WHERE version_id=? ORDER BY created_at", vid)}

    def _commit_file(self, rid: str, it: CaptureItem, blob: Any, mime: str, name: str | None, doc_kind: str, body: str | None = None) -> ItemResult:
        d = self.d
        fmt = d.parsers.detect(blob.head, name or "", mime)
        if doc_kind == "memo":
            fmt = "text"
        fp = f"sha256:{blob.sha256}|doc:{it.document_id or ''}|rev:{it.revision_of or ''}"
        now = d.now()
        with d.db.uow() as tx:
            ex = self._existing(tx, rid, it.key, fp)
            if ex:
                return ex
            brow = tx.one("SELECT * FROM blobs WHERE sha256=?", blob.sha256)
            if not brow:
                bid = d.ids.new("blob")
                tx.insert("blobs", {"id": bid, "sha256": blob.sha256, "size": blob.size, "mime": mime, "storage_key": blob.storage_key, "created_at": now})
            else:
                bid = brow["id"]
            ver = None
            if it.document_id:
                doc = active_document(tx, it.document_id)
                cur = tx.one("SELECT * FROM versions WHERE id=?", doc["current_version_id"])
                if cur and cur["blob_id"] == bid:
                    ver = cur  # 같은 실물의 재수집
                else:
                    ver = self._new_version(tx, doc["id"], bid, fmt, name, mime, now, predecessor=doc["current_version_id"], body=body, order_basis="user")
                    tx.x("UPDATE documents SET current_version_id=?, revision=revision+1 WHERE id=?", ver["id"], doc["id"])
            else:
                target = active_document(tx, it.revision_of) if it.revision_of else None
                same = tx.one("SELECT v.* FROM versions v JOIN documents d ON d.id=v.document_id WHERE v.blob_id=? AND d.visibility='active' ORDER BY v.created_at LIMIT 1", bid)
                if same:
                    ver = same  # R04 ①: 같은 바이트 → 문서 카드 1개, Capture만 추가
                else:
                    did = d.ids.new("doc")
                    title = _title_from(name, (body or "메모").strip().splitlines()[0][:40] if body else "자료")
                    tx.insert("documents", {"id": did, "title": title, "kind": doc_kind, "created_at": now})
                    ver = self._new_version(tx, did, bid, fmt, name, mime, now, body=body, order_basis="capture_order")
                    tx.x("UPDATE documents SET current_version_id=? WHERE id=?", ver["id"], did)
                    if target:
                        tx.x("INSERT OR IGNORE INTO version_candidates(id, new_version_id, old_document_id, clues, state, created_at, source) VALUES (?,?,?,?,?,?,?)",
                             d.ids.new("vc"), ver["id"], target["id"], dumps(["사용자가 ‘수정본 추가’로 올림"]), "pending", now, "user")
            cid = d.ids.new("cap")
            tx.insert("captures", {
                "id": cid, "version_id": ver["id"], "document_id": ver["document_id"], "captured_at": now, "channel": it.channel,
                "original_name": name, "sender": it.sender, "note": it.note, "client_request_id": rid, "item_key": it.key, "item_fingerprint": fp,
                "source_path": it.source_path,
            })
            return ItemResult(it.key, "saved", cid, ver["document_id"], ver["id"], self._stages(tx, ver["id"]), http_status=201)

    def _new_version(self, tx: Any, did: str, bid: str | None, fmt: str, name: str | None, mime: str, now: str, predecessor: str | None = None,
                     body: str | None = None, source_id: str | None = None, order_basis: str = "capture_order") -> dict[str, Any]:
        d = self.d
        vid = d.ids.new("ver")
        tx.insert("versions", {
            "id": vid, "document_id": did, "blob_id": bid, "source_id": source_id, "predecessor_id": predecessor, "created_at": now,
            "ext": _ext(name), "mime": mime, "original_name": name, "format": fmt, "body_text": body, "order_basis": order_basis,
            "text_status": "queued", "ai_status": "queued",
        })
        stage = "url" if fmt == "url" else "extract"
        tx.insert("jobs", {"id": d.ids.new("job"), "version_id": vid, "stage": stage, "fingerprint": vid, "status": "queued", "created_at": now, "updated_at": now})
        return tx.one("SELECT * FROM versions WHERE id=?", vid)

    def _url(self, rid: str, it: CaptureItem, url: str) -> ItemResult:
        d = self.d
        if not re.match(r"https?://", url):
            raise Invalid("http/https 주소만 저장할 수 있어요")
        canon = normalize_url(url)
        fp = f"url:{canon}|doc:{it.document_id or ''}"
        now = d.now()
        with d.db.uow() as tx:
            ex = self._existing(tx, rid, it.key, fp)
            if ex:
                return ex
            ver = tx.one("SELECT v.* FROM versions v JOIN documents d ON d.id=v.document_id WHERE v.source_id=? AND d.visibility='active' ORDER BY v.created_at DESC LIMIT 1", canon)
            if ver:
                doc = tx.one("SELECT * FROM documents WHERE id=?", ver["document_id"])
                ver = tx.one("SELECT * FROM versions WHERE id=?", doc["current_version_id"])
                # 같은 링크를 다시 받음: 본문이 바뀌었는지 다시 확인하는 작업(새 지문)
                tx.insert("jobs", {"id": d.ids.new("job"), "version_id": ver["id"], "stage": "url", "fingerprint": f"recheck:{rid}:{it.key}", "status": "queued", "created_at": now, "updated_at": now})
            else:
                did = d.ids.new("doc")
                tx.insert("documents", {"id": did, "title": canon.split("//", 1)[-1][:60], "kind": "url", "created_at": now})
                ver = self._new_version(tx, did, None, "url", None, "text/uri-list", now, body=url, source_id=canon)
                tx.x("UPDATE documents SET current_version_id=? WHERE id=?", ver["id"], did)
            cid = d.ids.new("cap")
            tx.insert("captures", {
                "id": cid, "version_id": ver["id"], "document_id": ver["document_id"], "captured_at": now, "channel": it.channel if it.channel != "drop" else "url",
                "url": url, "canonical_url": canon, "sender": it.sender, "note": it.note, "client_request_id": rid, "item_key": it.key, "item_fingerprint": fp,
            })
            return ItemResult(it.key, "saved", cid, ver["document_id"], ver["id"], self._stages(tx, ver["id"]), http_status=201)


# ───────────────────────── 조회 ─────────────────────────
def version_view(tx: Any, v: dict[str, Any]) -> dict[str, Any]:
    cov = loads(v.get("coverage"), {})
    return {
        "version_id": v["id"], "document_id": v["document_id"], "created_at": v["created_at"], "format": v["format"],
        "original_name": v["original_name"], "issued_at": v["issued_at"], "effective_at": v["effective_at"], "order_basis": v["order_basis"],
        "predecessor_id": v["predecessor_id"], "text_status": v["text_status"], "ai_status": v["ai_status"], "coverage": cov,
        "has_original": bool(v["blob_id"]) or v["format"] == "url", "source_id": v["source_id"],
    }


def _category(tx: Any, doc: dict[str, Any]) -> dict[str, Any] | None:
    """기본 위치(고정 카테고리) + 판단 이유·근거. 사용자가 직접 정한 위치면 by_user."""
    from inkwell.classification.categories import BY_ROLL, ROLL_IDS
    from inkwell.classification.placement import decision_of
    m = tx.one(f"SELECT roll_id, state, origin FROM memberships WHERE document_id=? AND roll_id IN ({','.join('?' * len(ROLL_IDS))}) AND state IN ('auto','confirmed') ORDER BY state='confirmed' DESC LIMIT 1", doc["id"], *ROLL_IDS)
    dec = decision_of(tx, doc["current_version_id"])
    if m:
        return {"roll_id": m["roll_id"], "name": BY_ROLL[m["roll_id"]].name, "by_user": m["state"] == "confirmed", "decision": dec}
    return {"roll_id": None, "name": "미분류", "by_user": False, "decision": dec} if dec else None


def classify_state(tx: Any, doc: dict[str, Any], st: dict[str, Any]) -> str:
    """실제 단계에 맞춘 분류 상태: sorted(분류됨) / summarizing(요약 중: 첫 요약·분류 호출 대기·실행)
    / classifying(분류 중: 첫 요약 뒤 전체 분석으로 다시 판단 중) / failed(분석 실패 · 재시도: 자동 재시도까지 실패)
    / unsorted(근거 부족으로 미분류: 분석이 끝났는데 본문 근거가 있는 대표 주제가 없음). 끝났거나 실패한 자료를 ‘대기’로 두지 않는다."""
    if tx.val("SELECT 1 FROM memberships m JOIN rolls r ON r.id=m.roll_id WHERE m.document_id=? AND m.state IN ('auto','confirmed') AND r.deleted_at IS NULL AND r.kind IN ('category','topic')", doc["id"]):
        return "sorted"
    # 2026-12-10 고정 카테고리: 판단 기록으로 ‘근거 부족으로 미분류’와 ‘분석 실패 · 재시도’를 구별한다(완료되지 않은 작업을 분류 성공으로 보지 않음)
    from inkwell.classification.placement import live_job, notext_kind
    dec = tx.one("SELECT status, basis, reason, retry_kind FROM category_decisions WHERE version_id=?", doc["current_version_id"] or "")
    waiting = live_job(tx, doc["current_version_id"] or "", ("classify",))
    if st.get("quick_pending"):
        return "summarizing"
    if dec and dec["status"] == "failed":  # 재시도·연결 대기가 남았으면 아직 분류 중, 끝났으면 ‘분석 실패 · 재시도’
        return "classifying" if dec["retry_kind"] in ("retrying", "waiting") else "failed"
    if dec and dec["status"] == "unsorted" and (dec["basis"] or "").removeprefix("refresh:").startswith("notext:"):
        return notext_kind(dec["reason"])  # 본문 추출 불가(손상 등) / 지원 범위 밖 형식 — 모델의 ‘근거 부족’과 구별
    if dec and dec["status"] in ("unsorted", "decided"):  # decided인데 소속이 없으면 사용자가 그 통에서 뺀 것 → 미분류
        return "unsorted" if dec["status"] == "unsorted" or not waiting else "classifying"
    if st["analysis_pending"] or waiting:
        return "classifying"
    return "failed" if st.get("analysis_failed") else "classifying"


def document_card(tx: Any, doc: dict[str, Any]) -> dict[str, Any]:
    """목록·검색에서 쓰는 문서 카드: 제목·요약·상태·소속 통·최근 저장시각."""
    from inkwell.extraction.application import ai_states
    v = tx.one("SELECT * FROM versions WHERE id=?", doc["current_version_id"]) or {}
    prof = tx.one("SELECT * FROM version_profiles WHERE version_id=?", doc["current_version_id"]) or {}
    last = tx.val("SELECT MAX(captured_at) FROM captures WHERE document_id=?", doc["id"])
    rolls = tx.q("SELECT r.id, r.name, r.kind, m.state, m.origin FROM memberships m JOIN rolls r ON r.id=m.roll_id WHERE m.document_id=? AND m.state!='excluded' AND r.deleted_at IS NULL ORDER BY r.name", doc["id"])
    ov = tx.one("SELECT value FROM overrides WHERE version_id=? AND target='summary' AND stable_key=''", doc["current_version_id"] or "")
    return {
        "document_id": doc["id"], "title": display_title(doc), "kind": doc["kind"], "visibility": doc["visibility"], "revision": doc["revision"],
        "current_version_id": doc["current_version_id"], "format": v.get("format"), "ext": v.get("ext"),
        "summary": (ov or {}).get("value") or prof.get("summary"), "ai_title": prof.get("title"),
        "text_status": v.get("text_status"), "ai_status": v.get("ai_status"), "last_captured_at": last,
        "rolls": rolls, "trashed_at": doc.get("trashed_at"), "version_of": doc.get("version_of"), "coverage": loads(v.get("coverage"), {}),
        "card_pos": (lambda p: {"x": p["x"], "y": p["y"]} if p else None)(tx.one("SELECT x, y FROM card_positions WHERE document_id=?", doc["id"])),
        **(st := ai_states(tx, doc["current_version_id"] or "")), "classify_state": classify_state(tx, doc, st),
        "category": _category(tx, doc),
        **(_folder_card(tx, doc) if doc["kind"] == "folder" else {}),
    }


def _folder_card(tx: Any, doc: dict[str, Any]) -> dict[str, Any]:
    """폴더 카드: 파일 수·하위 폴더 수를 요약 자리에. 폴더는 요약·분류 분석을 하지 않는다."""
    from inkwell.folders.application import folder_stats
    fs = folder_stats(tx, doc["id"])
    return {"folder": fs, "summary": f"파일 {fs['files']:,}개 · 하위 폴더 {fs['dirs']:,}개", "summary_state": "none", "analysis_pending": False}


class GetDocument:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, document_id: str, boost: bool = False) -> dict[str, Any]:
        if boost:  # 열람 중인 자료의 요약·분석을 다른 작업보다 먼저(대기열 순서만 바꿈)
            with self.d.db.uow() as tx:
                tx.x("UPDATE jobs SET priority=-1 WHERE status='queued' AND stage IN ('topic','summary','profile') AND version_id IN (SELECT current_version_id FROM documents WHERE id=?)", document_id)
        with self.d.db.read() as tx:
            doc = active_document(tx, document_id)
            card = document_card(tx, doc)
            versions = [version_view(tx, v) for v in tx.q("SELECT * FROM versions WHERE document_id=? ORDER BY created_at", document_id)]
            caps = tx.q("SELECT id, version_id, captured_at, channel, original_name, source_path, url, sender, note FROM captures WHERE document_id=? ORDER BY captured_at", document_id)
            prof = tx.one("SELECT * FROM version_profiles WHERE version_id=?", doc["current_version_id"] or "")
            aliases = tx.q("SELECT id, term, revision, created_at FROM aliases WHERE document_id=? ORDER BY created_at", document_id)
            part = tx.one("SELECT * FROM participations WHERE version_id=?", doc["current_version_id"] or "")
            card.update({
                "versions": versions, "captures": caps, "aliases": aliases,
                "profile": _profile_view(tx, prof) if prof else None,
                "participation": part,
                "version_candidates": tx.q("SELECT * FROM version_candidates WHERE (old_document_id=? OR new_version_id IN (SELECT id FROM versions WHERE document_id=?)) AND state IN ('pending','deferred')", document_id, document_id),
            })
            return card


def _profile_view(tx: Any, prof: dict[str, Any]) -> dict[str, Any]:
    def ev(sid: str | None) -> dict[str, Any] | None:
        if not sid:
            return None
        s = tx.one("SELECT id, version_id, raw_text, locator FROM segments WHERE id=?", sid)
        if not s:
            return None
        loc = Locator.from_dict(loads(s["locator"]))
        return {"segment_id": s["id"], "version_id": s["version_id"], "quote": s["raw_text"][:160], "locator": loc.to_dict(), "label": loc.label()}

    return {
        "title": prof["title"], "summary": prof["summary"], "summary_evidence": [ev(x) for x in loads(prof["summary_evidence"], [])],
        "topics": [{**t, "evidence": ev(t.get("segment_id"))} for t in loads(prof["topics"], [])], "tags": loads(prof["tags"], []),
        "ownership": prof["ownership"], "ownership_evidence": ev(prof["ownership_segment_id"]),
        "skills": [{**s, "evidence": ev(s.get("segment_id"))} for s in loads(prof["skills"], [])],
        "roles": [{**r, "evidence": ev(r.get("segment_id"))} for r in loads(prof["roles"], [])],
        "entity": prof["entity"], "entity_evidence": ev(prof["entity_segment_id"]), "model": prof["model"],
    }


class ListDocuments:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, scope: str = "active", status: str | None = None, cursor: str | None = None, limit: int = 50) -> dict[str, Any]:
        if scope not in ("active", "trash"):
            raise Invalid("scope는 active 또는 trash예요")
        with self.d.db.read() as tx:
            rows = tx.q(
                "SELECT d.*, (SELECT MAX(captured_at) FROM captures c WHERE c.document_id=d.id) AS last FROM documents d WHERE d.visibility=? ORDER BY last DESC, d.id",
                scope,
            )
            if status:
                rows = [r for r in rows if (tx.val("SELECT text_status FROM versions WHERE id=?", r["current_version_id"]) == status)]
            total = len(rows)
            start = int(cursor or 0)
            page = rows[start:start + limit]
            return {"items": [document_card(tx, r) for r in page], "total": total, "next_cursor": str(start + limit) if start + limit < total else None}


class OpenOriginal:
    """원본 다운로드·미리보기. 대상 버전이 같아야 한다(다른 버전의 같은 페이지를 대신 열지 않음)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, version_id: str) -> tuple[bytes, str, str]:
        with self.d.db.read() as tx:
            v = active_version(tx, version_id)
            if not v["blob_id"]:
                raise NotInScope("아직 저장한 링크만 있어요(본문 사본 없음)")
            b = tx.one("SELECT * FROM blobs WHERE id=?", v["blob_id"])
        name = v["original_name"] or (v["id"] + (v["ext"] or (".html" if v["format"] == "url" else "")))
        return self.d.blobs.read(b["storage_key"]), b["mime"], name


class GetSegment:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, version_id: str, segment_id: str) -> dict[str, Any]:
        with self.d.db.read() as tx:
            v = active_version(tx, version_id)
            s = tx.one("SELECT * FROM segments WHERE id=? AND version_id=?", segment_id, version_id)
            if not s:
                raise NotInScope("이 버전에 해당 위치가 없어요 · 위치 재확인 필요")
            loc = Locator.from_dict(loads(s["locator"]))
            ov = tx.one("SELECT * FROM overrides WHERE version_id=? AND target='segment' AND stable_key=?", version_id, s["stable_key"])
            anns = tx.q("SELECT * FROM annotations WHERE version_id=? AND segment_id=? ORDER BY created_at", version_id, segment_id)
            return {"segment_id": s["id"], "version_id": version_id, "document_id": v["document_id"], "kind": s["kind"], "text": s["raw_text"],
                    "corrected": ov["value"] if ov else None, "context": s["parent_context"], "locator": loc.to_dict(), "label": loc.label(),
                    "cells": loads(s["cells"]), "annotations": anns}


class ListSegments:
    """원문 미리보기용: 버전의 구간 전체(현재 색인 세대)와 교정·메모."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, version_id: str) -> dict[str, Any]:
        with self.d.db.read() as tx:
            v = active_version(tx, version_id)
            segs = tx.q("SELECT id, stable_key, kind, raw_text, parent_context, locator, cells FROM segments WHERE version_id=? AND generation=? ORDER BY ordinal", version_id, v["index_generation"])
            ovs = {o["stable_key"]: o for o in tx.q("SELECT * FROM overrides WHERE version_id=? AND target='segment'", version_id)}
            anns = tx.q("SELECT * FROM annotations WHERE version_id=? ORDER BY created_at", version_id)
            out = []
            for s in segs:
                loc = Locator.from_dict(loads(s["locator"]))
                o = ovs.get(s["stable_key"])
                out.append({"segment_id": s["id"], "kind": s["kind"], "text": s["raw_text"], "corrected": o["value"] if o else None,
                            "override_id": o["id"] if o else None, "override_revision": o["revision"] if o else None,
                            "context": s["parent_context"], "locator": loc.to_dict(), "label": loc.label(), "cells": loads(s["cells"])})
            lost = [o for k, o in ovs.items() if o["needs_relocation"]]
            return {"version": version_view(tx, v), "segments": out, "annotations": anns, "relocation_needed": lost,
                    "body_text": v["body_text"] if v["format"] in ("text", "md") else None}


# ───────────────────────── 휴지통·복원·영구 삭제 (R09) ─────────────────────────
class MoveToTrash:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, document_id: str) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            doc = active_document(tx, document_id)
            # 소속은 지우지 않고 조회 범위에서 뺀다 → 복원하면 소속·메모가 그대로 돌아온다
            tx.x("UPDATE documents SET visibility='trash', trashed_at=?, revision=revision+1 WHERE id=?", self.d.now(), doc["id"])
        return {"document_id": document_id, "visibility": "trash"}


class RestoreDocument:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, document_id: str) -> dict[str, Any]:
        now = self.d.now()
        with self.d.db.uow() as tx:
            doc = tx.one("SELECT * FROM documents WHERE id=? AND visibility='trash'", document_id)
            if not doc:
                raise NotInScope("휴지통에 없는 자료예요")
            if doc.get("version_of") and tx.one("SELECT 1 FROM documents WHERE id=? AND visibility='active'", doc["version_of"]):
                # 이전 버전만 휴지통에 보냈던 것: 원래 문서의 버전으로 되돌린다(메모·원본 링크는 버전에 붙어 있어 다시 열림)
                tx.x("UPDATE versions SET document_id=? WHERE document_id=?", doc["version_of"], document_id)
                tx.x("UPDATE captures SET document_id=? WHERE document_id=?", doc["version_of"], document_id)
                tx.x("UPDATE documents SET revision=revision+1 WHERE id=?", doc["version_of"])
                tx.x("DELETE FROM documents WHERE id=?", document_id)
                return {"document_id": doc["version_of"], "version_id": doc["current_version_id"], "visibility": "active", "restored": "version"}
            tx.x("UPDATE documents SET visibility='active', trashed_at=NULL, version_of=NULL, revision=revision+1 WHERE id=?", document_id)
            tx.x("UPDATE jobs SET status='queued', error_code=NULL, updated_at=? WHERE status='paused' AND error_code='in_trash' "
                 "AND version_id IN (SELECT id FROM versions WHERE document_id=?)", now, document_id)
            # 복원하면 재색인(같은 지문이면 중복 효과 없음)
            tx.x("INSERT OR IGNORE INTO jobs(id, version_id, stage, fingerprint, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                 self.d.ids.new("job"), doc["current_version_id"], "classify", f"restore:{now}", "queued", now, now)
        return {"document_id": document_id, "visibility": "active"}


class PurgeDocument:
    """영구 삭제: 명시적 확인 후. 종속 메모·관계·벡터·요약·소속을 정리하고, 참조 0인 Blob만 지운다."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, document_id: str, confirm: bool) -> dict[str, Any]:
        if not confirm:
            raise Invalid("영구 삭제는 확인이 필요해요(confirm=true)")
        to_delete: list[str] = []
        with self.d.db.uow() as tx:
            doc = tx.one("SELECT * FROM documents WHERE id=? AND visibility='trash'", document_id)
            if not doc:
                raise NotInScope("휴지통에 있는 자료만 영구 삭제할 수 있어요")
            ids = [document_id]
            blob_ids = {r["blob_id"] for r in tx.q("SELECT DISTINCT blob_id FROM versions WHERE document_id=? AND blob_id IS NOT NULL", document_id)}
            if doc["kind"] == "folder":
                # 폴더 카드: 안의 파일 원본과, 묶기로 숨겨 둔 예전 낱개 자료도 함께 영구 삭제(폴더의 내용물이므로)
                blob_ids |= {r["blob_id"] for r in tx.q("SELECT DISTINCT blob_id FROM folder_entries WHERE folder_id=?", document_id)}
                folded = [r["source_document_id"] for r in tx.q("SELECT DISTINCT e.source_document_id FROM folder_entries e JOIN documents d ON d.id=e.source_document_id "
                                                                "WHERE e.folder_id=? AND d.visibility='folded'", document_id)]
                for fd in folded:
                    blob_ids |= {r["blob_id"] for r in tx.q("SELECT DISTINCT blob_id FROM versions WHERE document_id=? AND blob_id IS NOT NULL", fd)}
                ids += folded
            for did in ids:
                tx.x("DELETE FROM documents WHERE id=?", did)  # ON DELETE CASCADE로 버전·구간·메모·관계·소속·폴더 항목 정리
            for bid in blob_ids:
                # 다른 자료의 버전이나 다른 폴더의 파일이 같은 원본을 쓰면 남긴다
                if not tx.val("SELECT COUNT(*) FROM versions WHERE blob_id=?", bid) and not tx.val("SELECT COUNT(*) FROM folder_entries WHERE blob_id=?", bid):
                    b = tx.one("SELECT storage_key FROM blobs WHERE id=?", bid)
                    tx.x("DELETE FROM blobs WHERE id=?", bid)
                    to_delete.append(b["storage_key"])
            tx.after_commit.append(lambda: [self.d.blobs.delete(k) for k in to_delete])
        return {"document_id": document_id, "purged": True, "blobs_deleted": len(to_delete)}


# ───────────────────────── 편집 계층 (R03, §9.5) ─────────────────────────
class EditDocument:
    """제목·요약 교정(Override 계층). 기대 revision이 오래되면 409 + 최신 값."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, document_id: str, expected_revision: int, title: str | None = None, summary: str | None = None) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            doc = active_document(tx, document_id)
            if doc["revision"] != expected_revision:
                raise Conflict("다른 곳에서 먼저 고쳤어요", latest=document_card(tx, doc))
            if title is not None:
                tx.x("UPDATE documents SET title_override=? WHERE id=?", title.strip() or None, document_id)
            if summary is not None:
                _upsert_override(tx, self.d, doc["current_version_id"], "summary", "", None, summary, None)
            tx.x("UPDATE documents SET revision=revision+1 WHERE id=?", document_id)
            return document_card(tx, tx.one("SELECT * FROM documents WHERE id=?", document_id))


def _upsert_override(tx: Any, d: Deps, version_id: str, target: str, key: str, original: str | None, value: str, expected: int | None) -> dict[str, Any]:
    cur = tx.one("SELECT * FROM overrides WHERE version_id=? AND target=? AND stable_key=?", version_id, target, key)
    now = d.now()
    if cur:
        if expected is not None and cur["revision"] != expected:
            raise Conflict("교정이 이미 바뀌었어요", latest=cur)
        hist = loads(cur["history"], []) + [{"revision": cur["revision"], "value": cur["value"], "at": cur["updated_at"]}]
        tx.x("UPDATE overrides SET value=?, revision=revision+1, history=?, needs_relocation=0, updated_at=? WHERE id=?", value, dumps(hist), now, cur["id"])
        return tx.one("SELECT * FROM overrides WHERE id=?", cur["id"])
    oid = d.ids.new("ovr")
    tx.insert("overrides", {"id": oid, "version_id": version_id, "target": target, "stable_key": key, "original": original, "value": value, "updated_at": now})
    return tx.one("SELECT * FROM overrides WHERE id=?", oid)


class ApplyOverride:
    """OCR·구간 교정. 정확 검색 색인(overrides 표)에 같은 트랜잭션으로 반영해 곧바로 검색된다(T05)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, version_id: str, segment_id: str, value: str, expected_revision: int | None) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            active_version(tx, version_id)
            s = tx.one("SELECT * FROM segments WHERE id=? AND version_id=?", segment_id, version_id)
            if not s:
                raise NotInScope("해당 위치를 찾지 못했어요")
            o = _upsert_override(tx, self.d, version_id, "segment", s["stable_key"], s["raw_text"], value, expected_revision)
            return {"override_id": o["id"], "revision": o["revision"], "value": o["value"], "stable_key": o["stable_key"]}


class Annotate:
    """원본에 단 메모(Annotation): 작성한 버전에 고정. 어느 통에서 열어도 같은 메모."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def create(self, version_id: str, body: str, segment_id: str | None = None, quote: str | None = None) -> dict[str, Any]:
        if not body.strip():
            raise Invalid("메모 내용이 비었어요")
        now = self.d.now()
        with self.d.db.uow() as tx:
            active_version(tx, version_id)
            loc = None
            if segment_id:
                s = tx.one("SELECT * FROM segments WHERE id=? AND version_id=?", segment_id, version_id)
                if not s:
                    raise NotInScope("이 버전에 해당 위치가 없어요")
                loc, quote = s["locator"], quote or s["raw_text"][:160]
            aid = self.d.ids.new("ann")
            tx.insert("annotations", {"id": aid, "version_id": version_id, "segment_id": segment_id, "locator": loc, "quote": quote, "body": body, "created_at": now, "updated_at": now})
            tx.insert("annotation_history", {"annotation_id": aid, "revision": 1, "body": body, "at": now})
            return tx.one("SELECT * FROM annotations WHERE id=?", aid)

    def update(self, annotation_id: str, body: str, expected_revision: int) -> dict[str, Any]:
        now = self.d.now()
        with self.d.db.uow() as tx:
            a = tx.one("SELECT * FROM annotations WHERE id=?", annotation_id)
            if not a:
                raise NotInScope("메모를 찾지 못했어요")
            active_version(tx, a["version_id"])
            if a["revision"] != expected_revision:
                raise Conflict("다른 곳에서 먼저 고친 메모예요. 쓰던 내용은 그대로 두었어요", latest=a)
            tx.x("UPDATE annotations SET body=?, revision=revision+1, updated_at=? WHERE id=?", body, now, annotation_id)
            tx.insert("annotation_history", {"annotation_id": annotation_id, "revision": a["revision"] + 1, "body": body, "at": now})
            return tx.one("SELECT * FROM annotations WHERE id=?", annotation_id)


class EditFreeMemo:
    """자유 메모 본문 수정 = 새 Version. 이전 본문과 그 버전의 주석은 계속 열 수 있다(T26)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, document_id: str, body: str, expected_revision: int) -> dict[str, Any]:
        d = self.d
        blob = d.blobs.put_bytes(body.encode("utf-8"))
        now = d.now()
        with d.db.uow() as tx:
            doc = active_document(tx, document_id)
            if doc["kind"] not in ("memo", "text"):
                raise Invalid("자유 메모만 본문을 직접 고칠 수 있어요. 파일은 수정본을 새로 넣어 주세요")
            if doc["revision"] != expected_revision:
                cur = tx.one("SELECT body_text FROM versions WHERE id=?", doc["current_version_id"])
                raise Conflict("다른 곳에서 먼저 고쳤어요. 쓰던 내용은 그대로 두었어요", latest={"revision": doc["revision"], "body": cur["body_text"] if cur else None})
            b = tx.one("SELECT id FROM blobs WHERE sha256=?", blob.sha256)
            bid = b["id"] if b else d.ids.new("blob")
            if not b:
                tx.insert("blobs", {"id": bid, "sha256": blob.sha256, "size": blob.size, "mime": "text/plain", "storage_key": blob.storage_key, "created_at": now})
            vid = d.ids.new("ver")
            tx.insert("versions", {"id": vid, "document_id": document_id, "blob_id": bid, "predecessor_id": doc["current_version_id"], "created_at": now,
                                   "ext": ".txt", "mime": "text/plain", "format": "text", "body_text": body, "order_basis": "user"})
            tx.insert("jobs", {"id": d.ids.new("job"), "version_id": vid, "stage": "extract", "fingerprint": vid, "status": "queued", "created_at": now, "updated_at": now})
            tx.x("UPDATE documents SET current_version_id=?, revision=revision+1 WHERE id=?", vid, document_id)
            return {"document_id": document_id, "version_id": vid, "previous_version_id": doc["current_version_id"], "revision": doc["revision"] + 1}


class Aliases:
    """개인 검색어: 사용자가 고른 자료에만 연결, 다른 파일로 확산하지 않는다(R06-4)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def add(self, document_id: str, term: str) -> dict[str, Any]:
        if not term.strip():
            raise Invalid("검색어가 비었어요")
        with self.d.db.uow() as tx:
            active_document(tx, document_id)
            aid = self.d.ids.new("alias")
            tx.insert("aliases", {"id": aid, "document_id": document_id, "term": term.strip(), "compact_term": compact(term), "created_at": self.d.now()})
            return tx.one("SELECT * FROM aliases WHERE id=?", aid)

    def update(self, alias_id: str, term: str, expected_revision: int) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            a = tx.one("SELECT * FROM aliases WHERE id=?", alias_id)
            if not a:
                raise NotInScope("검색어를 찾지 못했어요")
            if a["revision"] != expected_revision:
                raise Conflict("이미 바뀐 검색어예요", latest=a)
            tx.x("UPDATE aliases SET term=?, compact_term=?, revision=revision+1 WHERE id=?", term.strip(), compact(term), alias_id)
            return tx.one("SELECT * FROM aliases WHERE id=?", alias_id)

    def delete(self, alias_id: str) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            n = tx.x("DELETE FROM aliases WHERE id=?", alias_id)
            if not n:
                raise NotInScope("검색어를 찾지 못했어요")
        return {"deleted": alias_id}


def text_fingerprint(text: str) -> str:
    return hashlib.sha256(norm_text(text).encode()).hexdigest()


class SetCardPosition:
    """메인 화면 사진 카드 위치 저장(파일별). 위치만 바꾸고 카테고리·필름통 소속은 건드리지 않는다."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, document_id: str, x: Any, y: Any) -> dict[str, Any]:
        try:
            fx, fy = float(x), float(y)
        except (TypeError, ValueError):
            raise Invalid("x, y는 0~1 사이 숫자예요")
        fx, fy = min(1.0, max(0.0, fx)), min(1.0, max(0.0, fy))  # 화면 비율로 저장(그리기는 화면 안으로 다시 맞춤)
        with self.d.db.uow() as tx:
            active_document(tx, document_id)
            tx.x("INSERT INTO card_positions(document_id, x, y, updated_at) VALUES (?,?,?,?) "
                 "ON CONFLICT(document_id) DO UPDATE SET x=excluded.x, y=excluded.y, updated_at=excluded.updated_at", document_id, fx, fy, self.d.now())
        return {"document_id": document_id, "card_pos": {"x": fx, "y": fy}}


class EmptyTrash:
    """휴지통 비우기: 지금 휴지통에 있는 자료만 하나씩 영구 삭제한다(활성 자료는 건드리지 않음).
    다른 문서가 같은 원본(Blob)을 쓰면 원본은 남긴다(PurgeDocument의 참조 계산). 실패한 항목이 있어도 나머지는 계속."""

    def __init__(self, deps: Deps, purge: "PurgeDocument") -> None:
        self.d = deps
        self.purge = purge

    def execute(self, confirm: bool) -> dict[str, Any]:
        if not confirm:
            raise Invalid("휴지통 비우기는 확인이 필요해요(confirm=true)")
        with self.d.db.read() as tx:
            ids = [r["id"] for r in tx.q("SELECT id FROM documents WHERE visibility='trash' ORDER BY trashed_at")]
        purged, failed = 0, []
        for did in ids:
            try:
                self.purge.execute(did, True)
                purged += 1
            except Exception as e:  # 한 건이 실패해도 나머지는 계속
                failed.append({"document_id": did, "message": str(e)[:200]})
        return {"requested": len(ids), "purged": purged, "failed": len(failed), "failures": failed}


class ReclassifyLibrary:
    """기존 자료 전체를 공통 분류 기준으로 다시 분류한다(세분화된 예전 자동 통 정리).
    자료마다 대표 주제·세부 태그를 다시 분석하고(배경, 우선순위 낮음), 끝날 때마다 자동 소속만 갱신한다.
    사용자가 만든 통, 확정·제외한 소속, 원본·버전·메모는 건드리지 않는다. 비게 된 자동 통은 선반에서 숨는다."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self) -> dict[str, Any]:
        from inkwell.extraction.application import enqueue

        now = self.d.now()
        with self.d.db.uow() as tx:
            vids = [r["current_version_id"] for r in tx.q("SELECT current_version_id FROM documents WHERE visibility='active' AND current_version_id IS NOT NULL")]
            # 사용자가 명시적으로 ‘모든 자료 다시 분류’: 기존 카테고리 판단을 지워 요약·태그가 같아도 다시 판단(직접 지정·제외는 적용 단계가 보존)
            # 판단 기록은 지우지 않고 ‘다시 판단 요청’ 표시만(지문 앞에 refresh:): 새 판단이 성공할 때까지 마지막 성공 결과·근거·자동 소속을 보존
            tx.x("UPDATE category_decisions SET basis=CASE WHEN basis LIKE 'refresh:%' THEN basis ELSE 'refresh:' || COALESCE(basis,'') END, retry_error=NULL, retry_kind=NULL, retry_attempts=0, retry_run=NULL "
                 "WHERE version_id IN (SELECT current_version_id FROM documents WHERE visibility='active')")
            from inkwell.classification.placement import drop_retries, new_request
            drop_retries(tx, now)  # 예전 실행의 재시도 작업이 새 요청의 상태를 덮지 않게
            rid = new_request(tx, self.d, vids)  # 새 요청 id: 이미 보낸 예전 호출의 응답은 이 요청에 반영되지 않는다(CAT22-01)
            tx.x("INSERT INTO settings(key, value) VALUES ('category_prepare', 'true') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
            for vid in vids:
                # 자료마다 다시 분석 → 끝나면 그 자료의 분류 작업이 한 번 판단한다(자료당 1회 + 실패 시 재시도 한도까지).
                # 예전에는 전체 분류 작업을 따로 하나 더 두고 매 분류 실행이 모든 요청분을 다시 불러 자료당 최대 5회 호출됐다(CAT20-02)
                enqueue(tx, self.d, vid, "profile", f"reclass-all:{now}", priority=6, request_id=rid)  # 새로 올린 자료의 요약·분석보다 뒤
        return {"queued": len(vids)}


class ReanalyzeDocument:
    """이미 만든 요약·분류를 파일을 다시 올리지 않고 다시 만든다. 사용자가 확정·제외한 소속은 바꾸지 않는다."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, document_id: str, what: str) -> dict[str, Any]:
        from inkwell.extraction.application import enqueue

        if what not in ("summary", "classify", "category"):
            raise Invalid("what은 summary, classify, category 중 하나예요")
        now = self.d.now()
        with self.d.db.uow() as tx:
            doc = active_document(tx, document_id)
            vid = doc["current_version_id"]
            if what == "summary":
                enqueue(tx, self.d, vid, "summary", f"redo:{now}", priority=-1)
            elif what == "category":
                from inkwell.classification.placement import drop_retries, live_job, new_request
                if live_job(tx, vid, ("classify",)):  # 이미 이 자료의 분류가 예정·진행 중(빠른 연속 클릭): 새 실행을 열지 않는다
                    return {"document_id": document_id, "queued": what, "already": True}
                # 이 자료의 카테고리 판단만 다시(요약·분석 재실행 없음): 새 재시도 실행(횟수 0)을 열고 ‘다시 판단 요청’ 표시. 마지막 성공 판단은 새 판단이 성공할 때까지 유지
                tx.x("UPDATE category_decisions SET basis=CASE WHEN basis LIKE 'refresh:%' THEN basis ELSE 'refresh:' || COALESCE(basis,'') END, retry_error=NULL, retry_kind=NULL, retry_attempts=0, retry_run=NULL WHERE version_id=?", vid)
                drop_retries(tx, now, vid)
                rid = new_request(tx, self.d, [vid])
                enqueue(tx, self.d, vid, "classify", f"retry:{now}", priority=-1, request_id=rid)
                return {"document_id": document_id, "queued": what}
            else:
                from inkwell.classification.placement import drop_retries, new_request
                # 명시적 요청(CAT22 재검수 2): 같은 트랜잭션에서 이전 실패 횟수·오류·대기 상태를 비우고 예전 재시도·대기 예약을 거둔 뒤 새 요청 id를 발급.
                # 마지막 성공 판단(분류·이유·근거)과 소속은 그대로. 이미 실행 중인 예전 작업은 요청 id가 달라 결과를 쓰지 못한다
                tx.x("UPDATE category_decisions SET retry_error=NULL, retry_kind=NULL, retry_attempts=0, retry_run=NULL WHERE version_id=?", vid)
                drop_retries(tx, now, vid)
                rid = new_request(tx, self.d, [vid])  # 분석 뒤 입력이 같아도 다시 판단
                enqueue(tx, self.d, vid, "profile", f"reclass:{now}", priority=-1, request_id=rid)  # 주제 분석 → 자동 분류(확정·제외는 보존)
            tx.x("UPDATE versions SET ai_status='queued' WHERE id=?", vid)
        return {"document_id": document_id, "queued": what}
