"""고정 카테고리 배치(2026-12-10): 자료마다 목적 카테고리를 판단(모델 + 서버 검증)하고 자동 소속만 갱신한다.

- 판단은 버전별로 category_decisions에 남긴다(이유·본문 근거·모델). 요약·태그가 바뀌면(basis) 다시 판단.
- 배치: decided → 그 카테고리 통에 auto 소속, unsorted/failed → 카테고리 소속 없음(= 미분류 roll_unsorted에서 열림).
- 사용자가 카테고리 통에 직접 담은(confirmed) 자료, 그 통에서 뺀(excluded) 자료는 자동 배치하지 않는다(사용자 결정이 우선).
- 예전 자동 주제 통(kind='topic') 소속이 남은 자료는 전환(apply_conversion) 전까지 자동 배치를 미룬다(설정 category_converted).
세부 주제는 version_profiles.topics/tags(태그)로만 남고 통을 만들지 않는다.
"""
from __future__ import annotations

import hashlib
from typing import Any

from inkwell.classification.categories import BY_ID, BY_ROLL, CATEGORIES, ROLL_IDS
from inkwell.shared.app import Deps, dumps, loads
from inkwell.shared.kernel import Locator

PH = ",".join("?" * len(ROLL_IDS))
STOP = ("AiUnavailable", "UserPaused", "ModeSwitched")
# 실제로 다음 실행이 예정된 작업: 대기·실행 중·연결 대기(paused) 또는 자동 재시도(30초 뒤, 3번까지)가 남은 실패.
# retryable_error라도 시도를 다 쓴(attempts>=3) 작업은 다시 임대되지 않으므로 끝난 실패로 본다(JobQueue.lease와 같은 기준).
LIVE = "(status IN ('queued','running','paused') OR (status='retryable_error' AND attempts < 3))"
MAX_TRIES = 3  # 같은 입력으로 카테고리 판단을 시도하는 최대 횟수(최초 1 + 자동 재시도 2). 간격은 작업 큐의 30초


def live_job(tx: Any, vid: str, stages: tuple[str, ...]) -> bool:
    return bool(tx.val(f"SELECT 1 FROM jobs WHERE version_id=? AND stage IN ({','.join('?' * len(stages))}) AND {LIVE}", vid, *stages))


def drop_retries(tx: Any, now: str, vid: str | None = None) -> None:
    """예전 재시도·연결 대기 작업을 거둔다(새 다시 분류 요청·성공 뒤). 실행 중인 작업은 건드리지 않는다(그 작업 자신이 마무리)."""
    where = "version_id=?" if vid else "version_id IN (SELECT current_version_id FROM documents WHERE visibility='active')"
    tx.x(f"UPDATE jobs SET status='succeeded', detail=?, updated_at=? WHERE {where} AND stage='classify' "
         "AND (fingerprint LIKE 'cat-retry:%' OR fingerprint LIKE 'cat-wait:%') AND status IN ('queued','paused','retryable_error')",
         dumps({"superseded": True}), now, *([vid] if vid else []))


def new_request(tx: Any, d: Deps, vids: list[str] | None = None) -> str:
    """명시적인 새 분류 요청을 접수(CAT22-01): 자료마다 현재 요청 id를 바꾼다. vids가 없으면 활성 자료 전체."""
    rid, now = d.ids.new("req"), d.now()  # 이 id를 그 요청의 작업에 붙여 큐에 넣는다(enqueue request_id)
    sel = "SELECT current_version_id FROM documents WHERE visibility='active' AND current_version_id IS NOT NULL"
    targets = vids if vids is not None else [r["current_version_id"] for r in tx.q(sel)]
    for vid in targets:
        tx.x("INSERT INTO category_requests(version_id, request_id, created_at) VALUES (?,?,?) "
             "ON CONFLICT(version_id) DO UPDATE SET request_id=excluded.request_id, created_at=excluded.created_at", vid, rid, now)
    return rid


def request_of(tx: Any, vid: str) -> str | None:
    return tx.val("SELECT request_id FROM category_requests WHERE version_id=?", vid)


def notext_kind(reason: str | None) -> str:
    """본문 없는 자료의 종류: 실제 미지원 형식(unsupported) / 지원 형식인데 손상·해독 실패(unreadable)."""
    return "unsupported" if any(k in (reason or "") for k in ("지원 범위 밖", "지원하지 않는 형식")) else "unreadable"


class CategoryPaused(Exception):
    """모델을 지금 쓸 수 없음(중지·연결·한도). 판단하지 못한 자료는 ‘분류 중’으로 남고 나중에 이어서."""


def _flag(tx: Any, key: str) -> bool:
    return bool(loads(tx.val("SELECT value FROM settings WHERE key=?", key), False))


def doc_input(tx: Any, doc: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    """판단 입력(요약·태그·본문 앞부분, 폴더는 내부 경로 목록)과 지문. 요약도 본문도 없으면 None(아직 분석 중)."""
    vid = doc["current_version_id"]
    title = doc["title_override"] or doc["title"]
    if doc["kind"] == "folder":
        paths = [r["path"] for r in tx.q("SELECT path FROM folder_entries WHERE folder_id=? ORDER BY path LIMIT 40", doc["id"])]
        if not paths:  # 빈 폴더: 판단할 입력이 없음(처리 중과 구분). 파일이 들어오면 지문이 바뀌어 다시 판단
            return {"empty": True, "why": "빈 폴더라 판단할 내용이 없어요 · 파일을 넣으면 다시 판단해요"}, "empty"
        segs = [{"id": f"path{i}", "text": f"폴더 안 파일: {p}"} for i, p in enumerate(paths, 1)]
        return {"title": title, "summary": f"폴더 카드 · 파일 {len(paths)}개", "tags": [], "segments": segs}, hashlib.sha256("|".join(paths).encode()).hexdigest()[:16]
    prof = tx.one("SELECT summary, tags, topics FROM version_profiles WHERE version_id=?", vid) or {}
    v = tx.one("SELECT text_status, index_generation, coverage FROM versions WHERE id=?", vid) or {}
    if not tx.val("SELECT 1 FROM segments WHERE version_id=? AND generation=?", vid, v.get("index_generation") or 0):
        busy = v.get("text_status") in (None, "queued", "running") or live_job(tx, vid, ("extract", "url", "ocr"))
        if busy:  # 실제로 추출 중이거나 재시도 대기 → 아직 판단하지 않는다
            return None
        why = (loads(v.get("coverage"), {}) or {}).get("reason") or v.get("text_status")
        # 추출이 끝났는데 본문이 없음(원본만 보관) → 미분류. 나중에 추출에 성공하면 세대가 바뀌어 지문이 달라지고 다시 판단
        return {"empty": True, "why": f"본문을 추출할 수 없어 원본만 보관해요 · {why}"}, f"notext:{v.get('text_status')}:{v.get('index_generation')}"
    segs = [{"id": s["id"], "text": s["raw_text"]} for s in tx.q(
        "SELECT s.id, s.raw_text FROM segments s JOIN versions v ON v.id=s.version_id WHERE s.version_id=? AND s.generation=v.index_generation ORDER BY s.ordinal LIMIT 14", vid)]
    if not prof.get("summary"):
        if live_job(tx, vid, ("summary", "profile", "topic")):  # 요약·분석이 실제로 진행 중이거나 재시도 예정 → 기다린다
            return None
        # 요약·분석 재시도가 끝났는데 요약이 없음: 추출 본문만으로 판단한다(나중에 요약이 생기면 지문이 바뀌어 다시 판단)
        tags = list(dict.fromkeys([t["name"] for t in loads(prof.get("topics"), []) if isinstance(t, dict) and t.get("name")] + loads(prof.get("tags"), [])))[:12]
        basis = "nosum:" + hashlib.sha256("|".join(s["id"] for s in segs).encode()).hexdigest()[:16]
        return {"title": title, "summary": "", "tags": tags, "segments": segs, "nosummary": True}, basis
    tags = [t["name"] for t in loads(prof.get("topics"), []) if isinstance(t, dict) and t.get("name")] + loads(prof.get("tags"), [])
    tags = list(dict.fromkeys(tags))[:12]
    basis = hashlib.sha256((prof["summary"] + "|" + ",".join(tags)).encode()).hexdigest()[:16]
    return {"title": title, "summary": prof["summary"], "tags": tags, "segments": segs}, basis


def decide(d: Deps, version_ids: set[str], reqs: dict[str, str | None] | None = None) -> dict[str, int]:
    """해당 버전들의 카테고리 판단(지문이 같으면 다시 묻지 않음). 모델을 못 쓰면 CategoryPaused.
    reqs: 자료마다 이 실행을 만든 작업의 요청 id(CAT22 재검수). 없으면 None = 요청 없는 자동 분류.
    작업의 요청이 자료의 현재 요청과 다르면(그 사이 새 요청이 접수됨) 모델을 부르지 않고, 결과 쓰기도 같은 확인을 트랜잭션 안에서 한다."""
    reqs = reqs or {}
    out = {"decided": 0, "unsorted": 0, "failed": 0, "skipped": 0}
    from inkwell.ai_routing import user_paused
    if version_ids and user_paused(d):  # 처리함 ‘일시 중지’: 새 GPT 호출을 하지 않는다
        _waiting(d, {v: reqs.get(v) for v in sorted(version_ids)}, "처리함에서 일시 중지 중")
        raise CategoryPaused("일시 중지 중")
    order = sorted(version_ids)
    for i, vid in enumerate(order):
        with d.db.read() as tx:
            doc = tx.one("SELECT * FROM documents WHERE current_version_id=? AND visibility='active'", vid)
            got = doc_input(tx, doc) if doc else None
            prev = tx.one("SELECT basis, status, retry_attempts, retry_kind, retry_run FROM category_decisions WHERE version_id=?", vid)
            req = reqs.get(vid)  # 이 작업이 속한 요청(큐에 넣을 때 정함). 실행 시점의 최신 요청을 자기 것으로 삼지 않는다
            stale = request_of(tx, vid) != req
        if stale:  # 큐에서 꺼낸 뒤 새 요청이 접수된 예전 작업(또는 요청이 걸린 자료의 자동 작업): 호출하지 않는다. 새 요청의 작업이 판단
            out["skipped"] += 1
            continue
        if not got:
            out["skipped"] += 1
            continue
        inp, basis = got
        if prev and prev["basis"] == basis and prev["status"] != "failed" and req is None:
            continue  # 같은 입력으로 이미 판단함. 명시적 요청이 남아 있으면(req) 입력이 같아도 다시 묻는다

        if inp.get("empty"):
            with d.db.uow() as tx:
                if request_of(tx, vid) != req:
                    out["skipped"] += 1
                    continue
                tx.x("DELETE FROM category_requests WHERE version_id=?", vid)
                tx.x("INSERT OR REPLACE INTO category_decisions(version_id, category, status, reason, evidence, basis, model, decided_at, retry_error, retry_kind, retry_attempts) VALUES (?,?,?,?,?,?,?,?,NULL,NULL,0)",
                     vid, "unsorted", "unsorted", inp["why"], "[]", basis, None, d.now())
            out["unsorted"] += 1
            continue
        ai = d.ai
        try:
            r = ai.categorize(inp)
            status, cat, reason, segs = r["status"], r["category"], r["reason"], r["segment_ids"]
        except Exception as e:  # noqa: BLE001
            name = type(e).__name__
            if name in STOP or (name == "ChatGptError" and getattr(e, "kind", "") not in ("invalid", "stream")):
                why = str(e) or name
                # 연결 대기: 이번 실행에서 아직 판단하지 못한 자료는 연결되면 이어서. 요청 id 확인과 쓰기는 _waiting의 한 트랜잭션 안에서(CAT22 재검수 3)
                wrote = _waiting(d, {v: reqs.get(v) for v in order[i:]}, why if name == "UserPaused" else f"모델에 연결할 수 없어요 · {why}")
                if vid not in wrote:  # 이 호출을 보낸 뒤 새 요청이 접수됨: 늦은 연결 오류는 버린다(새 요청은 자기 작업이 처리)
                    out["skipped"] += 1
                    continue
                raise CategoryPaused(str(e)) from e
            status, cat, reason, segs = "failed", "unsorted", f"판단 실패({name}{' · ' + str(e)[:80] if str(e) else ''})", []
        if status == "failed":
            out["failed" if _failed(d, vid, req, basis, reason, getattr(ai, "name", None)) else "skipped"] += 1
            continue
        with d.db.uow() as tx:
            if request_of(tx, vid) != req:  # 늦게 온 성공 응답: 새 요청의 판단·근거·소속을 바꾸지 않는다
                out["skipped"] += 1
                continue
            tx.x("DELETE FROM category_requests WHERE version_id=?", vid)  # 이 요청은 성공으로 끝남
            ev = []
            for sid in segs:
                s = tx.one("SELECT id, raw_text, locator FROM segments WHERE id=?", sid)
                if s:
                    ev.append({"segment_id": s["id"], "quote": s["raw_text"][:160], "label": Locator.from_dict(loads(s["locator"])).label()})
                elif sid.startswith("path"):
                    ev.append({"segment_id": None, "quote": next((x["text"] for x in inp["segments"] if x["id"] == sid), ""), "label": "폴더 안 경로"})
            if inp.get("nosummary"):
                reason = f"{reason} · 요약 없이 본문으로 판단"
            tx.x("INSERT OR REPLACE INTO category_decisions(version_id, category, status, reason, evidence, basis, model, decided_at, retry_error, retry_kind, retry_attempts, retry_run) VALUES (?,?,?,?,?,?,?,?,NULL,NULL,0,NULL)",
                 vid, cat, status, reason, dumps(ev), basis, getattr(ai, "name", None), d.now())
            drop_retries(tx, d.now(), vid)  # 성공: 남은 재시도 작업이 나중에 모델을 다시 부르거나 결과를 덮지 않게
        out[status if status in out else "decided"] += 1
    return out


def _failed(d: Deps, vid: str, req: str | None, basis: str, reason: str, model: str | None) -> bool:
    """모델 응답이 검증을 통과하지 못함. 한 재시도 실행(retry_run)에서 MAX_TRIES번까지: 남았으면 이 자료만 30초 뒤 재시도 작업을 예약(retrying),
    다 쓰면 종료(failed). 마지막 성공 판단(이유·근거·자동 소속)이 있으면 그대로 두고 실패 사유만 남긴다.
    실행이 열려 있으면(retrying·waiting) 입력 지문과 관계없이 횟수를 이어 센다(CAT21-01). 다시 분류 요청은 retry_kind를 비워 새 실행을 연다.
    CAT22-01: 쓰기 트랜잭션 안에서 요청 id를 다시 확인한다. 호출 뒤 새 요청이 접수됐으면 아무것도 바꾸지 않고 False."""
    now = d.now()
    with d.db.uow() as tx:
        if request_of(tx, vid) != req:
            return False
        prev = tx.one("SELECT status, retry_attempts, retry_kind, retry_run FROM category_decisions WHERE version_id=?", vid)  # 최신 상태로 센다
        open_run = bool(prev) and prev["retry_kind"] in ("retrying", "waiting")
        run = (prev["retry_run"] if open_run and prev["retry_run"] else None) or d.ids.new("run")
        tries = ((prev["retry_attempts"] or 0) if open_run else 0) + 1
        good = bool(prev) and prev["status"] in ("decided", "unsorted")
        kind = "retrying" if tries < MAX_TRIES else "failed"
        if kind == "retrying":
            # 이 자료 하나만 다시: 재시도 대기 상태(retryable_error, attempts 0)로 넣으면 작업 큐가 30초 뒤에 가져간다
            fp = f"cat-retry:{run}:{tries}"
            tx.x("INSERT OR IGNORE INTO jobs(id, version_id, stage, fingerprint, status, attempts, created_at, updated_at, priority, request_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                 d.ids.new("job"), vid, "classify", fp, "retryable_error", 0, now, now, 5, req)
            if not tx.val(f"SELECT 1 FROM jobs WHERE version_id=? AND stage='classify' AND fingerprint=? AND {LIVE}", vid, fp):
                kind = "failed"  # 실제로 예약하지 못했으면 ‘재시도 예정’이라고 하지 않는다(개별 재시도 버튼이 보이게)
        if kind == "failed":
            tx.x("DELETE FROM category_requests WHERE version_id=?", vid)  # 요청이 한도로 끝남(관계없는 작업이 다시 부르지 않게)
        if good:
            # 종료되면 ‘다시 판단 요청’ 표시를 거둔다(마지막 성공 판단으로 남음 → 관계없는 작업이 다시 부르지 않음)
            strip = ", basis=CASE WHEN basis LIKE 'refresh:%' THEN substr(basis, 9) ELSE basis END" if kind == "failed" else ""
            tx.x(f"UPDATE category_decisions SET retry_error=?, retry_kind=?, retry_attempts=?, retry_run=?{strip} WHERE version_id=?", reason, kind, tries, run, vid)
        else:
            tx.x("INSERT OR REPLACE INTO category_decisions(version_id, category, status, reason, evidence, basis, model, decided_at, retry_error, retry_kind, retry_attempts, retry_run) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 vid, "unsorted", "failed", reason, "[]", basis, model, now, reason, kind, tries, run)
    return True


def _waiting(d: Deps, vids: dict[str, str | None], reason: str) -> set[str]:
    """모델 연결 대기(로그인·한도·인터넷·중지): 아직 판단하지 못한 자료에 지금 이유를 남기고, 연결되면 이어서 판단하도록 자료마다 대기 작업을 둔다.
    처음 판단하는 자료(판단 기록 없음)에도 대기 기록을 만들어 상세 화면에 이유가 보이게 한다(CAT21-02). 이유가 없는 failed 기록이라 위치는 미분류 그대로.
    vids: 자료 → 그 작업의 요청 id. 같은 쓰기 트랜잭션에서 자료마다 현재 요청과 비교해, 이미 다른 요청으로 바뀐 자료는 건드리지 않는다. 반환: 기록한 자료."""
    now = d.now()
    msg = f"연결 대기 · {reason}"[:200]
    wrote: set[str] = set()
    with d.db.uow() as tx:
        for vid, req in vids.items():
            if request_of(tx, vid) != req:
                continue
            wrote.add(vid)
            tx.x("INSERT INTO category_decisions(version_id, category, status, reason, evidence, basis, model, decided_at, retry_error, retry_kind, retry_attempts) "
                 "VALUES (?,'unsorted','failed',NULL,'[]','waiting',NULL,?,?,'waiting',0) "
                 "ON CONFLICT(version_id) DO UPDATE SET retry_error=excluded.retry_error, retry_kind='waiting'", vid, now, msg)
            tx.x("INSERT OR IGNORE INTO jobs(id, version_id, stage, fingerprint, status, error_code, created_at, updated_at, priority, request_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                 d.ids.new("job"), vid, "classify", f"cat-wait:{now}", "paused", "ai_not_ready", now, now, 5, req)
    return wrote


def effective(tx: Any, doc: str, dec: dict[str, Any] | None, converted: bool = True) -> str | None:
    """이 자료의 기본 위치를 미리보기·적용이 같은 규칙으로 계산: 직접 지정(confirmed) > 모델 판단(그 통에서 뺀 자료 제외) > 미분류(None).
    전환 전에는 예전 주제 통 소속이 남은 자료도 전환 뒤 기준으로 계산한다(converted=True)."""
    m = tx.val(f"SELECT roll_id FROM memberships WHERE document_id=? AND roll_id IN ({PH}) AND state='confirmed' ORDER BY updated_at DESC LIMIT 1", doc, *ROLL_IDS)
    if m:
        return m
    if not dec or dec["status"] != "decided" or dec["category"] not in BY_ID:
        return None
    target = BY_ID[dec["category"]].roll_id
    if tx.val("SELECT 1 FROM memberships WHERE document_id=? AND roll_id=? AND state='excluded'", doc, target):
        return None
    return target


def place_doc(tx: Any, d: Deps, doc: str, dec: dict[str, Any] | None, converted: bool, now: str, n: dict[str, int]) -> None:
    """한 자료의 자동 소속을 판단에 맞춘다(호출한 트랜잭션 안에서). 사용자 결정·전환 전 예전 주제 통 소속은 건드리지 않는다."""
    if tx.val("SELECT 1 FROM documents WHERE id=? AND visibility='active'", doc) is None:
        return
    if not converted and tx.val("SELECT 1 FROM memberships m JOIN rolls t ON t.id=m.roll_id WHERE m.document_id=? AND t.kind='topic' AND t.deleted_at IS NULL AND m.state IN ('auto','confirmed')", doc):
        n["waiting_conversion"] += 1
        return
    if tx.val(f"SELECT 1 FROM memberships WHERE document_id=? AND roll_id IN ({PH}) AND state='confirmed'", doc, *ROLL_IDS):
        n["user_kept"] += 1
        return
    target = effective(tx, doc, dec)  # 미리보기와 같은 규칙
    stale = tx.q(f"SELECT id, roll_id FROM memberships WHERE document_id=? AND roll_id IN ({PH}) AND state='auto' AND origin='classifier'", doc, *ROLL_IDS)
    if [s["roll_id"] for s in stale] == ([target] if target else []):
        n["unchanged"] += 1
        return
    for s in stale:
        if s["roll_id"] != target:
            tx.x("DELETE FROM memberships WHERE id=? AND state='auto' AND origin='classifier'", s["id"])
    if target and not tx.val("SELECT 1 FROM memberships WHERE document_id=? AND roll_id=?", doc, target):
        tx.insert("memberships", {"id": d.ids.new("mem"), "roll_id": target, "document_id": doc, "state": "auto", "origin": "classifier",
                                  "reason": dumps({"by": "category"}), "created_at": now, "updated_at": now})
    n["placed"] += 1


def _decisions(tx: Any) -> list[dict[str, Any]]:
    return tx.q("SELECT d.id AS document_id, c.category, c.status FROM documents d JOIN category_decisions c ON c.version_id=d.current_version_id WHERE d.visibility='active'")


def apply(d: Deps, only: set[str] | None = None) -> dict[str, int]:
    """판단을 자동 소속에 반영. 자료마다 짧은 트랜잭션에서 최신 상태를 다시 읽는다(재분류 도중 사용자가 옮겼으면 그 결정이 우선)."""
    now = d.now()
    n = {"placed": 0, "unchanged": 0, "user_kept": 0, "waiting_conversion": 0}
    with d.db.read() as tx:
        converted = _flag(tx, "category_converted")
        rows = _decisions(tx)
    for r in rows:
        if only is not None and r["document_id"] not in only:
            continue
        with d.db.uow() as tx:
            place_doc(tx, d, r["document_id"], r, converted, now, n)
    return n


def decision_of(tx: Any, version_id: str | None) -> dict[str, Any] | None:
    r = tx.one("SELECT * FROM category_decisions WHERE version_id=?", version_id or "")
    if not r:
        return None
    c = BY_ID.get(r["category"])
    kind = r["retry_kind"]
    if kind in ("retrying", "waiting") and not live_job(tx, version_id or "", ("classify",)):
        kind = "failed"  # 예정된 작업이 실제로 없으면 ‘재시도 예정·연결 대기’로 보이지 않게(개별 재시도 가능)
    return {"category": r["category"], "name": c.name if c else "미분류", "status": r["status"], "reason": r["reason"], "evidence": loads(r["evidence"], []),
            "model": r["model"], "decided_at": r["decided_at"],
            # 다시 판단 요청 중(아래 판단은 마지막 성공 결과) / 이번 다시 판단의 실패 사유
            "refreshing": (r["basis"] or "").startswith("refresh:"), "retry_error": r["retry_error"],
            # waiting(연결 대기 · 이어서 판단) / retrying(재시도 예정, 시도 n/MAX) / failed(재시도 종료 · 개별 재시도 가능)
            "retry_kind": kind, "retry_attempts": r["retry_attempts"], "max_tries": MAX_TRIES}


# ───────────────────────── 기존 자료 전환 ─────────────────────────
def conversion_preview(d: Deps) -> dict[str, Any]:
    with d.db.read() as tx:
        return _preview(tx)


def _preview(tx: Any) -> dict[str, Any]:
    """예전 통 → 새 카테고리·미분류 예상 건수. 적용(apply)과 같은 규칙(effective)으로 계산한다:
    직접 지정한 위치·통에서 뺀 소속을 반영하고, 직접 담은 예전 통은 내 모음으로 남는 것으로 표시한다.
    signature: 미리보기 계산에 쓴 판단·소속의 지문. 적용할 때 다르면(미리보기 이후 바뀜) 다시 미리보기를 요구한다.
    new_totals = 기본 위치별 자료 수(자료 하나당 한 곳), roll_cuts = 통별 예상 컷 수(여러 통에 직접 담은 자료는 통마다 1컷)."""
    docs = tx.q("SELECT id, current_version_id FROM documents WHERE visibility='active'")
    dec = {r["version_id"]: r for r in tx.q("SELECT version_id, category, status, retry_kind FROM category_decisions")}
    legacy = {r["id"]: r["name"] for r in tx.q("SELECT id, name FROM rolls WHERE kind='topic' AND deleted_at IS NULL")}
    mem = tx.q("SELECT m.roll_id, m.document_id, m.state FROM memberships m JOIN rolls r ON r.id=m.roll_id JOIN documents d ON d.id=m.document_id "
               "WHERE r.kind='topic' AND r.deleted_at IS NULL AND m.state IN ('auto','confirmed') AND d.visibility='active'")
    counts = {k: tx.val(f"SELECT COUNT(*) FROM {k}") for k in ("documents", "versions", "annotations", "blobs")}
    confirmed = tx.val("SELECT COUNT(*) FROM memberships WHERE state='confirmed'")
    saved = tx.val("SELECT COUNT(*) FROM saved_requests WHERE deleted=0")
    converted = _flag(tx, "category_converted")
    where: dict[str, str] = {}
    cuts: dict[str, int] = {}
    for r in docs:
        dv = dec.get(r["current_version_id"])
        own = tx.q(f"SELECT roll_id, state, origin FROM memberships WHERE document_id=? AND roll_id IN ({PH}) AND state IN ('auto','confirmed')", r["id"], *ROLL_IDS)
        manual = [m["roll_id"] for m in own if m["state"] == "confirmed"]
        # 판단 대기: 판단 기록이 없거나, 성공한 판단 없이 재시도·연결 대기가 실제로 남아 있음(끝난 실패는 ‘미분류(판단 실패)’로 집계)
        waiting = not dv or (dv["status"] == "failed" and dv["retry_kind"] in ("retrying", "waiting"))
        if waiting and not manual:
            where[r["id"]] = "판단 대기"
            continue
        t = effective(tx, r["id"], dv)
        where[r["id"]] = BY_ROLL[t].name if t else ("미분류(판단 실패)" if dv and dv["status"] == "failed" else "미분류")
        # 통별 컷 = 적용(place_doc) 직후 남는 유효 소속 전체. 직접 담은 통이 있으면 자동 소속을 건드리지 않으므로 그대로 남고,
        # 아니면 분류기 자동 소속은 기본 위치(t) 하나로 바뀌며 다른 출처의 자동 소속은 남는다. 판단 없는 자료는 그대로.
        if manual or not dv:
            after = {m["roll_id"] for m in own}
        else:
            after = {m["roll_id"] for m in own if m["state"] == "auto" and m["origin"] != "classifier"} | ({t} if t else set())
        for roll in after:
            cuts[BY_ROLL[roll].name] = cuts.get(BY_ROLL[roll].name, 0) + 1
    sig_rows = tx.q(f"SELECT document_id, roll_id, state FROM memberships WHERE roll_id IN ({PH}) OR roll_id IN (SELECT id FROM rolls WHERE kind='topic') ORDER BY document_id, roll_id", *ROLL_IDS)
    matrix: dict[str, dict[str, int]] = {}
    for m in mem:
        old = legacy[m["roll_id"]]
        matrix.setdefault(old, {}).setdefault(where[m["document_id"]], 0)
        matrix[old][where[m["document_id"]]] += 1
    totals: dict[str, int] = {}
    for v in where.values():
        totals[v] = totals.get(v, 0) + 1
    keep = sorted({legacy[m["roll_id"]] for m in mem if m["state"] == "confirmed"})
    sig = hashlib.sha256(dumps([where, [dict(x) for x in sig_rows]]).encode()).hexdigest()[:16]
    return {"converted": converted, "documents": len(docs), "pending": totals.get("판단 대기", 0), "by_old_roll": matrix,
            "new_totals": {k: totals.get(k, 0) for k in [c.name for c in CATEGORIES] + ["미분류", "미분류(판단 실패)", "판단 대기"]},
            "roll_cuts": {c.name: cuts.get(c.name, 0) for c in CATEGORIES},
            "unsorted_documents": sum(1 for v in where.values() if v.startswith("미분류")),
            "legacy_rolls": len(legacy), "legacy_to_collections": keep, "signature": sig,
            "counts": {**counts, "confirmed_memberships": confirmed, "saved_requests": saved}}


def apply_conversion(d: Deps, signature: str | None = None) -> dict[str, Any]:
    """예전 자동 주제 통의 자동 소속을 걷어 내고 카테고리 자동 소속으로 바꾼다. 여러 번 실행해도 같은 결과(멱등).
    사용자가 확정한 소속이 있는 예전 통은 ‘내 모음’(purpose)으로 남기고, 빈 예전 통은 숨긴다(deleted_at, 행은 보존).
    미리보기 확인값(signature)은 필수이고, 확인값 검사와 전환 쓰기는 한 쓰기 트랜잭션(BEGIN IMMEDIATE) 안에서 한다:
    그사이 다른 쓰기(수동 이동 등)는 끼어들 수 없고, 확인값이 다르거나 판단 대기가 있으면 아무것도 저장하지 않는다."""
    from inkwell.shared.kernel import Conflict
    now = d.now()
    n = {"placed": 0, "unchanged": 0, "user_kept": 0, "waiting_conversion": 0}
    with d.db.uow() as tx:
        pre = _preview(tx)
        if not signature:
            raise Conflict("미리보기 확인값이 없어요 · 예상 건수를 확인한 뒤 전환해 주세요", latest=pre)
        if signature != pre["signature"]:
            raise Conflict("미리보기 이후 자료나 소속이 바뀌었어요 · 예상 건수를 다시 확인해 주세요", latest=pre)
        if pre["pending"]:
            raise Conflict(f"아직 판단하지 않은 자료가 {pre['pending']}개 있어요 · 판단이 끝난 뒤 전환해 주세요", latest=pre)
        tx.x("DELETE FROM memberships WHERE state='auto' AND origin='classifier' AND roll_id IN (SELECT id FROM rolls WHERE kind='topic')")
        kept = 0
        for r in tx.q("SELECT id FROM rolls WHERE kind='topic' AND deleted_at IS NULL"):
            if tx.val("SELECT 1 FROM memberships WHERE roll_id=? AND state='confirmed'", r["id"]):
                tx.x("UPDATE rolls SET kind='purpose', reason=COALESCE(reason,'') || ' · 카테고리 전환 때 직접 담은 자료가 있어 내 모음으로 남김', revision=revision+1 WHERE id=?", r["id"])
                kept += 1
            else:
                tx.x("UPDATE rolls SET deleted_at=? WHERE id=?", now, r["id"])
        tx.x("INSERT INTO settings(key, value) VALUES ('category_converted', 'true') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        for r in _decisions(tx):
            place_doc(tx, d, r["document_id"], r, True, now, n)
        after = _preview(tx)
    return {"to_collections": kept, "placed": n, "after": after}


def legacy_roll_ids(tx: Any) -> set[str]:
    return {r["id"] for r in tx.q("SELECT id FROM rolls WHERE kind='topic' AND deleted_at IS NULL")}


__all__ = ["decide", "apply", "decision_of", "conversion_preview", "apply_conversion", "CategoryPaused", "BY_ROLL"]
