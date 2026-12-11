"""버전 후보·비교·분리(R04)와 근거 지도·관계(R05) 유스케이스."""
from __future__ import annotations

from typing import Any

from inkwell.shared.app import Deps, active_document, active_version, display_title, dumps, loads
from inkwell.shared.kernel import Conflict, Invalid, Locator, NotInScope, compact
from inkwell.versions.domain import Row, compare_paragraphs, compare_tables, summarize_changes


ACCEPTS = {"accept": "keep", "accept_keep": "keep", "accept_trash_old": "trash_old"}


def _segs(tx: Any, vid: str) -> list[dict[str, Any]]:
    """비교용 구간(현재 색인 세대): id·본문·위치·표 셀·표시 위치."""
    out = []
    for s in tx.q("SELECT s.id, s.raw_text, s.locator, s.cells FROM segments s JOIN versions v ON v.id=s.version_id WHERE s.version_id=? AND s.generation=v.index_generation ORDER BY s.ordinal", vid):
        loc = loads(s["locator"], {})
        out.append({"id": s["id"], "text": s["raw_text"], "locator": loc, "cells": loads(s["cells"]), "label": Locator.from_dict(loc).label()})
    return out


def detect_revisions(tx: Any, d: Deps, vid: str) -> None:
    """텍스트·표가 추출되는 즉시(AI 요약·임베딩을 기다리지 않고) 수정본 후보를 찾는다.
    - ‘수정본 추가’로 올린 파일은 이미 대상 문서와 후보가 있어 다른 자료와 비교하지 않는다.
    - 일반 업로드: 기본 파일명·버전 표기·본문 겹침 단서로 후보만 제안. 바이트가 같은 파일은 이 단계에 오지 않는다(중복 경로)."""
    from inkwell.versions.domain import revision_clues
    if tx.val("SELECT 1 FROM version_candidates WHERE new_version_id=?", vid):
        return
    v = tx.one("SELECT v.*, d.visibility FROM versions v JOIN documents d ON d.id=v.document_id WHERE v.id=?", vid)
    if not v or v["visibility"] != "active" or v["predecessor_id"] or tx.val("SELECT COUNT(*) FROM versions WHERE document_id=?", v["document_id"]) > 1:
        return  # 이미 버전이 있는 문서에 들어온 새 버전은 묻지 않는다
    family = lambda f: {"xlsx": "sheet", "csv": "sheet", "md": "text", "text": "text", "docx": "doc", "hwp": "doc", "hwpx": "doc"}.get(f or "", f)
    mine = " ".join(s["raw_text"] for s in tx.q("SELECT raw_text FROM segments WHERE version_id=? AND generation=? ORDER BY ordinal", vid, v["index_generation"]))
    if len(mine.strip()) < 20:
        return
    # ponytail: 최근 활성 문서 300건과만 비교(글자 3-gram). 자료가 수만 건이면 색인(MinHash 등)으로 바꿀 것
    for o in tx.q("SELECT v.id, v.document_id, v.original_name, v.format, v.index_generation, d.title FROM documents d JOIN versions v ON v.id=d.current_version_id "
                  "WHERE d.visibility='active' AND d.kind NOT IN ('folder','url') AND d.id<>? ORDER BY d.created_at DESC LIMIT 300", v["document_id"]):
        if family(o["format"]) != family(v["format"]):
            continue
        if tx.val("SELECT 1 FROM version_candidates WHERE old_document_id=? AND new_version_id IN (SELECT id FROM versions WHERE document_id=?) AND state='separated'", o["document_id"], v["document_id"]):
            continue
        other = " ".join(s["raw_text"] for s in tx.q("SELECT raw_text FROM segments WHERE version_id=? AND generation=? ORDER BY ordinal", o["id"], o["index_generation"]))
        r = revision_clues(v["original_name"], o["original_name"] or o["title"], mine, other)
        if r.candidate:
            tx.x("INSERT OR IGNORE INTO version_candidates(id, new_version_id, old_document_id, clues, state, created_at, source) VALUES (?,?,?,?,?,?,?)",
                 d.ids.new("vc"), vid, o["document_id"], dumps(list(r.clues)), "pending", d.now(), "auto")


def pair_token(nv: dict[str, Any], old_vid: str | None, ov: dict[str, Any]) -> str:
    """비교한 버전 쌍과 색인 세대. 화면이 본 비교와 확정 시점의 쌍이 같은지 확인하는 표(오래 열린 화면·두 탭)."""
    return f"{old_vid}:{ov.get('index_generation')}|{nv['id']}:{nv['index_generation']}"


def readiness(nv: dict[str, Any], ov: dict[str, Any]) -> dict[str, Any]:
    """확정 가능 여부: 두 버전 모두 본문 추출이 끝나야 비교가 준비된다. 처리 중과 실패를 구분한다."""
    sts = {"new": nv.get("text_status"), "old": ov.get("text_status")}
    if any(x in ("queued", "running", None) for x in sts.values()):
        return {"state": "processing", "message": "새 파일 글자를 읽는 중이에요 · 변경점이 나온 뒤에 확정할 수 있어요" if sts["new"] != "succeeded" else "이전 버전 글자를 읽는 중이에요"}
    if any(x != "succeeded" for x in sts.values()):
        return {"state": "failed", "message": "글자를 읽지 못해 변경점을 비교할 수 없어요 · 원본을 직접 열어 보거나 다시 추출해 주세요"}
    return {"state": "ready", "message": None}


def pair_clues(tx: Any, c: dict[str, Any], nv: dict[str, Any], old_vid: str | None, ov: dict[str, Any]) -> list[str]:
    """단서는 지금 보여 주는 버전 쌍으로 다시 계산(최신본이 바뀌면 겹침률도 새 쌍 기준). 저장된 단서 중 겹침률이 아닌 것은 유지."""
    from inkwell.versions.domain import revision_clues
    saved = [x for x in loads(c["clues"], []) if "겹침" not in x]
    if readiness(nv, ov)["state"] != "ready":
        return saved + ["본문 겹침 계산 대기"]
    txt = lambda vid: " ".join(r["raw_text"] for r in tx.q("SELECT s.raw_text FROM segments s JOIN versions v ON v.id=s.version_id WHERE s.version_id=? AND s.generation=v.index_generation ORDER BY s.ordinal", vid))  # noqa: E731
    sim = revision_clues(None, None, txt(nv["id"]), txt(old_vid))
    return saved + [f"본문 {round(sim.similarity * 100)}% 겹침"]


def blocked(tx: Any, nv: dict[str, Any], od: dict[str, Any]) -> str | None:
    """새 파일이 이미 다른 문서의 버전 이력에 들어가 있으면(현재 규칙상 옮길 수 없음) 확정 불가 사유."""
    if nv["document_id"] != od["id"] and tx.val("SELECT COUNT(*) FROM versions WHERE document_id=?", nv["document_id"]) != 1:
        name = display_title(tx.one("SELECT * FROM documents WHERE id=?", nv["document_id"]))
        return f"이 수정본 파일은 이미 ‘{name}’ 문서의 버전 이력에 들어 있어 확정할 수 없어요 · 별도 자료로 유지하거나 나중에 결정해 주세요"
    return None


class VersionCandidates:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def _view(self, tx: Any, c: dict[str, Any]) -> dict[str, Any] | None:
        nv = tx.one("SELECT v.*, d.title, d.title_override, d.visibility FROM versions v JOIN documents d ON d.id=v.document_id WHERE v.id=?", c["new_version_id"])
        od = tx.one("SELECT * FROM documents WHERE id=?", c["old_document_id"])
        if not nv or not od or nv["visibility"] != "active" or od["visibility"] != "active":
            return None
        if c["state"] in ("pending", "deferred") and nv["document_id"] == od["id"]:
            return None  # 이미 같은 문서의 버전(다른 후보 확정 등)이라 더 이상 후보가 아님
        ov = tx.one("SELECT original_name, text_status, index_generation FROM versions WHERE id=?", od["current_version_id"]) or {}
        why = blocked(tx, nv, od)
        return {**c, "clues": pair_clues(tx, c, nv, od["current_version_id"], ov), "result": loads(c.get("result")),
                "token": pair_token(nv, od["current_version_id"], ov), "ready": {"state": "blocked", "message": why} if why else readiness(nv, ov),
                "new": {"document_id": nv["document_id"], "version_id": nv["id"], "title": nv["title_override"] or nv["title"], "original_name": nv["original_name"], "issued_at": nv["issued_at"], "text_status": nv["text_status"]},
                "old": {"document_id": od["id"], "version_id": od["current_version_id"], "title": display_title(od), "original_name": ov.get("original_name"), "text_status": ov.get("text_status")}}

    def list(self, document_ids: list[str] | None = None) -> list[dict[str, Any]]:
        with self.d.db.read() as tx:
            out = []
            for c in tx.q("SELECT * FROM version_candidates WHERE state IN ('pending','deferred') ORDER BY created_at"):
                v = self._view(tx, c)
                if v and v["ready"]["state"] != "blocked" and (not document_ids or v["new"]["document_id"] in document_ids or v["old"]["document_id"] in document_ids):
                    out.append(v)
            return out

    def get(self, cid: str) -> dict[str, Any]:
        """후보 한 건 + 변경점(무엇이 달라졌는지 먼저). 비교할 때마다 최신 상태로 다시 계산한다."""
        with self.d.db.read() as tx:
            c = tx.one("SELECT * FROM version_candidates WHERE id=?", cid)
            v = self._view(tx, c) if c else None
            if not v:
                raise NotInScope("이 후보는 더 이상 유효하지 않아요(다른 후보를 먼저 확정했거나 이미 처리·휴지통) · 처리함에서 최신 상태를 확인해 주세요")
        v["compare"] = CompareVersions(self.d).execute(v["old"]["version_id"], v["new"]["version_id"])
        return v

    def link(self, original_document_id: str, revision_document_id: str) -> dict[str, Any]:
        """원본 상세의 ‘수정본 추가 → 이미 올린 자료 선택’: 저장된 두 자료를 재업로드 없이 수정본 후보로 잇는다.
        버전 관계는 아직 바꾸지 않는다(비교 화면에서 ‘최신본으로 지정’을 확정할 때 decide가 기존 규칙대로 반영).
        같은 자료·이미 같은 문서·여러 버전이 있는 자료는 거절, 같은 요청을 반복하면 같은 후보를 돌려준다."""
        from inkwell.versions.domain import revision_clues
        if original_document_id == revision_document_id:
            raise Invalid("같은 자료는 자기 수정본으로 고를 수 없어요")
        with self.d.db.uow() as tx:
            od, nd = (tx.one("SELECT * FROM documents WHERE id=?", x) for x in (original_document_id, revision_document_id))
            if not nd:  # 확정하면 수정본 문서는 원본 문서의 버전으로 합쳐져 따로 남지 않는다
                raise Conflict("고른 자료는 이미 다른 자료의 버전으로 합쳐졌어요 · 버전 목록에서 확인해 주세요")
            if not od or od["visibility"] != "active" or nd["visibility"] != "active":
                raise NotInScope("두 자료 모두 활성 상태여야 해요(휴지통·폴더 안 자료는 고를 수 없어요)")
            if "folder" in (od["kind"], nd["kind"]) or "url" in (od["kind"], nd["kind"]):
                raise Invalid("파일 자료끼리만 수정본으로 비교할 수 있어요")
            if tx.val("SELECT COUNT(*) FROM versions WHERE document_id=?", revision_document_id) != 1:
                raise Invalid("고른 자료에는 이미 여러 버전이 있어요 · 그 자료를 원본으로 열고 ‘수정본 추가’로 이어 주세요")
            nv = nd["current_version_id"]
            c = tx.one("SELECT * FROM version_candidates WHERE new_version_id=? AND old_document_id=?", nv, original_document_id)
            if c and c["state"] == "accepted":
                raise Conflict("이미 이 자료의 최신본으로 지정했어요", latest={"id": c["id"], "state": "accepted"})
            if c:  # 반복 선택: 같은 후보(별도 유지·나중으로 했던 것도 사용자가 다시 고르면 다시 비교)
                tx.x("UPDATE version_candidates SET state='pending', decided_at=NULL, source='user' WHERE id=?", c["id"])
                return {"id": c["id"], "state": "pending", "existing": True}
            seg = lambda vid: " ".join(r["raw_text"] for r in tx.q("SELECT s.raw_text FROM segments s JOIN versions v ON v.id=s.version_id WHERE s.version_id=? AND s.generation=v.index_generation ORDER BY s.ordinal", vid))
            names = {r["id"]: r["original_name"] for r in tx.q("SELECT id, original_name FROM versions WHERE id IN (?,?)", nv, od["current_version_id"])}
            r = revision_clues(names.get(nv) or nd["title"], names.get(od["current_version_id"]) or od["title"], seg(nv), seg(od["current_version_id"]))
            cid = self.d.ids.new("vc")
            tx.x("INSERT INTO version_candidates(id, new_version_id, old_document_id, clues, state, created_at, source) VALUES (?,?,?,?,?,?,?)",
                 cid, nv, original_document_id, dumps(["사용자가 직접 고름", *r.clues]), "pending", self.d.now(), "user")
        return {"id": cid, "state": "pending", "existing": False}

    def decide(self, cid: str, decision: str, expected_old_version_id: str | None = None, token: str | None = None) -> dict[str, Any]:
        """한 트랜잭션(BEGIN IMMEDIATE)에서 후보 상태와 현재 소속을 확인하고 적용한다.
        - 이미 승인한 후보를 다시 승인(더블클릭·재전송·두 탭) → 저장해 둔 결과를 그대로 돌려준다.
        - 두 버전이 이미 같은 문서면 삭제·재병합 없이 처리한다.
        - 화면이 본 기존 문서의 최신 버전과 지금이 다르면 409(최신 후보 화면을 다시 보여주고 다시 판단)."""
        if decision not in (*ACCEPTS, "separate", "defer"):
            raise Invalid("decision은 accept_keep·accept_trash_old·separate·defer예요")
        now = self.d.now()
        trash_vid = None
        with self.d.db.uow() as tx:
            c = tx.one("SELECT * FROM version_candidates WHERE id=?", cid)
            if not c:
                raise NotInScope("후보를 찾지 못했어요")
            if c["state"] == "accepted":
                prev = loads(c["result"], {"id": cid, "state": "accepted"})
                if decision in ACCEPTS:
                    return prev  # 같은 승인 재전송: 같은 결과
                raise Conflict("이미 같은 문서의 버전으로 묶었어요", latest=prev)
            if c["state"] == "separated" and decision != "separate":
                raise Conflict("이미 별도 자료로 유지하기로 했어요", latest={"id": cid, "state": "separated"})
            if decision not in ACCEPTS:
                st = "separated" if decision == "separate" else "deferred"
                tx.x("UPDATE version_candidates SET state=?, decided_at=? WHERE id=?", st, now, cid)
                return {"id": cid, "state": st}
            nv = active_version(tx, c["new_version_id"])
            old = active_document(tx, c["old_document_id"])
            why = blocked(tx, nv, old)
            if why:
                raise Conflict(why, status="blocked", latest=self._view(tx, c))
            if not token:  # 비교 확인값(버전 쌍·추출 세대) 없이는 최신본을 바꾸지 않는다
                raise Conflict("비교 확인값이 없어요 · 변경점 화면을 다시 열어 최신 비교를 확인한 뒤 확정해 주세요", latest=self._view(tx, c))
            if expected_old_version_id and old["current_version_id"] != expected_old_version_id:
                raise Conflict("비교하던 사이 기존 문서의 최신 버전이 바뀌었어요. 최신 상태로 다시 비교해 주세요", latest=self._view(tx, c))
            ov = tx.one("SELECT original_name, text_status, index_generation FROM versions WHERE id=?", old["current_version_id"]) or {}
            rd = readiness(nv, ov)  # 처리 중·실패면 최신본·버전 이력을 바꾸지 않는다(오래 열린 화면·중복 요청 포함)
            if rd["state"] != "ready":
                raise Conflict(rd["message"], status=rd["state"], latest=self._view(tx, c))
            if token != pair_token(nv, old["current_version_id"], ov):
                raise Conflict("화면이 본 비교 이후 자료가 바뀌었어요. 최신 비교를 다시 보고 확정해 주세요", latest=self._view(tx, c))
            prev_current = old["current_version_id"]
            src_doc = nv["document_id"]
            if src_doc != old["id"]:
                # 새 버전 하나만 기존 문서로 옮기고 이전 원본·메모는 그대로 둔다
                tx.x("UPDATE versions SET document_id=?, predecessor_id=?, order_basis='user' WHERE id=?", old["id"], prev_current, nv["id"])
                tx.x("UPDATE captures SET document_id=? WHERE document_id=?", old["id"], src_doc)
                for m in tx.q("SELECT * FROM memberships WHERE document_id=? AND state='confirmed'", src_doc):  # 사용자가 확정한 소속만 넘긴다
                    tx.x("INSERT OR IGNORE INTO memberships(id, roll_id, document_id, state, origin, origin_run_id, revision, reason, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         self.d.ids.new("mem"), m["roll_id"], old["id"], m["state"], m["origin"], None, m["revision"], m["reason"], m["created_at"], now)
                tx.x("UPDATE aliases SET document_id=? WHERE document_id=?", old["id"], src_doc)
                tx.x("DELETE FROM documents WHERE id=? AND NOT EXISTS (SELECT 1 FROM versions WHERE document_id=?)", src_doc, src_doc)
            # 사용자가 최신본으로 지정 → 발행일이 없어도 새 파일이 기본으로 열린다
            tx.x("UPDATE documents SET current_version_id=?, revision=revision+1 WHERE id=?", nv["id"], old["id"])
            # 제목이 이전 파일명에서 자동으로 온 것이면 새 파일명으로(사용자가 고친 제목은 title_override라 그대로)
            stem = lambda n: (n or "").rsplit(".", 1)[0]
            if prev_current and nv["original_name"] and old["title"] == stem(tx.one("SELECT original_name FROM versions WHERE id=?", prev_current)["original_name"]):
                tx.x("UPDATE documents SET title=? WHERE id=?", stem(nv["original_name"]), old["id"])
            res = {"id": cid, "state": "accepted", "document_id": old["id"], "current_version_id": nv["id"], "previous_version_id": prev_current,
                   "current_basis": "사용자가 최신본으로 지정", "previous": "휴지통" if ACCEPTS[decision] == "trash_old" else "유지"}
            if ACCEPTS[decision] == "trash_old" and prev_current and prev_current != nv["id"]:
                res["trashed_version_id"] = trash_vid = prev_current
                _trash_version(tx, self.d, prev_current)
            tx.x("UPDATE version_candidates SET state='accepted', decided_at=?, result=? WHERE id=?", now, dumps(res), cid)
            # 같은 새 파일의 다른 후보는 더 묻지 않는다
            tx.x("UPDATE version_candidates SET state='separated', decided_at=? WHERE new_version_id=? AND id<>? AND state IN ('pending','deferred')", now, nv["id"], cid)
            # 최신본이 바뀌어 더 이상 성립하지 않는 후보 정리: 새 파일이 이미 이 문서의 버전이 된 후보(예: 이전 최신본을 새 파일로 가리키던 후보)
            tx.x("UPDATE version_candidates SET state='separated', decided_at=? WHERE id<>? AND state IN ('pending','deferred') AND new_version_id IN (SELECT id FROM versions WHERE document_id=?) AND old_document_id=?",
                 now, cid, old["id"], old["id"])
            from inkwell.extraction.application import enqueue
            enqueue(tx, self.d, nv["id"], "classify", f"revision:{cid}")
        return res


def _trash_version(tx: Any, d: Deps, version_id: str) -> str:
    """버전 하나만 휴지통으로: 보관용 문서(visibility=trash, version_of=원래 문서)로 옮긴다.
    그래서 기본 검색·지도·직접 링크에서 빠지고(기존 휴지통 규칙), 복원하면 원래 문서로 돌아온다. 메모·원본은 버전에 붙어 그대로."""
    v = active_version(tx, version_id)
    doc = tx.one("SELECT * FROM documents WHERE id=?", v["document_id"])
    if doc["current_version_id"] == version_id:
        raise Invalid("지금 기본으로 열리는 버전은 휴지통으로 보낼 수 없어요. 다른 버전을 최신본으로 지정해 주세요")
    if tx.val("SELECT COUNT(*) FROM versions WHERE document_id=?", doc["id"]) < 2:
        raise Invalid("버전이 하나뿐이에요 · 자료 전체를 휴지통으로 보내 주세요")
    hid = d.ids.new("doc")
    now = d.now()
    tx.insert("documents", {"id": hid, "title": f"{(v['original_name'] or '').rsplit('.', 1)[0] or display_title(doc)} · 이전 버전", "kind": doc["kind"], "current_version_id": version_id,
                            "visibility": "trash", "trashed_at": now, "created_at": now, "version_of": doc["id"]})
    tx.x("UPDATE versions SET document_id=? WHERE id=?", hid, version_id)
    tx.x("UPDATE captures SET document_id=? WHERE version_id=?", hid, version_id)
    tx.x("UPDATE documents SET revision=revision+1 WHERE id=?", doc["id"])
    return hid


class TrashVersion:
    """이전 버전만 휴지통으로(문서 전체 휴지통과 별개). 복원은 휴지통의 ‘복원’(RestoreDocument)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, version_id: str) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            doc_id = active_version(tx, version_id)["document_id"]
            hid = _trash_version(tx, self.d, version_id)
        return {"version_id": version_id, "document_id": doc_id, "trash_document_id": hid}


class DetachVersion:
    """잘못 묶은 버전 분리: 원본·이력·근거 ID·메모를 보존한 채 새 문서로."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, version_id: str) -> dict[str, Any]:
        now = self.d.now()
        with self.d.db.uow() as tx:
            v = active_version(tx, version_id)
            doc = tx.one("SELECT * FROM documents WHERE id=?", v["document_id"])
            others = tx.q("SELECT * FROM versions WHERE document_id=? AND id<>? ORDER BY created_at", doc["id"], version_id)
            if not others:
                raise Invalid("버전이 하나뿐이라 분리할 수 없어요")
            nd = self.d.ids.new("doc")
            tx.insert("documents", {"id": nd, "title": (v["original_name"] or doc["title"]).rsplit(".", 1)[0], "kind": doc["kind"], "current_version_id": version_id, "created_at": now})
            tx.x("UPDATE versions SET document_id=?, predecessor_id=NULL WHERE id=?", nd, version_id)
            tx.x("UPDATE versions SET predecessor_id=? WHERE predecessor_id=?", v["predecessor_id"], version_id)
            tx.x("UPDATE captures SET document_id=? WHERE version_id=?", nd, version_id)
            if doc["current_version_id"] == version_id:
                tx.x("UPDATE documents SET current_version_id=?, revision=revision+1 WHERE id=?", others[-1]["id"], doc["id"])
            # 다시 후보로 묻지 않도록 분리 기록
            tx.x("INSERT OR IGNORE INTO version_candidates(id, new_version_id, old_document_id, clues, state, created_at, decided_at) VALUES (?,?,?,?,?,?,?)",
                 self.d.ids.new("vc"), version_id, doc["id"], "[]", "separated", now, now)
            return {"document_id": nd, "version_id": version_id, "from_document_id": doc["id"]}


def _rows(tx: Any, vid: str) -> list[Row]:
    out = []
    for s in tx.q("SELECT * FROM segments WHERE version_id=? AND kind='row' AND generation=(SELECT index_generation FROM versions WHERE id=?) ORDER BY ordinal", vid, vid):
        cells = loads(s["cells"], {})
        sem = cells.get("semantics") or {}
        if not sem.get("item"):
            continue
        loc = Locator.from_dict(loads(s["locator"]))
        vals = {k: str(sem[k]) for k in ("수량", "단가", "합계") if k in sem}
        out.append(Row(loc.sheet or "", str(sem["item"]), str(sem.get("spec", "")), str(sem.get("unit", "")), vals, loc.range or ""))
    return out


def _unverified(lv: dict[str, Any], rv: dict[str, Any], ls: list[dict[str, Any]], rs: list[dict[str, Any]]) -> list[str]:
    """추출 한계로 확인하지 못한 변경(‘비교하지 못함’)."""
    out = []
    for name, v, segs in (("이전", lv, ls), ("새", rv, rs)):
        cov = loads(v.get("coverage"), {}) or {}
        if v["format"] == "image":
            out.append(f"{name} 파일은 이미지라 글자 변경을 비교하지 못함 · 양쪽 원본을 나란히 확인해 주세요")
        elif not segs:
            out.append(f"{name} 파일에서 글자를 추출하지 못해 비교하지 못함 · {cov.get('reason') or v['text_status']}")
        elif v["text_status"] != "succeeded" or cov.get("reason"):
            out.append(f"{name} 파일은 일부만 추출돼 나머지 부분은 비교하지 못함 · {cov.get('reason') or v['text_status']}")
        pages, tp = cov.get("pages"), cov.get("text_pages")
        if pages and isinstance(tp, list):
            ocr = set(cov.get("ocr_pages") or [])
            miss = [p for p in range(1, pages + 1) if p not in tp and p not in ocr]
            if miss:
                out.append(f"{name} 파일 p.{', p.'.join(map(str, miss[:8]))}{' 등' if len(miss) > 8 else ''}은 글자가 없어(그림·스캔) 비교하지 못함")
    if ls and rs and lv.get("blob_id") != rv.get("blob_id") and [compact(s["text"]) for s in ls] == [compact(s["text"]) for s in rs]:
        out.append("글자는 같아요 · 서식·그림·도형 차이는 비교하지 못함")
    return out


SHEETS = {"xlsx", "xls", "csv", "ods"}


class CompareVersions:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, left_version_id: str, right_version_id: str) -> dict[str, Any]:
        with self.d.db.read() as tx:
            lv, rv = active_version(tx, left_version_id), active_version(tx, right_version_id)
            same_doc = lv["document_id"] == rv["document_id"]
            lr, rr = _rows(tx, lv["id"]), _rows(tx, rv["id"])
            out: dict[str, Any] = {"left": {"version_id": lv["id"], "document_id": lv["document_id"], "format": lv["format"]},
                                   "right": {"version_id": rv["id"], "document_id": rv["document_id"], "format": rv["format"]},
                                   "identity": "같은 문서의 버전" if same_doc else "서로 다른 문서(버전 변경으로 계산하지 않음)"}
            ls, rs = _segs(tx, lv["id"]), _segs(tx, rv["id"])
            out["changes"] = summarize_changes(ls, rs) if ls and rs else []
            out["unverified"] = _unverified(lv, rv, ls, rs)
            if lr and rr and {lv["format"], rv["format"]} <= SHEETS:  # 문서(DOCX 등) 속 표는 changes(본문·표 함께)로 보여준다
                ch = compare_tables(lr, rr)
                out["mode"] = "table"
                out["rows"] = [c.to_dict() for c in ch if c.kind != "same"]
                out["unchanged"] = sum(1 for c in ch if c.kind == "same")
                out["ambiguous"] = [c.to_dict() for c in ch if c.kind == "ambiguous"]
                return out
            if lv["format"] == "image" or rv["format"] == "image":
                out["mode"] = "side_by_side"
                out["limit"] = "이미지는 내용 비교 대신 양쪽 원본을 나란히 보여줘요"
                return out
            gl = lambda v: [s["raw_text"] for s in tx.q("SELECT raw_text FROM segments WHERE version_id=? AND generation=? ORDER BY ordinal", v["id"], v["index_generation"])]
            pl, pr = gl(lv), gl(rv)
            if not pl or not pr:
                out["mode"] = "side_by_side"
                out["limit"] = "추출한 본문이 부족해 양쪽 원본만 보여줘요"
                return out
            out["mode"] = "text"
            out["paragraphs"] = compare_paragraphs(pl, pr)
            return out


# ───────────────────────── 근거 지도·관계 (R05) ─────────────────────────
def _ev_loc(raw: Any) -> dict[str, Any] | None:
    """지도 카드에 짧게 붙일 근거 위치(종류·표기)."""
    ev = loads(raw) if isinstance(raw, str) else raw
    if not isinstance(ev, dict) or not ev.get("label"):
        return None
    return {"kind": (ev.get("locator") or {}).get("kind"), "label": ev["label"]}


class Graph:
    MAX_NODES, MAX_EDGES = 150, 300

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, root: str | None = None, depth: int = 1, review_state: str | None = None, origin: str | None = None, cursor: str | None = None) -> dict[str, Any]:
        with self.d.db.read() as tx:
            docs = {r["id"]: r for r in tx.q("SELECT d.*, v.format FROM documents d JOIN versions v ON v.id=d.current_version_id WHERE d.visibility='active'")}
            ver_doc = {r["id"]: r["document_id"] for r in tx.q("SELECT id, document_id FROM versions")}
            rolls = {r["id"]: r for r in tx.q("SELECT * FROM rolls WHERE kind='category' AND deleted_at IS NULL")}  # 지도 최상위 = 고정 카테고리(미분류는 화면이 계산)
            mem = [m for m in tx.q("SELECT * FROM memberships WHERE state IN ('auto','confirmed')") if m["document_id"] in docs and m["roll_id"] in rolls]
            rels = []
            for r in tx.q("SELECT * FROM relations ORDER BY created_at"):
                a, b = ver_doc.get(r["source_version_id"]), ver_doc.get(r["target_version_id"])
                if a not in docs or b not in docs:
                    continue
                if r["review_state"] == "hidden" and review_state != "hidden":
                    continue
                if review_state == "confirmed" and r["review_state"] != "confirmed":
                    continue
                if origin and r["origin"] != origin:
                    continue
                rels.append({**r, "a": a, "b": b})
            nodes: dict[str, dict[str, Any]] = {}
            edges: list[dict[str, Any]] = []
            for rid, r in rolls.items():
                n = sum(1 for m in mem if m["roll_id"] == rid)
                if n:
                    nodes[f"roll:{rid}"] = {"id": f"roll:{rid}", "type": "topic", "roll_id": rid, "label": r["name"], "kind": r["kind"], "count": n}
            for did, dd in docs.items():
                nodes[f"doc:{did}"] = {"id": f"doc:{did}", "type": "document", "document_id": did, "version_id": dd["current_version_id"], "label": display_title(dd), "format": dd["format"]}
            for m in mem:
                edges.append({"id": f"mem:{m['id']}", "type": "membership", "source": f"doc:{m['document_id']}", "target": f"roll:{m['roll_id']}", "state": m["state"], "origin": m["origin"]})
            for r in rels:
                edges.append({"id": r["id"], "type": "relation", "source": f"doc:{r['a']}", "target": f"doc:{r['b']}", "relation_type": r["relation_type"], "origin": r["origin"],
                              "review_state": r["review_state"], "source_version_id": r["source_version_id"], "target_version_id": r["target_version_id"],
                              "source_loc": _ev_loc(r["source_evidence"]), "target_loc": _ev_loc(r["target_evidence"])})
            if root:
                key = root if ":" in root else (f"roll:{root}" if root in rolls else f"doc:{root}")
                if key not in nodes:
                    raise NotInScope("지도에서 찾을 수 없는 자료예요")
                keep = {key}
                frontier = {key}
                for _ in range(max(1, depth)):
                    nxt = set()
                    for e in edges:
                        if e["source"] in frontier:
                            nxt.add(e["target"])
                        if e["target"] in frontier:
                            nxt.add(e["source"])
                    frontier = nxt - keep
                    keep |= nxt
                nodes = {k: v for k, v in nodes.items() if k in keep}
                edges = [e for e in edges if e["source"] in keep and e["target"] in keep]
            all_nodes = list(nodes.values())
            start = int(cursor or 0)
            page_nodes = all_nodes[start:start + self.MAX_NODES]
            ids = {n["id"] for n in page_nodes}
            page_edges = [e for e in edges if e["source"] in ids and e["target"] in ids][: self.MAX_EDGES]
            return {"nodes": page_nodes, "edges": page_edges, "total_nodes": len(all_nodes), "total_edges": len(edges),
                    "truncated": len(all_nodes) > start + self.MAX_NODES or len(page_edges) < len([e for e in edges if e["source"] in ids and e["target"] in ids]),
                    "next_cursor": str(start + self.MAX_NODES) if len(all_nodes) > start + self.MAX_NODES else None,
                    "document_count": sum(1 for n in all_nodes if n["type"] == "document")}


class Relations:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def get(self, rid: str) -> dict[str, Any]:
        with self.d.db.read() as tx:
            r = tx.one("SELECT * FROM relations WHERE id=?", rid)
            if not r:
                raise NotInScope("연결을 찾지 못했어요")
            a, b = active_version(tx, r["source_version_id"]), active_version(tx, r["target_version_id"])
            da, db = tx.one("SELECT * FROM documents WHERE id=?", a["document_id"]), tx.one("SELECT * FROM documents WHERE id=?", b["document_id"])
            return {**r, "source_evidence": loads(r["source_evidence"]), "target_evidence": loads(r["target_evidence"]), "history": loads(r["history"], []),
                    "source": {"document_id": da["id"], "title": display_title(da), "version_id": a["id"]},
                    "target": {"document_id": db["id"], "title": display_title(db), "version_id": b["id"]}}

    def review(self, rid: str, action: str, expected_revision: int | None = None) -> dict[str, Any]:
        """확정·숨김·복원. origin은 그대로 둔다(추정 관계를 확정해도 제안 출처 보존)."""
        to = {"confirm": "confirmed", "hide": "hidden", "restore": "suggested"}.get(action)
        if not to:
            raise Invalid("action은 confirm·hide·restore예요")
        with self.d.db.uow() as tx:
            r = tx.one("SELECT * FROM relations WHERE id=?", rid)
            if not r:
                raise NotInScope("연결을 찾지 못했어요")
            if expected_revision is not None and r["revision"] != expected_revision:
                raise Conflict("연결이 이미 바뀌었어요", latest=r)
            hist = loads(r["history"], []) + [{"from": r["review_state"], "to": to, "at": self.d.now()}]
            tx.x("UPDATE relations SET review_state=?, revision=revision+1, history=? WHERE id=?", to, dumps(hist), rid)
        return self.get(rid)
