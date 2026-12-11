"""운영 유스케이스(R09, R10): 상태·로컬 AI 일시 중지/재개·백업·복원.

백업은 DB 스냅샷(SQLite 온라인 백업 API = 일관된 시점)과 그 스냅샷이 참조하는 원본 Blob, 파일 목록·sha256
매니페스트로 만든다. 임시 검색 입력·공고 원문(temp DB·temp 볼륨)과 모델 파일은 넣지 않는다.
복원은 빈 별도 대상에 풀고 해시를 검증한 뒤에만 활성화한다.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from inkwell.shared.app import Deps


# 자동으로 다시 줄 세울 수 있는 멈춤: 모델 미준비·클라우드 오류. 전환 전 대기(mode_switched)·휴지통·폴더는 사용자가 고를 때만
RESUMABLE = "(COALESCE(error_code,'') = 'ai_not_ready' OR error_code LIKE 'cloud_%')"


class AiControl:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def refresh(self) -> dict[str, Any]:
        """ai 서버 상태를 확인해 저장(워커가 주기적으로 부름). api는 저장값만 읽는다."""
        # 지금 모드의 GPT 판단 모델 상태(chatgpt 모드는 토큰·모델·한도만 보고 Ollama에 연결하지 않음) + 로컬 임베더 상태
        from inkwell.search.semantic_index import embedder_of
        status, detail = self.d.ai.status()
        embed = embedder_of(self.d).ready()
        with self.d.db.uow() as tx:
            paused = tx.val("SELECT paused FROM ai_state WHERE id=1")
            tx.x("UPDATE ai_state SET status=?, detail=?, checked_at=? WHERE id=1", "paused" if paused else status, json.dumps({"detail": detail, "embed": embed}, ensure_ascii=False), self.d.now())
            if status == "ready" and not paused:  # 복구(재연결·한도 해제·모델 준비) 후 대기 작업만 중복 없이 재개(같은 지문 행을 다시 queued로)
                tx.x(f"UPDATE jobs SET status='queued', updated_at=? WHERE status='paused' AND {RESUMABLE}", self.d.now())
            if embed:
                tx.x("UPDATE jobs SET status='queued', updated_at=? WHERE status='paused' AND stage='embed' AND error_code='ai_not_ready'", self.d.now())
        return self.get()

    def get(self) -> dict[str, Any]:
        with self.d.db.read() as tx:
            s = tx.one("SELECT * FROM ai_state WHERE id=1")
            waiting = tx.val("SELECT COUNT(*) FROM jobs WHERE status IN ('paused','queued') AND stage IN ('embed','profile','summary','topic') AND COALESCE(error_code,'') NOT IN ('in_trash','in_folder','mode_switched')")
            switched = tx.val("SELECT COUNT(*) FROM jobs WHERE status='paused' AND error_code='mode_switched'")
            runs = tx.val("SELECT COUNT(*) FROM request_runs WHERE status='queued'")
            from inkwell.ai_routing import get_mode
            mode = get_mode(tx)
        det = json.loads(s["detail"]) if s["detail"] else {}
        label = {"ready": "준비됨", "not_ready": "미준비", "paused": "일시 중지", "failed": "실패"}.get(s["status"], s["status"])
        from inkwell.search.semantic_index import SemanticIndex
        idx = SemanticIndex(self.d).state()
        return {"status": s["status"], "label": label, "paused": bool(s["paused"]), "detail": det.get("detail"), "semantic_search": idx["semantic"],
                "semantic_index": idx, "mode": mode, "switched_jobs": switched,
                "checked_at": s["checked_at"], "waiting_jobs": waiting, "waiting_requests": runs, "model": (det.get("detail") or "").split(" · ")[-1] if mode == "chatgpt" else getattr(getattr(self.d.ai, "local", self.d.ai), "chat_model", self.d.ai.name)}

    def pause(self) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            tx.x("UPDATE ai_state SET paused=1, status='paused' WHERE id=1")
            tx.x("UPDATE jobs SET status='paused' WHERE status='queued' AND stage IN ('embed','profile')")
        return self.get()

    def resume(self) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            tx.x("UPDATE ai_state SET paused=0, status='not_ready' WHERE id=1")
            tx.x(f"UPDATE jobs SET status='queued', updated_at=? WHERE status='paused' AND {RESUMABLE}", self.d.now())  # 중복 없이 재개(같은 지문)
        return self.refresh()


class Health:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def execute(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        try:
            with self.d.db.read() as tx:
                tx.val("SELECT 1")
                hb = tx.val("SELECT value FROM settings WHERE key='worker_heartbeat'")
            out["db"] = "ok"
        except Exception as e:  # noqa: BLE001
            out["db"], hb = f"error: {type(e).__name__}", None
        root = Path(self.d.settings.data_dir)
        out["volume"] = "ok" if os.access(self.d.blobs.root, os.W_OK) else "not_writable"
        du = shutil.disk_usage(self.d.blobs.root)
        out["disk"] = {"free_bytes": du.free, "total_bytes": du.total, "ok": du.free > 200 * 1024 * 1024}
        alive = bool(hb) and datetime.fromisoformat(hb) > self.d.now_dt() - timedelta(seconds=60)
        out["worker"] = "ok" if alive else "not_running"
        out["ai"] = AiControl(self.d).get()
        out["ready"] = out["db"] == "ok" and out["volume"] == "ok"
        out["data_dir"] = str(root)
        return out


# ───────────────────────── 백업·복원 (CLI에서 호출) ─────────────────────────
def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def create_backup(db_path: str, originals: str, out_dir: str) -> dict[str, Any]:
    """쓰기를 막은 일관된 스냅샷: sqlite3 backup API로 DB를 복사하고, 그 DB가 참조하는 Blob만 담는다."""
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()):
        raise RuntimeError(f"백업 대상 폴더가 비어 있지 않아요: {out}")
    (out / "originals").mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(db_path, timeout=60)
    dst = sqlite3.connect(out / "inkwell.db")
    try:
        # 온라인 백업 API를 한 단계(pages=-1)로 돌리면 한 시점의 일관된 사본이 된다(진행 중 쓰기는 끝난 뒤 읽음)
        src.backup(dst, pages=-1)
    finally:
        src.close()
    keys = [r[0] for r in dst.execute("SELECT storage_key FROM blobs")]
    # 공고 매칭 실행 기록은 posting_session_id만 남긴다(요건·점수·결과는 백업에 넣지 않음, X02·T35)
    dst.execute("UPDATE request_runs SET result=NULL, needs=NULL WHERE intent='match'")
    dst.execute("UPDATE request_runs SET result=json_remove(result, '$.req', '$.pref', '$.role', '$.picks', '$.review_candidates', '$.missing_skills') WHERE result IS NOT NULL AND posting_session_id IS NOT NULL")
    dst.commit()
    dst.execute("VACUUM")  # 지운 값이 빈 페이지에 남지 않도록 다시 씀
    dst.close()
    files = []
    for k in keys:
        s = Path(originals) / k
        d = out / "originals" / k
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s, d)
        files.append({"path": f"originals/{k}", "sha256": _sha(d), "size": d.stat().st_size})
    files.append({"path": "inkwell.db", "sha256": _sha(out / "inkwell.db"), "size": (out / "inkwell.db").stat().st_size})
    manifest = {"format": "inkwell-backup/1", "created_at": datetime.now(timezone.utc).isoformat(), "files": files,
                "excluded": ["temp DB(임시 검색 입력·공고 분석)", "temp 볼륨 파일", "모델 파일", "캐시"]}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"backup": str(out), "files": len(files), "blobs": len(keys)}


def verify_backup(backup_dir: str) -> list[str]:
    b = Path(backup_dir)
    m = json.loads((b / "manifest.json").read_text(encoding="utf-8"))
    bad = []
    for f in m["files"]:
        p = b / f["path"]
        if not p.exists() or _sha(p) != f["sha256"]:
            bad.append(f["path"])
    return bad


def restore_backup(backup_dir: str, data_dir: str, staging: str | None = None) -> dict[str, Any]:
    """빈 별도 대상(staging)에 풀고 매니페스트 해시를 검증한 뒤에만 현재 자료실과 바꾼다.
    해시 불일치·용량 부족이면 현재 자료실을 그대로 두고 실패 항목을 돌려준다."""
    bad = verify_backup(backup_dir)
    if bad:
        return {"ok": False, "reason": "hash_mismatch", "failed": bad}
    need = sum(f["size"] for f in json.loads((Path(backup_dir) / "manifest.json").read_text(encoding="utf-8"))["files"])
    data = Path(data_dir)
    data.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(data).free < need * 1.1:
        return {"ok": False, "reason": "disk_full", "failed": []}
    stage = Path(staging or (data / f".restore-{int(time.time())}"))
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    shutil.copy2(Path(backup_dir) / "inkwell.db", stage / "inkwell.db")
    shutil.copytree(Path(backup_dir) / "originals", stage / "originals")
    for f in json.loads((Path(backup_dir) / "manifest.json").read_text(encoding="utf-8"))["files"]:
        p = stage / f["path"]
        if _sha(p) != f["sha256"]:
            shutil.rmtree(stage)
            return {"ok": False, "reason": "hash_mismatch_after_copy", "failed": [f["path"]]}
    # 활성화: 기존 자료실은 옆으로 옮겨 두고(사용자 데이터 삭제 없음) 새 것으로 교체
    keep = data / f"before-restore-{int(time.time())}"
    moved = []
    for name in ("inkwell.db", "inkwell.db-wal", "inkwell.db-shm", "originals"):
        if (data / name).exists():
            keep.mkdir(exist_ok=True)
            shutil.move(str(data / name), str(keep / name))
            moved.append(name)
    shutil.move(str(stage / "inkwell.db"), str(data / "inkwell.db"))
    shutil.move(str(stage / "originals"), str(data / "originals"))
    shutil.rmtree(stage, ignore_errors=True)
    return {"ok": True, "previous_kept_at": str(keep) if moved else None}
