"""사용자가 직접 정리하기(2026-12-08): 파일을 필름통·폴더로 ‘이동’ 또는 ‘추가로 담기’, 되돌리기, 주제 색, ‘같은 주제로 지정’.

- 이동 = 지금 보고 있는 통(또는 폴더)에서 빼고 고른 곳에 넣는다. 다른 통의 소속은 그대로다.
- 통에서 빼기는 소속을 excluded(사용자)로, 담기는 confirmed(사용자)로 남긴다. 재분류는 둘 다 바꾸지 않고(plan_reclassify),
  사용자가 직접 담은 자료는 AI가 다른 자동 소속을 새로 붙이거나 떼지 않는다(extraction.reclassify의 pinned).
- 폴더로 담으면 원래 자료(원본·버전·메모)를 그대로 두고 폴더 항목으로 연결한다(같은 자료는 폴더에 한 번만).
- 파일 원본·버전·메모는 어떤 경우에도 새로 만들거나 지우지 않는다.
"""
from __future__ import annotations

from typing import Any

from inkwell.rolls.domain import choose_color
from inkwell.shared.app import Deps, active_document, dumps, loads
from inkwell.shared.kernel import Invalid, NotInScope, normalize_name

PLACE_KINDS = ("roll", "folder")


def _roll(tx: Any, rid: str) -> dict[str, Any]:
    r = tx.one("SELECT * FROM rolls WHERE id=? AND deleted_at IS NULL", rid)
    if not r or r["kind"] == "system":
        raise NotInScope("담을 수 없는 필름통이에요")
    return r


def _folder(tx: Any, fid: str) -> dict[str, Any]:
    f = tx.one("SELECT * FROM documents WHERE id=? AND kind='folder' AND visibility='active'", fid)
    if not f:
        raise NotInScope("폴더 카드를 찾지 못했어요")
    return f


def _snap(tx: Any, kind: str, pid: str, did: str) -> dict[str, Any]:
    if kind == "roll":
        return {"kind": "roll", "id": pid, "row": tx.one("SELECT * FROM memberships WHERE roll_id=? AND document_id=?", pid, did)}
    return {"kind": "folder", "id": pid, "rows": tx.q("SELECT * FROM folder_entries WHERE folder_id=? AND source_document_id=?", pid, did)}


def places_of(tx: Any, did: str) -> dict[str, Any]:
    """자료가 지금 들어 있는 통·폴더(‘이동…’ 선택창의 ‘지금 위치’)."""
    rolls = tx.q("SELECT r.id, r.name, r.kind, m.state, m.origin FROM memberships m JOIN rolls r ON r.id=m.roll_id "
                 "WHERE m.document_id=? AND m.state IN ('auto','confirmed') AND r.deleted_at IS NULL AND r.kind<>'system' ORDER BY r.name", did)
    folders = tx.q("SELECT DISTINCT d.id, COALESCE(d.title_override, d.title) AS name FROM folder_entries e JOIN documents d ON d.id=e.folder_id "
                   "WHERE e.source_document_id=? AND d.visibility='active' ORDER BY name", did)
    return {"rolls": [{**r, "color": roll_color(tx, r["id"])} for r in rolls], "folders": folders}


class Places:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, did: str) -> dict[str, Any]:
        with self.d.db.read() as tx:
            active_document(tx, did)
            return places_of(tx, did)


class PlaceDocument:
    """POST /documents/{did}/place {to:{kind,id}, from:{kind,id}|null, mode:'move'|'add'} → 결과와 되돌리기 정보."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, did: str, to: dict[str, Any], frm: dict[str, Any] | None, mode: str) -> dict[str, Any]:
        if mode not in ("move", "add"):
            raise Invalid("mode는 move 또는 add예요")
        to = to or {}
        if to.get("kind") not in PLACE_KINDS or not to.get("id"):
            raise Invalid("옮길 곳을 골라 주세요")
        frm = frm if mode == "move" and frm and frm.get("kind") in PLACE_KINDS and frm.get("id") else None
        if frm and frm["kind"] == to["kind"] and frm["id"] == to["id"]:
            raise Invalid("지금 있는 곳과 같은 곳이에요")
        now = self.d.now()
        with self.d.db.uow() as tx:
            doc = active_document(tx, did)
            dest = _roll(tx, to["id"]) if to["kind"] == "roll" else _folder(tx, to["id"])
            if to["kind"] == "folder" and doc["kind"] == "folder":
                raise Invalid("폴더 카드는 필름통에만 담을 수 있어요")
            if to["kind"] == "folder" and to["id"] == did:
                raise Invalid("자기 자신에게는 담을 수 없어요")
            undo = [_snap(tx, to["kind"], to["id"], did)] + ([_snap(tx, frm["kind"], frm["id"], did)] if frm else [])
            # 1) 목적지에 담기
            if to["kind"] == "roll":
                cur = tx.one("SELECT * FROM memberships WHERE roll_id=? AND document_id=?", to["id"], did)
                if cur:
                    tx.x("UPDATE memberships SET state='confirmed', origin='user', revision=revision+1, updated_at=?, reason=? WHERE id=?", now, dumps({"by": "user", "how": mode}), cur["id"])
                else:
                    tx.insert("memberships", {"id": self.d.ids.new("mem"), "roll_id": to["id"], "document_id": did, "state": "confirmed", "origin": "user",
                                              "reason": dumps({"by": "user", "how": mode}), "created_at": now, "updated_at": now})
                if dest["kind"] == "purpose":
                    tx.x("UPDATE rolls SET edited_since_create=1 WHERE id=?", to["id"])
            else:
                self._link(tx, to["id"], doc, now)
            # 2) 이동이면 지금 보던 곳에서만 빼기(다른 통 소속은 그대로)
            if frm:
                if frm["kind"] == "roll":
                    _roll(tx, frm["id"])
                    cur = tx.one("SELECT * FROM memberships WHERE roll_id=? AND document_id=?", frm["id"], did)
                    if cur:
                        tx.x("UPDATE memberships SET state='excluded', origin='user', revision=revision+1, updated_at=? WHERE id=?", now, cur["id"])
                    else:  # 보던 통에 기록이 없어도(경합) 다시 자동으로 들어오지 않게 제외로 남긴다
                        tx.insert("memberships", {"id": self.d.ids.new("mem"), "roll_id": frm["id"], "document_id": did, "state": "excluded", "origin": "user",
                                                  "reason": dumps({"by": "user", "how": "move"}), "created_at": now, "updated_at": now})
                else:
                    tx.x("DELETE FROM folder_entries WHERE folder_id=? AND source_document_id=?", frm["id"], did)
            name = dest["name"] if to["kind"] == "roll" else (dest["title_override"] or dest["title"])
            return {"document_id": did, "to": {**to, "name": name, "color": roll_color(tx, to["id"]) if to["kind"] == "roll" else None},
                    "mode": mode, "undo": dumps(undo), "places": places_of(tx, did)}

    def _link(self, tx: Any, fid: str, doc: dict[str, Any], now: str) -> None:
        """폴더 카드에 기존 자료를 연결(원본 Blob 공유, 메모·버전은 원래 자료에). 이미 있으면 그대로(한 번만 보임)."""
        if tx.val("SELECT 1 FROM folder_entries WHERE folder_id=? AND source_document_id=?", fid, doc["id"]):
            return
        from inkwell.folders.application import guess_mime
        v = tx.one("SELECT v.blob_id, v.mime, v.original_name, b.size FROM versions v JOIN blobs b ON b.id=v.blob_id WHERE v.id=?", doc["current_version_id"])
        if not v:
            raise Invalid("원본 파일이 없는 자료는 폴더에 담을 수 없어요")
        base = (v["original_name"] or doc["title_override"] or doc["title"]).replace("/", "／")
        name, k = base, 2
        while tx.val("SELECT 1 FROM folder_entries WHERE folder_id=? AND path=?", fid, name):  # 같은 이름 파일이 이미 있으면 ‘이름 (2).확장자’
            stem, dot, ext = base.rpartition(".")
            name = f"{stem} ({k}).{ext}" if dot and stem else f"{base} ({k})"
            k += 1
        tx.x("INSERT INTO folder_entries(folder_id, path, parent, name, blob_id, size, mime, source_document_id, added_at, by_user) VALUES (?,?,?,?,?,?,?,?,?,1)",
             fid, name, "", name, v["blob_id"], v["size"], guess_mime(name, v["mime"] or ""), doc["id"], now)


class UndoPlace:
    """POST /documents/{did}/place/undo {undo} → 이동 직전 소속·폴더 항목으로 되돌린다."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, did: str, undo: str) -> dict[str, Any]:
        snaps = loads(undo, None)
        if not isinstance(snaps, list) or not snaps:
            raise Invalid("되돌릴 정보가 없어요")
        with self.d.db.uow() as tx:
            active_document(tx, did)
            for s in snaps:
                if s.get("kind") == "roll":
                    tx.x("DELETE FROM memberships WHERE roll_id=? AND document_id=?", s["id"], did)
                    row = s.get("row")
                    if row:
                        if row.get("document_id") != did or row.get("roll_id") != s["id"]:
                            raise Invalid("되돌릴 정보가 이 자료와 맞지 않아요")
                        tx.insert("memberships", row)
                elif s.get("kind") == "folder":
                    tx.x("DELETE FROM folder_entries WHERE folder_id=? AND source_document_id=?", s["id"], did)
                    for row in s.get("rows") or []:
                        if row.get("source_document_id") != did or row.get("folder_id") != s["id"]:
                            raise Invalid("되돌릴 정보가 이 자료와 맞지 않아요")
                        tx.insert("folder_entries", row)
            return {"document_id": did, "places": places_of(tx, did)}


# ───────── 주제 색 ─────────
def topic_key(tx: Any, r: dict[str, Any]) -> str:
    """처음 색을 정할 때의 주제 키. AI가 만든 통 이름이 ‘한정어 + 중심 낱말’이고 앞 낱말들이 모두 그 통 자료의 세부 태그면
    (‘유럽 식문화’: ‘유럽’이 태그) 중심 낱말을 키로 써서 같은 중심 주제의 통(‘라틴아메리카 식문화’)과 같은 색이 된다.
    사용자가 이름 붙인 통·요청 통은 이름 전체가 키다."""
    words = r["name"].split()
    if r["kind"] == "topic" and not r["user_named"] and len(words) > 1:
        tags = {normalize_name(t) for row in tx.q("SELECT p.tags, p.topics FROM memberships m JOIN documents d ON d.id=m.document_id "
                                                 "JOIN version_profiles p ON p.version_id=d.current_version_id WHERE m.roll_id=? AND m.state IN ('auto','confirmed')", r["id"])
                for t in loads(row["tags"], []) + [x.get("name", "") for x in loads(row["topics"], [])]}
        if tags and all(normalize_name(w) in tags for w in words[:-1]) and len(normalize_name(words[-1])) >= 2:
            return "topic:" + normalize_name(words[-1])
    return "topic:" + normalize_name(r["name"])


def ensure_colors(d: Deps) -> None:
    """색이 아직 없는 통에 주제 색을 배정해 저장한다(선반·필름을 그리기 전에). 한 번 정한 색은 바꾸지 않는다."""
    with d.db.read() as tx:
        todo = tx.q("SELECT * FROM rolls WHERE deleted_at IS NULL AND kind<>'system' AND (color_key IS NULL OR color_key NOT IN (SELECT key FROM topic_colors)) ORDER BY created_at, id")
    if not todo:
        return
    with d.db.uow() as tx:
        for r in todo:
            key = r["color_key"] or topic_key(tx, r)
            if not tx.val("SELECT 1 FROM topic_colors WHERE key=?", key):
                used = {x["key"]: x["color"] for x in tx.q("SELECT key, color FROM topic_colors")}
                shelf = [x["color"] for x in tx.q("SELECT DISTINCT t.key, t.color FROM rolls r JOIN topic_colors t ON t.key=r.color_key WHERE r.deleted_at IS NULL "
                                                  "AND EXISTS (SELECT 1 FROM memberships m JOIN documents dd ON dd.id=m.document_id WHERE m.roll_id=r.id AND m.state IN ('auto','confirmed') AND dd.visibility='active')")]
                tx.insert("topic_colors", {"key": key, "color": choose_color(used, shelf), "created_at": d.now()})
            tx.x("UPDATE rolls SET color_key=? WHERE id=?", key, r["id"])


def roll_color(tx: Any, rid: str) -> int | None:
    return tx.val("SELECT t.color FROM rolls r JOIN topic_colors t ON t.key=r.color_key WHERE r.id=?", rid)


class SameTopic:
    """POST /rolls/{rid}/same-topic {roll_id} → 이 통을 그 통과 같은 주제로(색만 맞춤, 파일 구성은 그대로)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, rid: str, other: str) -> dict[str, Any]:
        if rid == other:
            raise Invalid("다른 통을 골라 주세요")
        ensure_colors(self.d)
        with self.d.db.uow() as tx:
            a, b = _roll(tx, rid), _roll(tx, other)
            if a["kind"] == "category":  # 고정 카테고리의 색은 바꾸지 않는다(내 모음 색만 다른 통에 맞출 수 있음)
                raise Invalid("고정 카테고리 통의 색은 바꿀 수 없어요")
            tx.x("UPDATE rolls SET color_key=?, revision=revision+1 WHERE id=?", b["color_key"], a["id"])
            return {"roll_id": rid, "same_as": other, "color": roll_color(tx, rid), "name": a["name"], "other_name": b["name"]}


class ListFolders:
    """GET /folders → 담을 수 있는 폴더 카드 목록(‘이동…’ 선택창)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self) -> dict[str, Any]:
        with self.d.db.read() as tx:
            return {"items": tx.q("SELECT d.id, COALESCE(d.title_override, d.title) AS name, (SELECT COUNT(*) FROM folder_entries e WHERE e.folder_id=d.id) AS files "
                                  "FROM documents d WHERE d.kind='folder' AND d.visibility='active' ORDER BY name")}
