"""필름통 유스케이스(R11): 선반·컷 목록·이름 바꾸기·소속 확정/제외.

필름통 소속 추가만으로 Blob·Document·Version·Capture를 새로 만들지 않는다.
같은 자료를 표시하는 컷은 모두 같은 document_id를 참조한다.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from inkwell.rolls.places import ensure_colors, roll_color
from inkwell.rolls.domain import MembershipView, ShelfRoll, order_shelf, user_set_state
from inkwell.shared.app import Deps, active_document, display_title, dumps, loads
from inkwell.shared.kernel import Conflict, Invalid, Locator, NotInScope, normalize_name

UNSORTED = "roll_unsorted"


def _unsorted_docs(tx: Any) -> list[str]:
    return [r["id"] for r in tx.q(
        "SELECT d.id FROM documents d WHERE d.visibility='active' AND NOT EXISTS ("
        " SELECT 1 FROM memberships m JOIN rolls r ON r.id=m.roll_id WHERE m.document_id=d.id AND m.state IN ('auto','confirmed') AND r.deleted_at IS NULL AND r.kind IN ('category','topic'))"
        " AND NOT EXISTS (SELECT 1 FROM folder_entries e JOIN documents f ON f.id=e.folder_id WHERE e.source_document_id=d.id AND e.by_user=1 AND f.visibility='active')"
        " ORDER BY d.created_at, d.id")]


def roll_members(tx: Any, roll_id: str) -> list[dict[str, Any]]:
    """보이는 컷(활성 자료 + excluded 제외). 미분류 시스템 통은 계산으로 채운다."""
    if roll_id == UNSORTED:
        return [{"document_id": d, "state": "auto", "origin": "classifier", "origin_run_id": None, "revision": 0, "membership_id": None} for d in _unsorted_docs(tx)]
    return [{"document_id": r["document_id"], "state": r["state"], "origin": r["origin"], "origin_run_id": r["origin_run_id"], "revision": r["revision"], "membership_id": r["id"]}
            for r in tx.q("SELECT m.* FROM memberships m JOIN documents d ON d.id=m.document_id WHERE m.roll_id=? AND m.state IN ('auto','confirmed') AND d.visibility='active' ORDER BY m.created_at, m.document_id", roll_id)]


def roll_view(tx: Any, r: dict[str, Any], members: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    members = members if members is not None else roll_members(tx, r["id"])
    ids = [m["document_id"] for m in members]
    last = None
    if ids:
        last = tx.val(f"SELECT MAX(captured_at) FROM captures WHERE document_id IN ({','.join('?' * len(ids))})", *ids)
    return {"roll_id": r["id"], "name": r["name"], "kind": r["kind"], "user_named": bool(r["user_named"]), "reason": r["reason"],
            "tags": loads(r["keywords"], []), "example": loads(r["example"]), "count": len(ids), "color": roll_color(tx, r["id"]), "last_captured_at": last, "revision": r["revision"],
            "created_at": r["created_at"]}


class ListRolls:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, scope: str = "recent", cursor: str | None = None, limit: int = 50) -> dict[str, Any]:
        """홈·전체 선반: 고정 카테고리 7개(표시 순서·고정 색, 비어도 자리 유지) + 담긴 자료가 있을 때만 맨 끝 ‘미분류 · N개’.
        사용자 목적별 모음(purpose)은 ‘내 모음’(collections)으로 따로, 전환 전 예전 자동 주제 통은 legacy로 따로 준다."""
        from inkwell.classification.categories import ROLL_IDS
        ensure_colors(self.d)
        with self.d.db.read() as tx:
            views = [roll_view(tx, r) for r in tx.q("SELECT * FROM rolls WHERE deleted_at IS NULL")]
            by = {v["roll_id"]: v for v in views}
            cats = [by[i] for i in ROLL_IDS if i in by]
            uns = by.get(UNSORTED)
            shelf = cats + ([uns] if uns and uns["count"] else [])
            recent = lambda xs: sorted(xs, key=lambda v: (v["last_captured_at"] is None, -(datetime.fromisoformat(v["last_captured_at"]).timestamp() if v["last_captured_at"] else 0), v["roll_id"]))  # noqa: E731
            collections = recent([v for v in views if v["kind"] == "purpose"])
            legacy = recent([v for v in views if v["kind"] == "topic" and v["count"]])
            total_docs = tx.val("SELECT COUNT(*) FROM documents WHERE visibility='active'")
            if scope == "targets":  # ‘이동…’·끌어 놓기 목적지: 기본 위치 7개 + 내 모음(미분류 제외)
                return {"items": cats + sorted(collections, key=lambda v: v["name"]), "categories": cats, "collections": collections}
            if scope in ("recent", "all"):
                return {"items": shelf, "collections": collections, "legacy": legacy, "total_rolls": len(shelf) + len(collections) + len(legacy),
                        "total_documents": total_docs, "more": 0, "unsorted_count": (uns or {}).get("count", 0)}
            if scope == "targets":  # ‘이동…’·끌어 놓기 목적지: 빈 통도(방금 만든 통) 포함, 미분류 제외
                return {"items": sorted((v for v in views if v["kind"] != "system" and (v["count"] or v["kind"] == "purpose" or v["user_named"])), key=lambda v: v["name"])}
            shelf = order_shelf([ShelfRoll(v["roll_id"], v["count"], datetime.fromisoformat(v["last_captured_at"]) if v["last_captured_at"] else None) for v in views],
                                5 if scope == "recent" else None)
            by = {v["roll_id"]: v for v in views}
            items = [by[s.roll_id] for s in shelf]
            total_docs = tx.val("SELECT COUNT(*) FROM documents WHERE visibility='active'")
            if scope == "all":
                start = int(cursor or 0)
                page = items[start:start + limit]
                return {"items": page, "total_rolls": len(items), "total_documents": total_docs, "next_cursor": str(start + limit) if start + limit < len(items) else None}
            nonempty = sum(1 for v in views if v["count"])
            return {"items": items, "total_rolls": nonempty, "total_documents": total_docs, "more": max(0, nonempty - len(items))}


def frame_view(tx: Any, doc: dict[str, Any], m: dict[str, Any] | None) -> dict[str, Any]:
    from inkwell.catalog.application import classify_state
    from inkwell.extraction.application import ai_states

    st = ai_states(tx, doc["current_version_id"] or "")
    v = tx.one("SELECT * FROM versions WHERE id=?", doc["current_version_id"]) or {}
    prof = tx.one("SELECT title, summary, ownership FROM version_profiles WHERE version_id=?", doc["current_version_id"] or "") or {}
    segs = tx.q("SELECT id, kind, raw_text, locator, cells FROM segments WHERE version_id=? AND generation=? ORDER BY ordinal LIMIT 8", v.get("id"), v.get("index_generation"))
    ov = tx.one("SELECT value FROM overrides WHERE version_id=? AND target='summary' AND stable_key=''", v.get("id") or "")
    memo = tx.q("SELECT id, body, revision, segment_id FROM annotations WHERE version_id=? ORDER BY created_at", v.get("id") or "")
    others = [{**x, "color": roll_color(tx, x["id"])} for x in tx.q("SELECT r.id, r.name, m.state FROM memberships m JOIN rolls r ON r.id=m.roll_id WHERE m.document_id=? AND m.state IN ('auto','confirmed') AND r.deleted_at IS NULL", doc["id"])]
    folders = tx.q("SELECT DISTINCT f.id, COALESCE(f.title_override, f.title) AS name FROM folder_entries e JOIN documents f ON f.id=e.folder_id WHERE e.source_document_id=? AND f.visibility='active'", doc["id"])
    return {
        "document_id": doc["id"], "version_id": v.get("id"), "title": display_title(doc), "format": v.get("format"), "ext": v.get("ext"),
        "text_status": v.get("text_status"), "ai_status": v.get("ai_status"), "coverage": loads(v.get("coverage"), {}),
        "summary": (ov or {}).get("value") or prof.get("summary"), "ownership": prof.get("ownership"),
        "preview": [{"segment_id": s["id"], "kind": s["kind"], "text": s["raw_text"][:240], "label": Locator.from_dict(loads(s["locator"])).label(), "cells": loads(s["cells"])} for s in segs],
        "membership": {k: m[k] for k in ("state", "origin", "origin_run_id", "revision", "membership_id")} if m else None,
        "annotations": memo, "rolls": others, "folders": folders, **st, "classify_state": classify_state(tx, doc, st), "kind": doc["kind"],
        **(_folder_frame(tx, doc) if doc["kind"] == "folder" else {}),
    }


def _folder_frame(tx: Any, doc: dict[str, Any]) -> dict[str, Any]:
    """폴더 카드 컷: 요약 자리에 파일·하위 폴더 수(폴더는 AI 요약·분류를 하지 않음)."""
    from inkwell.folders.application import folder_stats
    fs = folder_stats(tx, doc["id"])
    return {"folder": fs, "summary": f"파일 {fs['files']:,}개 · 하위 폴더 {fs['dirs']:,}개", "summary_state": "folder", "analysis_pending": False}


class ListFrames:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, roll_id: str, document_id: str | None = None) -> dict[str, Any]:
        ensure_colors(self.d)
        with self.d.db.read() as tx:
            r = tx.one("SELECT * FROM rolls WHERE id=? AND deleted_at IS NULL", roll_id)
            if not r:
                raise NotInScope("필름통을 찾지 못했어요")
            members = roll_members(tx, roll_id)
            frames = []
            for m in members:
                doc = tx.one("SELECT * FROM documents WHERE id=?", m["document_id"])
                frames.append(frame_view(tx, doc, m))
            pos = next((i for i, f in enumerate(frames) if f["document_id"] == document_id), None) if document_id else None
            if document_id and pos is None:
                raise NotInScope("이 통에서 볼 수 없는 자료예요")
            return {"roll": roll_view(tx, r, members), "frames": frames, "position": pos}


class RenameRoll:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, roll_id: str, name: str, expected_revision: int) -> dict[str, Any]:
        if not name.strip():
            raise Invalid("이름이 비었어요")
        with self.d.db.uow() as tx:
            r = tx.one("SELECT * FROM rolls WHERE id=? AND deleted_at IS NULL", roll_id)
            if not r or r["kind"] in ("system", "category"):
                raise NotInScope("기본 필름통(고정 카테고리·미분류)은 이름을 바꿀 수 없어요")
            if r["revision"] != expected_revision:
                raise Conflict("다른 곳에서 먼저 바꿨어요", latest=roll_view(tx, r))
            # 사용자 지정 이름은 재분류 후에도 유지, ID는 그대로(저장 요청이 같은 통을 따라감)
            tx.x("UPDATE rolls SET name=?, norm_name=?, user_named=1, revision=revision+1, edited_since_create=1 WHERE id=?", name.strip(), normalize_name(name), roll_id)
            return roll_view(tx, tx.one("SELECT * FROM rolls WHERE id=?", roll_id))


class SetMembership:
    """PUT /rolls/{id}/members/{document_id}: confirmed/excluded. 같은 상태로 재시도해도 컷·Capture 수 불변."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, roll_id: str, document_id: str, state: str, expected_revision: int | None = None) -> dict[str, Any]:
        now = self.d.now()
        with self.d.db.uow() as tx:
            r = tx.one("SELECT * FROM rolls WHERE id=? AND deleted_at IS NULL", roll_id)
            if not r or r["kind"] == "system":
                raise NotInScope("소속을 바꿀 수 없는 통이에요")
            active_document(tx, document_id)
            cur = tx.one("SELECT * FROM memberships WHERE roll_id=? AND document_id=?", roll_id, document_id)
            mv = MembershipView(cur["roll_id"], cur["document_id"], cur["state"], cur["origin"], cur["origin_run_id"], cur["revision"]) if cur else None
            new_state, origin = user_set_state(mv, state)
            if cur:
                if cur["state"] == new_state:
                    return dict(cur)
                if expected_revision is not None and cur["revision"] != expected_revision:
                    raise Conflict("소속이 이미 바뀌었어요", latest=cur)
                # 사용자가 확정·제외하면 revision이 올라 되돌리기 대상에서 빠진다
                tx.x("UPDATE memberships SET state=?, revision=revision+1, updated_at=? WHERE id=?", new_state, now, cur["id"])
                if r["kind"] == "purpose":
                    tx.x("UPDATE rolls SET edited_since_create=1 WHERE id=?", roll_id)
                return tx.one("SELECT * FROM memberships WHERE id=?", cur["id"])
            mid = self.d.ids.new("mem")
            tx.insert("memberships", {"id": mid, "roll_id": roll_id, "document_id": document_id, "state": new_state, "origin": origin,
                                      "reason": dumps({"by": "user"}), "created_at": now, "updated_at": now})
            if r["kind"] == "purpose":
                tx.x("UPDATE rolls SET edited_since_create=1 WHERE id=?", roll_id)
            return tx.one("SELECT * FROM memberships WHERE id=?", mid)


class CreatePurposeRoll:
    """사용자가 직접 목적 통을 만든다(빈 통은 선반에 보이지 않음)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, name: str) -> dict[str, Any]:
        if not name.strip():
            raise Invalid("이름이 비었어요")
        with self.d.db.uow() as tx:
            rid = self.d.ids.new("roll")
            tx.insert("rolls", {"id": rid, "name": name.strip(), "norm_name": normalize_name(name), "kind": "purpose", "user_named": 1,
                                "reason": "직접 만든 목적 통", "created_at": self.d.now(), "edited_since_create": 1})
            return roll_view(tx, tx.one("SELECT * FROM rolls WHERE id=?", rid))


class TrashRoll:
    """필름통을 휴지통으로(2026-12-07 사용자 결정: 통과 안의 자료 모두).
    통에 보이는 활성 자료를 모두 휴지통으로 옮기고, 통은 지운 표시(deleted_at)만 한다. 소속 기록은 지우지 않아 되돌리면 그대로 돌아온다.
    미분류(시스템 통)는 계산으로 채우는 통이라 자료만 옮기고 통 자체는 남긴다.
    사용처: POST /rolls/{rid}/trash(메인 화면 필름통을 휴지통 버튼에 끌어다 놓기), 되돌리기는 UntrashRoll."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, roll_id: str) -> dict[str, Any]:
        now = self.d.now()
        with self.d.db.uow() as tx:
            r = tx.one("SELECT * FROM rolls WHERE id=? AND deleted_at IS NULL", roll_id)
            if not r:
                raise NotInScope("필름통을 찾지 못했어요")
            ids = [m["document_id"] for m in roll_members(tx, roll_id)]
            for did in ids:
                tx.x("UPDATE documents SET visibility='trash', trashed_at=?, revision=revision+1 WHERE id=? AND visibility='active'", now, did)
            if r["kind"] not in ("system", "category"):  # 고정 카테고리는 자리를 유지(자료만 휴지통으로)
                tx.x("UPDATE rolls SET deleted_at=?, revision=revision+1 WHERE id=?", now, roll_id)
            return {"roll_id": roll_id, "name": r["name"], "system": r["kind"] in ("system", "category"), "document_ids": ids, "trashed": len(ids)}


class UntrashRoll:
    """필름통 휴지통 되돌리기: 그때 옮긴 자료를 복원하고 통을 되살린다(소속·위치·메모 그대로)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, roll_id: str, document_ids: list[str]) -> dict[str, Any]:
        now = self.d.now()
        with self.d.db.uow() as tx:
            r = tx.one("SELECT * FROM rolls WHERE id=?", roll_id)
            if not r:
                raise NotInScope("필름통을 찾지 못했어요")
            n = 0
            for did in document_ids or []:
                n += tx.x("UPDATE documents SET visibility='active', trashed_at=NULL, revision=revision+1 WHERE id=? AND visibility='trash'", did)
                tx.x("UPDATE jobs SET status='queued', error_code=NULL, updated_at=? WHERE status='paused' AND error_code='in_trash' "
                     "AND version_id IN (SELECT id FROM versions WHERE document_id=?)", now, did)
            tx.x("UPDATE rolls SET deleted_at=NULL, revision=revision+1 WHERE id=?", roll_id)
            return {"roll_id": roll_id, "restored": n}
