"""폴더 보관(2026-12-07): 폴더 하나 = 자료 한 건(폴더 카드).

- 폴더를 고르거나 Finder에서 놓으면 CreateFolder로 폴더 카드를 만들고, AddFolderFiles로 안의 파일을 원래 상대 경로대로 넣는다.
  파일은 기존 원본 저장소(내용 해시 Blob)에 실제로 보관한다 → Finder에서 원래 폴더를 옮기거나 지워도 열 수 있다.
- 안의 파일은 documents에 만들지 않는다 → 메인 화면·선반·전체 검색에 낱개로 나오지 않고, 추출·AI 작업도 생기지 않는다.
  전체 검색은 폴더 이름(문서 제목)으로 폴더 카드를 찾는다. 안의 파일은 BrowseFolder의 이름 찾기로 찾는다.
- 예전에 낱개 자료로 들어온 폴더는 MergeCandidates로 업로드 기록(같은 요청·같은 루트 경로)을 확인하고 MergeIntoFolder로 묶는다.
  묶인 자료는 지우지 않고 visibility='folded'로 숨긴다(원본·메모·버전 그대로). UnfoldFolder로 되돌린다.
사용처: adapters/http/app.py의 /api/v1/folders… 경로, catalog.PurgeDocument(폴더 영구 삭제 시 원본 참조 계산).
"""
from __future__ import annotations

import mimetypes
from dataclasses import dataclass
from typing import Any, Iterable

from inkwell.shared.app import Deps, dumps, loads
from inkwell.shared.kernel import Conflict, Invalid, NotInScope

MAX_PATH = 1024


def clean_path(path: str) -> str:
    """상대 경로 검사: 위로 올라가기('..')·절대 경로·빈 이름을 막는다. 역슬래시는 '/'로."""
    p = (path or "").replace("\\", "/").strip("/")
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if not parts or any(x == ".." for x in parts) or len(p) > MAX_PATH:
        raise Invalid("폴더 안 경로가 올바르지 않아요")
    return "/".join(parts)


def guess_mime(name: str, stored: str) -> str:
    if stored and stored not in ("application/octet-stream", ""):
        return stored
    g, _ = mimetypes.guess_type(name)
    if not g and name.lower().endswith((".md", ".kt", ".kts", ".gradle", ".yml", ".yaml", ".toml", ".properties")):
        g = "text/plain"
    return g or "application/octet-stream"


def folder_doc(tx: Any, folder_id: str, visibility: str = "active") -> dict[str, Any]:
    d = tx.one("SELECT * FROM documents WHERE id=? AND kind='folder' AND visibility=?", folder_id, visibility)
    if not d:
        raise NotInScope("현재 볼 수 없는 폴더예요(휴지통이거나 삭제됨)")
    return d


def folder_stats(tx: Any, folder_id: str) -> dict[str, Any]:
    """카드 요약용: 파일 수·하위 폴더 수·용량. document_card가 부른다."""
    r = tx.one("SELECT COUNT(*) n, COALESCE(SUM(size),0) b FROM folder_entries WHERE folder_id=?", folder_id) or {"n": 0, "b": 0}
    dirs: set[str] = set()
    for p in tx.q("SELECT DISTINCT parent FROM folder_entries WHERE folder_id=? AND parent<>''", folder_id):
        parts = p["parent"].split("/")
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    return {"files": r["n"], "dirs": len(dirs), "bytes": r["b"]}


def _new_folder(tx: Any, d: Deps, name: str, rid: str, channel: str, now: str, coverage: dict[str, Any] | None = None) -> str:
    """폴더 문서 + 버전(원본 없음, 추출·AI 작업 없음) + 수집 기록."""
    did, vid = d.ids.new("doc"), d.ids.new("ver")
    tx.insert("documents", {"id": did, "title": name, "kind": "folder", "created_at": now})
    tx.insert("versions", {"id": vid, "document_id": did, "blob_id": None, "created_at": now, "ext": "", "mime": "inode/directory",
                           "original_name": name, "format": "folder", "order_basis": "capture_order",
                           "text_status": "succeeded", "ai_status": "skipped", "coverage": dumps(coverage) if coverage else None})
    tx.x("UPDATE documents SET current_version_id=? WHERE id=?", vid, did)
    tx.insert("captures", {"id": d.ids.new("cap"), "version_id": vid, "document_id": did, "captured_at": now, "channel": channel,
                           "original_name": name, "client_request_id": rid, "item_key": f"folder:{name}", "item_fingerprint": f"folder:{name}",
                           "source_path": name})
    return did


class CreateFolder:
    """POST /folders {client_request_id, name}. 같은 요청 키로 다시 보내면 같은 폴더(재시도·이어 올리기)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, client_request_id: str, name: str, channel: str = "drop") -> dict[str, Any]:
        if not client_request_id:
            raise Invalid("client_request_id가 필요해요")
        name = (name or "").strip().strip("/")
        if not name or "/" in name or len(name) > 200:
            raise Invalid("폴더 이름이 올바르지 않아요")
        with self.d.db.uow() as tx:
            c = tx.one("SELECT document_id FROM captures WHERE client_request_id=? AND item_key=?", client_request_id, f"folder:{name}")
            if c:
                return {"document_id": c["document_id"], "status": "existing"}
            did = _new_folder(tx, self.d, name, client_request_id, channel, self.d.now())
            return {"document_id": did, "status": "saved"}


@dataclass
class FolderFile:
    path: str              # 폴더 안 상대 경로(루트 이름 제외)
    mime: str
    chunks: Iterable[bytes]
    last_modified: str | None = None


class AddFolderFiles:
    """POST /folders/{id}/files. 파일마다 결과(saved/existing/failed). 같은 경로·같은 내용이면 existing(재시도 안전)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, folder_id: str, files: list[FolderFile]) -> list[dict[str, Any]]:
        d = self.d
        with d.db.read() as tx:
            folder_doc(tx, folder_id)
        out = []
        for f in files:
            try:
                path = clean_path(f.path)
                blob = d.blobs.put_stream(f.chunks)  # 트랜잭션 밖에서 원본부터 영구 경로에(DB 잠금을 짧게)
                name = path.rsplit("/", 1)[-1]
                parent = path.rsplit("/", 1)[0] if "/" in path else ""
                now = d.now()
                with d.db.uow() as tx:
                    brow = tx.one("SELECT id FROM blobs WHERE sha256=?", blob.sha256)
                    bid = brow["id"] if brow else d.ids.new("blob")
                    if not brow:
                        tx.insert("blobs", {"id": bid, "sha256": blob.sha256, "size": blob.size, "mime": guess_mime(name, f.mime), "storage_key": blob.storage_key, "created_at": now})
                    cur = tx.one("SELECT blob_id FROM folder_entries WHERE folder_id=? AND path=?", folder_id, path)
                    if cur and cur["blob_id"] == bid:
                        out.append({"path": f.path, "status": "existing"})
                        continue
                    if cur:  # 같은 경로에 다른 내용: 마지막에 보낸 것으로(폴더를 다시 올린 경우)
                        tx.x("UPDATE folder_entries SET blob_id=?, size=?, mime=?, last_modified=?, added_at=? WHERE folder_id=? AND path=?",
                             bid, blob.size, guess_mime(name, f.mime), f.last_modified, now, folder_id, path)
                    else:
                        tx.insert("folder_entries", {"folder_id": folder_id, "path": path, "parent": parent, "name": name, "blob_id": bid, "size": blob.size,
                                                     "mime": guess_mime(name, f.mime), "last_modified": f.last_modified, "added_at": now})
                    tx.x("UPDATE documents SET revision=revision+1 WHERE id=?", folder_id)
                out.append({"path": f.path, "status": "saved"})
            except Invalid as e:
                out.append({"path": f.path, "status": "failed", "message": e.message})
            except Exception as e:  # 한 파일 실패가 나머지를 막지 않는다
                out.append({"path": f.path, "status": "failed", "message": f"저장하지 못했어요({type(e).__name__})"})
        with d.db.uow() as tx:  # 폴더 카드 한 장의 대표 위치(고정 카테고리) 판단: 내부 경로 목록으로(하위 파일을 선반에 풀지 않음)
            from inkwell.extraction.application import enqueue
            fv = tx.val("SELECT current_version_id FROM documents WHERE id=?", folder_id)
            n = tx.val("SELECT COUNT(*) FROM folder_entries WHERE folder_id=?", folder_id)
            if fv and not tx.val("SELECT 1 FROM jobs WHERE version_id=? AND stage='classify' AND status='queued'", fv):  # 나눠 올려도 대기 작업은 하나
                enqueue(tx, d, fv, "classify", f"{fv}:folder:{n}")
        return out


class BrowseFolder:
    """GET /folders/{id}/entries?dir=수업&q=메모. 하위 폴더·파일 목록(원래 구조), q가 있으면 폴더 전체에서 이름 찾기."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, folder_id: str, dir: str = "", q: str | None = None) -> dict[str, Any]:
        dir = clean_path(dir) if dir else ""
        with self.d.db.read() as tx:
            doc = folder_doc(tx, folder_id)
            counts: dict[str, int] = {}
            for r in tx.q("SELECT parent, COUNT(*) n FROM folder_entries WHERE folder_id=? GROUP BY parent", folder_id):
                counts[r["parent"]] = r["n"]
            if dir and not any(p == dir or p.startswith(dir + "/") for p in counts):
                raise NotInScope("폴더 안에 그런 하위 폴더가 없어요")
            children: dict[str, int] = {}
            pre = dir + "/" if dir else ""
            for p, n in counts.items():
                if p != dir and (p.startswith(pre) if pre else p != ""):
                    head = p[len(pre):].split("/", 1)[0]
                    children[head] = children.get(head, 0) + n  # 하위 폴더 전체 파일 수
            cols = "path, parent, name, size, mime, last_modified, source_document_id"
            if q and q.strip():
                files = tx.q(f"SELECT {cols} FROM folder_entries WHERE folder_id=? AND instr(lower(name), lower(?)) > 0 ORDER BY path LIMIT 300", folder_id, q.strip())
            else:
                files = tx.q(f"SELECT {cols} FROM folder_entries WHERE folder_id=? AND parent=? ORDER BY name", folder_id, dir)
            for f in files:  # 묶기로 들어온 파일: 예전 자료에 단 메모를 함께 보여준다(메모는 원래 자료에 그대로 있음)
                f["notes"] = [a["body"] for a in tx.q("SELECT a.body FROM annotations a JOIN versions v ON v.id=a.version_id WHERE v.document_id=? ORDER BY a.created_at", f["source_document_id"])] if f["source_document_id"] else []
            crumbs = [{"name": doc["title_override"] or doc["title"], "dir": ""}]
            if dir:
                parts = dir.split("/")
                crumbs += [{"name": parts[i], "dir": "/".join(parts[:i + 1])} for i in range(len(parts))]
            return {"folder_id": folder_id, "title": doc["title_override"] or doc["title"], "dir": dir, "breadcrumbs": crumbs, "query": q or None,
                    "dirs": [{"name": k, "dir": pre + k, "files": v} for k, v in sorted(children.items())], "files": files, "stats": folder_stats(tx, folder_id),
                    "merged": bool({"merged_from", "grouped_from"} & set(loads(tx.val("SELECT coverage FROM versions WHERE id=?", doc["current_version_id"]), {}) or {}))}


class OpenFolderFile:
    """GET /folders/{id}/file?path=수업/1주차.pdf → 보관해 둔 원본 바이트."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, folder_id: str, path: str) -> tuple[bytes, str, str]:
        path = clean_path(path)
        with self.d.db.read() as tx:
            folder_doc(tx, folder_id)
            e = tx.one("SELECT e.name, e.mime, b.storage_key FROM folder_entries e JOIN blobs b ON b.id=e.blob_id WHERE e.folder_id=? AND e.path=?", folder_id, path)
            if not e:
                raise NotInScope("폴더 안에 그런 파일이 없어요")
        return self.d.blobs.read(e["storage_key"]), guess_mime(e["name"], e["mime"]), e["name"]


# ───────────────────────── 예전에 낱개로 들어온 폴더 묶기 ─────────────────────────
def _scan(tx: Any) -> dict[str, dict[str, Any]]:
    """활성 자료의 수집 기록을 루트 폴더 이름별로 모은다. 경로 기록(source_path)이 있는 수집만 근거로 쓴다."""
    groups: dict[str, dict[str, Any]] = {}
    rows = tx.q("SELECT c.document_id, c.client_request_id, c.source_path, c.captured_at FROM captures c JOIN documents d ON d.id=c.document_id "
                "WHERE d.visibility='active' AND d.kind<>'folder' AND c.source_path IS NOT NULL AND instr(c.source_path, '/') > 0")
    for r in rows:
        root = r["source_path"].split("/", 1)[0]
        g = groups.setdefault(root, {"root": root, "requests": {}, "docs": {}})
        g["requests"].setdefault(r["client_request_id"], {"request_id": r["client_request_id"], "first": r["captured_at"], "last": r["captured_at"], "files": 0})
        q = g["requests"][r["client_request_id"]]
        q["first"], q["last"], q["files"] = min(q["first"], r["captured_at"]), max(q["last"], r["captured_at"]), q["files"] + 1
        g["docs"].setdefault(r["document_id"], []).append((r["client_request_id"], r["source_path"][len(root) + 1:]))
    return groups


def _check(tx: Any, root: str, g: dict[str, Any], request_ids: set[str]) -> tuple[dict[str, list[str]], list[dict[str, Any]]]:
    """묶을 자료(문서 → 폴더 안 경로들)와, 확실하지 않아 묶지 않을 자료(+부족한 정보)를 가른다."""
    ok: dict[str, list[str]] = {}
    unclear: list[dict[str, Any]] = []
    for did, caps in g["docs"].items():
        mine = [p for rid, p in caps if rid in request_ids]
        if not mine:
            continue
        title = tx.val("SELECT COALESCE(title_override, title) FROM documents WHERE id=?", did)
        others = tx.q("SELECT client_request_id, source_path, channel FROM captures WHERE document_id=?", did)
        outside = [o for o in others if o["client_request_id"] not in request_ids or not (o["source_path"] or "").startswith(root + "/")]
        if outside:
            unclear.append({"document_id": did, "title": title, "paths": mine,
                            "reason": "이 폴더 업로드 말고 다른 경로나 다른 업로드로도 들어온 기록이 있어 어느 쪽 자료인지 확실하지 않아요"})
            continue
        if tx.val("SELECT 1 FROM memberships m JOIN rolls r ON r.id=m.roll_id WHERE m.document_id=? AND m.state='confirmed' AND r.deleted_at IS NULL", did):
            unclear.append({"document_id": did, "title": title, "paths": mine,
                            "reason": "직접 필름통에 넣어 확정한 자료라, 폴더로 숨기면 그 통에서 빠져요(직접 확인 필요)"})
            continue
        ok[did] = sorted(set(mine))
    # 같은 업로드 요청인데 경로 기록이 없는 자료: 같은 폴더였는지 증명할 수 없다
    ph = ",".join("?" * len(request_ids))
    if request_ids:
        for r in tx.q(f"SELECT DISTINCT c.document_id, COALESCE(d.title_override, d.title) AS title FROM captures c JOIN documents d ON d.id=c.document_id "
                      f"WHERE d.visibility='active' AND c.client_request_id IN ({ph}) AND (c.source_path IS NULL OR instr(c.source_path,'/')=0)", *request_ids):
            if r["document_id"] not in ok:
                unclear.append({"document_id": r["document_id"], "title": r["title"], "paths": [],
                                "reason": "같은 업로드 요청이지만 폴더 안 경로 기록(source_path)이 없어 이 폴더 파일인지 확인할 수 없어요"})
    return ok, unclear


class MergeCandidates:
    """GET /folders/merge-candidates. 루트 폴더 이름별로 '같은 폴더 업로드'였음을 기록으로 보여 준다(묶기 전 확인용)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self) -> dict[str, Any]:
        out = []
        with self.d.db.read() as tx:
            for root, g in sorted(_scan(tx).items()):
                reqs = sorted(g["requests"].values(), key=lambda r: r["first"])
                ok, unclear = _check(tx, root, g, {r["request_id"] for r in reqs})
                if len(ok) + len(unclear) < 2:
                    continue  # 파일 하나는 폴더로 묶을 이유가 없다
                notes = tx.val(f"SELECT COUNT(*) FROM annotations a JOIN versions v ON v.id=a.version_id WHERE v.document_id IN ({','.join('?' * len(ok)) or 'NULL'})", *ok) if ok else 0
                out.append({"root": root, "requests": reqs, "mergeable": len(ok), "files": sum(len(p) for p in ok.values()), "notes": notes,
                            "unclear": unclear[:50], "unclear_count": len(unclear)})
        return {"items": out}


class MergeIntoFolder:
    """POST /folders/merge {root, request_ids, confirm}. 기록으로 확인된 자료만 폴더 카드 하나로 묶는다.
    자료는 지우지 않는다: visibility='folded'(목록·검색·선반에서 숨김), 원본 Blob·버전·메모 그대로, 대기 중 작업은 멈춤(in_folder)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, root: str, request_ids: list[str] | None, confirm: bool) -> dict[str, Any]:
        if not confirm:
            raise Invalid("묶기는 확인이 필요해요(confirm=true)")
        d = self.d
        now = d.now()
        with d.db.uow() as tx:
            g = _scan(tx).get(root)
            if not g:
                raise NotInScope("그 이름으로 폴더 업로드 기록이 있는 자료가 없어요")
            rids = set(request_ids or g["requests"])
            if not rids <= set(g["requests"]):
                raise Invalid("이 폴더의 업로드 기록이 아닌 요청이 섞였어요")
            ok, unclear = _check(tx, root, g, rids)
            if not ok:
                raise Conflict("기록으로 확인된 자료가 없어 묶지 않았어요", unclear=unclear[:50])
            fid = _new_folder(tx, d, root, f"merge:{now}", "merge", now, {"merged_from": sorted(rids), "documents": len(ok)})
            files = 0
            for did, paths in ok.items():
                v = tx.one("SELECT v.blob_id, v.mime, b.size FROM documents doc JOIN versions v ON v.id=doc.current_version_id JOIN blobs b ON b.id=v.blob_id WHERE doc.id=?", did)
                if not v:
                    continue
                for p in paths:
                    path = clean_path(p)
                    tx.x("INSERT OR IGNORE INTO folder_entries(folder_id, path, parent, name, blob_id, size, mime, source_document_id, added_at) VALUES (?,?,?,?,?,?,?,?,?)",
                         fid, path, path.rsplit("/", 1)[0] if "/" in path else "", path.rsplit("/", 1)[-1], v["blob_id"], v["size"], guess_mime(path, v["mime"] or ""), did, now)
                    files += 1
                tx.x("UPDATE documents SET visibility='folded', revision=revision+1 WHERE id=?", did)
                tx.x("UPDATE jobs SET status='paused', error_code='in_folder', updated_at=? WHERE status IN ('queued','running','retryable_error','paused') "
                     "AND COALESCE(error_code,'')<>'in_trash' AND version_id IN (SELECT id FROM versions WHERE document_id=?)", now, did)
            return {"document_id": fid, "folded": len(ok), "files": files, "unclear": unclear[:50], "unclear_count": len(unclear)}


class UnfoldFolder:
    """POST /folders/{id}/unfold {confirm}. 묶기로 만든 폴더를 되돌린다: 숨긴 자료를 다시 보이고, 멈춘 작업을 다시 줄 세우고, 폴더 카드를 지운다."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self, folder_id: str, confirm: bool) -> dict[str, Any]:
        if not confirm:
            raise Invalid("되돌리기는 확인이 필요해요(confirm=true)")
        now = self.d.now()
        with self.d.db.uow() as tx:
            doc = folder_doc(tx, folder_id)
            cov = loads(tx.val("SELECT coverage FROM versions WHERE id=?", doc["current_version_id"]), {}) or {}
            if cov.get("grouped_from"):
                return {"restored": ungroup(tx, self.d, folder_id)}
            if cov.get("merged_from") is None:
                raise Invalid("폴더로 올린 카드는 되돌릴 낱개 자료가 없어요(묶기로 만든 폴더만 되돌릴 수 있어요)")
            ids = [r["source_document_id"] for r in tx.q("SELECT DISTINCT source_document_id FROM folder_entries WHERE folder_id=? AND source_document_id IS NOT NULL", folder_id)]
            for did in ids:
                tx.x("UPDATE documents SET visibility='active', revision=revision+1 WHERE id=? AND visibility='folded'", did)
                tx.x("UPDATE jobs SET status='queued', error_code=NULL, updated_at=? WHERE status='paused' AND error_code='in_folder' "
                     "AND version_id IN (SELECT id FROM versions WHERE document_id=?)", now, did)
            tx.x("DELETE FROM documents WHERE id=?", folder_id)  # 항목은 CASCADE, 원본 Blob은 원래 자료가 계속 참조
        return {"restored": len(ids)}


# ───────────────────────── 여러 폴더를 새 폴더 하나로 모으기(‘AI에게 요청’ group 단계) ─────────────────────────
def group_into(tx: Any, d: Deps, name: str, doc_ids: list[str], run_id: str) -> dict[str, Any]:
    """폴더 카드 여러 개(와 낱개 파일)를 새 폴더 카드 하나의 하위 폴더로 모은다. 원본은 지우지 않고 숨긴다(folded) → 되돌리기 가능.
    같은 이름의 모음 폴더에 이미 다 들어 있으면 아무것도 바꾸지 않는다(같은 요청을 다시 해도 중복 없음)."""
    from inkwell.shared.kernel import normalize_name
    name = (name or "").strip()[:200]
    if not name or "/" in name:
        raise Invalid("새 폴더 이름을 정해 주세요")
    for x in tx.q("SELECT d.id, v.coverage FROM documents d JOIN versions v ON v.id=d.current_version_id WHERE d.kind='folder' AND d.visibility='active'"):
        cov = loads(x["coverage"], {}) or {}
        t = tx.val("SELECT COALESCE(title_override, title) FROM documents WHERE id=?", x["id"])
        if normalize_name(t) == normalize_name(name) and set(doc_ids) <= set(cov.get("grouped_from") or []) | {x["id"]}:
            return {"folder_id": x["id"], "created": False, "moved": [], "already": doc_ids}
    docs = [tx.one("SELECT * FROM documents WHERE id=? AND visibility='active'", i) for i in doc_ids]
    docs = [x for x in docs if x]
    if not docs:
        raise NotInScope("모을 폴더가 없어요")
    now = d.now()
    fid = _new_folder(tx, d, name, f"group:{run_id}", "request", now, {"grouped_from": [x["id"] for x in docs], "run_id": run_id})
    used: set[str] = set()
    files = 0
    for doc in docs:
        title = (doc.get("title_override") or doc["title"]).replace("/", "／")
        base, k = title, 2
        while title in used:  # 같은 이름 폴더 둘이면 ‘이름 (2)’
            title, k = f"{base} ({k})", k + 1
        used.add(title)
        if doc["kind"] == "folder":
            for e in tx.q("SELECT * FROM folder_entries WHERE folder_id=?", doc["id"]):
                p = f"{title}/{e['path']}"
                tx.x("INSERT OR IGNORE INTO folder_entries(folder_id, path, parent, name, blob_id, size, mime, last_modified, source_document_id, added_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     fid, p, p.rsplit("/", 1)[0], e["name"], e["blob_id"], e["size"], e["mime"], e["last_modified"], doc["id"], now)
                files += 1
        else:
            v = tx.one("SELECT v.blob_id, v.mime, v.original_name, b.size FROM versions v JOIN blobs b ON b.id=v.blob_id WHERE v.id=?", doc["current_version_id"])
            if not v:
                continue
            p = (v["original_name"] or title).replace("/", "／")
            tx.x("INSERT OR IGNORE INTO folder_entries(folder_id, path, parent, name, blob_id, size, mime, source_document_id, added_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 fid, p, "", p, v["blob_id"], v["size"], guess_mime(p, v["mime"] or ""), doc["id"], now)
            files += 1
        tx.x("UPDATE documents SET visibility='folded', revision=revision+1 WHERE id=?", doc["id"])
        tx.x("UPDATE jobs SET status='paused', error_code='in_folder', updated_at=? WHERE status IN ('queued','running','retryable_error') "
             "AND version_id IN (SELECT id FROM versions WHERE document_id=?)", now, doc["id"])
    return {"folder_id": fid, "created": True, "moved": [x["id"] for x in docs], "files": files, "already": []}


def ungroup(tx: Any, d: Deps, folder_id: str) -> int:
    """group_into 되돌리기: 숨긴 원본을 다시 보이고 모음 폴더를 지운다(원본 Blob은 원래 자료가 계속 참조)."""
    v = tx.one("SELECT v.coverage FROM documents doc JOIN versions v ON v.id=doc.current_version_id WHERE doc.id=?", folder_id)
    ids = (loads((v or {}).get("coverage"), {}) or {}).get("grouped_from") or []
    now = d.now()
    for i in ids:
        tx.x("UPDATE documents SET visibility='active', revision=revision+1 WHERE id=? AND visibility='folded'", i)
        tx.x("UPDATE jobs SET status='queued', error_code=NULL, updated_at=? WHERE status='paused' AND error_code='in_folder' AND version_id IN (SELECT id FROM versions WHERE document_id=?)", now, i)
    tx.x("DELETE FROM documents WHERE id=?", folder_id)
    return len(ids)
