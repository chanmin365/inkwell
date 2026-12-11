"""공고 입력(링크·본문·이미지/PDF 첨부)과 폴더 안 자료 추천(2026-12-07).

세션 흐름(임시 영역 posting_sessions, TTL은 기존 규칙):
  링크  → status 'fetching' → 워커 process_fetch(인터넷으로 공고·이미지만 받음, OCR·분석은 맥 안) → 'processing' → 요건 추출 → 평가
  첨부  → 같은 세션에 붙여 다시 분석(가져오기 실패·부분 확인일 때 ‘스크린샷 또는 PDF 첨부’)
  본문  → 기존 Postings.analyze
공고 이미지 사본은 temp 파일에만 두고, ‘자료실에도 저장’ 때 공고 원문과 함께 보관한다.

폴더 안 자료(사용자가 고른 폴더): 이름·형식으로 이력서·포트폴리오 후보 파일만 골라 읽는다(entry_analyses: 원본 Blob별 분석 캐시).
선반에 낱개 자료를 만들지 않는다. 추천 규칙(기술 80%·역할 20%, 기준점 초과, 본인 작업 근거)은 기존 posting.domain 그대로.
사용처: adapters/http/app.py /posting-matches…, bootstrap/worker.py(process_fetch·process_entries).
"""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from inkwell.posting.domain import RoleClaim, SkillClaim, VersionProfile, counted_claims, judge_ownership, normalize_role, score_posting
from inkwell.posting.sources import BROWSER_UA, Gathered, from_upload, gather
from inkwell.shared.app import Deps, dumps, loads
from inkwell.shared.kernel import Invalid, Locator, NotInScope, compact

CANDIDATE_NAME = re.compile(r"이력서|자기\s*소개|경력\s*기술|포트폴리오|portfolio|resume|résumé|curriculum|\bcv\b|프로필", re.I)
CANDIDATE_EXT = (".pdf", ".docx", ".pptx", ".hwp", ".hwpx", ".md", ".txt")
MAX_CANDIDATES = 30


def _match_evidence(segments: list[dict[str, Any]], evidence: str) -> dict[str, Any] | None:
    """요건의 근거 문장(모델이 적은 원문)을 실제 구간에 맞춘다. 못 맞추면 None(추정으로 위치를 만들지 않음)."""
    e = compact(evidence or "").lower()
    if len(e) < 2:
        return None
    best, score = None, 0.0
    for s in segments:
        t = compact(s["text"]).lower()
        if not t:
            continue
        if e in t or t in e and len(t) >= 6:
            sc = min(len(e), len(t)) / max(len(e), len(t)) + 1
        else:  # 글자 2-gram 겹침
            a = {e[i:i + 2] for i in range(len(e) - 1)}
            b = {t[i:i + 2] for i in range(len(t) - 1)}
            sc = len(a & b) / (len(a) or 1)
        if sc > score:
            best, score = s, sc
    return {"segment_id": best["id"], "text": best["text"][:200], "loc": best["loc"]} if best and score >= 0.6 else None


LIST_SEP = re.compile(r"\s*(?:[,/·|]|\s및\s|\sand\s)\s*")
TECHY = re.compile(r"[A-Za-z]")
LABEL = re.compile(r"^[^:：]{1,15}[:：]\s*")


def refine_listed(raw: dict[str, Any], segs: list[dict[str, Any]]) -> dict[str, Any]:
    """요건 다듬기(모델 결과 뒤, 결정적):
    1) 근거 줄이 ‘React, TypeScript’처럼 기술을 나열하면 빠진 항목도 같은 구분(필수·우대)·같은 원문 위치로 따로 넣는다(derived=listed).
    2) 근거 줄의 OCR 흐린 낱말이 기술 이름에 들어 있으면 unsure로 표시해 사용자가 확인·수정하게 한다."""
    from inkwell.posting.domain import skill_key

    by_id = {x["id"]: x for x in segs}
    have = {skill_key(str(it.get("name", ""))) for k in ("required", "preferred") for it in raw.get(k, []) or [] if isinstance(it, dict)}
    for k in ("required", "preferred"):
        items = [it for it in raw.get(k, []) or [] if isinstance(it, dict)]
        for it in list(items):
            src = it.get("source") or {}
            seg = by_id.get(src.get("segment_id"))
            if not seg:
                continue
            body = LABEL.sub("", seg["text"])  # ‘필수 기술: React, TypeScript’ → 값 부분만
            parts = [p.strip(" .:;()") for p in LIST_SEP.split(body) if p.strip(" .:;()")]
            if len(parts) >= 2 and all(TECHY.search(p) and len(p) <= 30 for p in parts):
                for p in parts:
                    if skill_key(p) not in have:
                        have.add(skill_key(p))
                        raw[k].append({"name": p, "evidence": seg["text"], "source": src, "derived": "listed"})
        for it in raw.get(k, []) or []:
            seg = by_id.get(((it.get("source") or {}) if isinstance(it, dict) else {}).get("segment_id"))
            if seg and seg.get("unsure"):
                hit = [w for w in seg["unsure"] if w and compact(w).lower() in compact(str(it.get("name", ""))).lower()]
                if hit:
                    it["unsure"] = hit
    return raw


class PostingIntake:
    def __init__(self, deps: Deps, postings: Any) -> None:
        self.d = deps
        self.postings = postings

    # ───────────────────────── 시작 ─────────────────────────
    def start_url(self, request_key: str, url: str, scope: list[str] | None = None, provider: str | None = None) -> dict[str, Any]:
        url = (url or "").strip()
        if not re.match(r"https?://", url):
            raise Invalid("http:// 또는 https://로 시작하는 공고 링크를 넣어 주세요")
        return self._new(request_key, {"kind": "url", "url": url}, "fetching", scope, provider)

    def start_file(self, request_key: str, data: bytes, name: str, mime: str, scope: list[str] | None = None, provider: str | None = None) -> dict[str, Any]:
        r = self._new(request_key, {"kind": "file", "name": name}, "fetching", scope, provider)
        if r.get("existing"):
            return r
        return self.attach(r["match_id"], data, name, mime)

    def _new(self, request_key: str, source: dict[str, Any], status: str, scope: list[str] | None, provider: str | None = None) -> dict[str, Any]:
        if not request_key:
            raise Invalid("request_key가 필요해요")
        scope = self._check_scope(scope)
        from inkwell.ai_routing import choose
        prov, model = choose(self.d, provider)  # 시작할 때 고정(설정을 바꿔도 이 공고는 이 방식)
        now = self.d.now_dt()
        with self.d.tempdb.uow() as tx:
            ex = tx.one("SELECT * FROM posting_sessions WHERE request_key=?", request_key)
            if ex:
                return {"match_id": ex["id"], "status": ex["status"], "existing": True}
            mid = self.d.ids.new("match")
            tx.insert("posting_sessions", {"id": mid, "request_key": request_key, "text": "", "text_sha256": "", "status": status, "source": dumps(source),
                                           "fetch": dumps({"stage": "queued", "notes": []}), "scope": dumps(scope) if scope else None, "ai_provider": prov, "ai_model": model,
                                           "created_at": now.isoformat(), "expires_at": (now + timedelta(seconds=self.d.settings.posting_ttl_seconds)).isoformat()})
        return {"match_id": mid, "status": status}

    def _check_scope(self, scope: list[str] | None) -> list[str]:
        if not scope:
            return []
        with self.d.db.read() as tx:
            ok = [f for f in scope if tx.val("SELECT 1 FROM documents WHERE id=? AND kind='folder' AND visibility='active'", f)]
        if len(ok) != len(scope):
            raise NotInScope("추천 범위로 고른 폴더 중 볼 수 없는 폴더가 있어요")
        return ok

    def set_scope(self, mid: str, scope: list[str]) -> dict[str, Any]:
        scope = self._check_scope(scope)
        with self.d.tempdb.uow() as tx:
            self.postings._session(tx, mid)
            tx.x("UPDATE posting_sessions SET scope=? WHERE id=?", dumps(scope), mid)
        return self.postings.evaluate(mid)

    # ───────────────────────── 가져오기(워커) ─────────────────────────
    def pending_fetch(self) -> list[str]:
        with self.d.tempdb.read() as tx:
            return [r["id"] for r in tx.q("SELECT id FROM posting_sessions WHERE status='fetching' AND closed=0 AND expires_at > ? AND source LIKE '%\"url\"%'", self.d.now())]

    def process_fetch(self, mid: str) -> str:
        with self.d.tempdb.read() as tx:
            s = self.postings._session(tx, mid)
        src = loads(s["source"], {})
        self._stage(mid, "가져오는 중", "공고 페이지와 본문 이미지를 받는 중")
        fetch = lambda u: self.d.fetcher.fetch(u, ua=BROWSER_UA)  # noqa: E731
        renderer = getattr(self.d, "renderer", None)
        g = gather(src["url"], fetch, self.d.parsers.ocr, renderer if renderer and getattr(renderer, "available", lambda: True)() else None)
        return self._apply(mid, g, replace=True)

    def attach(self, mid: str, data: bytes, name: str, mime: str) -> dict[str, Any]:
        """스크린샷·PDF 첨부: 같은 세션의 공고 본문에 더해 다시 분석한다(링크 실패·부분 확인에서 이어가기)."""
        if not data:
            raise Invalid("첨부 파일이 비어 있어요")
        with self.d.tempdb.read() as tx:
            s = self.postings._session(tx, mid)
            n = tx.val("SELECT COUNT(*) FROM posting_assets WHERE session_id=? AND kind='upload'", mid) or 0
        g = from_upload(data, name, mime, self.d.parsers, self.d.parsers.ocr, start=n + 1)
        self._apply(mid, g, replace=False)
        return {"match_id": mid, "status": "processing" if g.segments else "fetch_failed"}

    def _stage(self, mid: str, stage: str, detail: str) -> None:
        with self.d.tempdb.uow() as tx:
            f = loads(tx.val("SELECT fetch FROM posting_sessions WHERE id=?", mid), {}) or {}
            tx.x("UPDATE posting_sessions SET fetch=? WHERE id=?", dumps({**f, "stage": stage, "detail": detail}), mid)

    def _apply(self, mid: str, g: Gathered, replace: bool) -> str:
        """가져온 구간·이미지를 세션에 기록하고 요건 추출로 넘긴다. 읽은 게 없으면 fetch_failed(첨부로 이어가기)."""
        from inkwell.posting.application import text_hash
        with self.d.tempdb.uow() as tx:
            s = tx.one("SELECT * FROM posting_sessions WHERE id=?", mid)
            if not s or s["closed"]:
                return "discarded"
            segs = ([] if replace else loads(s["segments"], [])) + g.segments
            f = loads(s["fetch"], {}) or {}
            notes = ([] if replace else f.get("notes", [])) + g.notes
            for a in g.assets:
                path = self.d.tempfiles.write(f"{mid}-{a.id}", a.data)
                tx.x("INSERT OR REPLACE INTO posting_assets(session_id, id, kind, url, mime, width, height, temp_path) VALUES (?,?,?,?,?,?,?,?)",
                     mid, a.id, a.kind, a.url, a.mime, a.width, a.height, path)
            text = "\n".join(x["text"] for x in segs)
            status = "processing" if segs else "fetch_failed"
            # 부분 확인 여부: 이번 결과 또는 이전 결과 중 ok가 있으면 ok
            fstatus = "ok" if (g.status == "ok" or (not replace and f.get("status") == "ok")) else (g.status if segs else "failed")
            tx.x("UPDATE posting_sessions SET text=?, text_sha256=?, segments=?, status=?, requirements=NULL, evaluations=NULL, fetch=? WHERE id=?",
                 text, text_hash(text) if text else "", dumps(segs), status,
                 dumps({**f, "stage": "요건 분석 대기" if segs else "가져오지 못함", "status": fstatus, "notes": notes,
                        "unsure": [{"id": x["id"], "text": x["text"][:80], "words": x["unsure"]} for x in segs if x.get("unsure")],  # OCR 확인 필요 줄(요건과 이어지지 않아도)
                        "partial": [] if fstatus == "ok" else ([] if replace else f.get("partial", [])) + g.partial, "title": g.title or f.get("title"),
                        "final_url": g.final_url or f.get("final_url"), "stats": {**(f.get("stats") or {}), **g.stats}, "segments": len(segs),
                        "images": tx.val("SELECT COUNT(*) FROM posting_assets WHERE session_id=?", mid)}), mid)
        return status

    def asset(self, mid: str, aid: str) -> tuple[bytes, str]:
        with self.d.tempdb.read() as tx:
            self.postings._session(tx, mid)
            a = tx.one("SELECT * FROM posting_assets WHERE session_id=? AND id=?", mid, aid)
        if not a:
            raise NotInScope("공고 이미지가 없어요(세션이 끝났을 수 있어요)")
        with open(a["temp_path"], "rb") as fh:
            return fh.read(), a["mime"] or "image/png"

    def attach_evidence(self, mid: str, raw: dict[str, Any]) -> dict[str, Any]:
        """요건 추출 결과의 근거 문장 → 실제 공고 구간(문단·이미지 영역). 못 맞춘 근거는 위치 없이 둔다(추정 금지)."""
        with self.d.tempdb.read() as tx:
            segs = loads(tx.val("SELECT segments FROM posting_sessions WHERE id=?", mid), []) or []
        if not segs:
            return raw
        for k in ("required", "preferred", "roles", "other_required", "other_preferred"):
            for it in raw.get(k, []) or []:
                if isinstance(it, dict) and not it.get("source"):
                    it["source"] = _match_evidence(segs, it.get("evidence") or it.get("name") or "")
        return refine_listed(raw, segs)

    def sweep_assets(self) -> int:
        with self.d.tempdb.uow() as tx:
            old = tx.q("SELECT a.temp_path FROM posting_assets a LEFT JOIN posting_sessions s ON s.id=a.session_id WHERE s.id IS NULL OR s.closed=1 OR s.expires_at <= ?", self.d.now())
            tx.x("DELETE FROM posting_assets WHERE session_id NOT IN (SELECT id FROM posting_sessions WHERE closed=0 AND expires_at > ?)", self.d.now())
        for o in old:
            self.d.tempfiles.remove(o["temp_path"])
        return len(old)

    # ───────────────────────── 폴더 안 자료 ─────────────────────────
    def candidates(self, tx: Any, folder_ids: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """고른 폴더에서 이력서·포트폴리오 후보 파일만(이름·상위 폴더 이름·형식). 반환: (후보, 범위 통계)."""
        out, total, other = [], 0, 0
        for fid in folder_ids:
            title = tx.val("SELECT COALESCE(title_override, title) FROM documents WHERE id=?", fid)
            for e in tx.q("SELECT path, name, blob_id, size FROM folder_entries WHERE folder_id=? ORDER BY path", fid):
                total += 1
                if e["name"].lower().endswith(CANDIDATE_EXT) and CANDIDATE_NAME.search(e["path"]):
                    out.append({**e, "folder_id": fid, "folder_title": title, "location": " → ".join([title] + e["path"].split("/"))})
                else:
                    other += 1
        return out[:MAX_CANDIDATES], {"files": total, "candidates": min(len(out), MAX_CANDIDATES), "not_candidates": other, "over_limit": max(0, len(out) - MAX_CANDIDATES)}

    def pending_entries(self) -> list[dict[str, Any]]:
        """읽을 후보: 열려 있고 만료되지 않은 공고마다, 그 공고가 고른 폴더 안의 후보 항목(공고·폴더·경로·이름까지 고정).
        같은 내용(Blob)이 여러 폴더에 있어도 고른 폴더의 항목만 내놓는다. 내용 단위 캐시라 Blob 하나에 항목 하나만."""
        with self.d.tempdb.read() as ttx:
            sessions = [(r["id"], loads(r["scope"], []) or []) for r in ttx.q(
                "SELECT id, scope FROM posting_sessions WHERE closed=0 AND expires_at > ? AND scope IS NOT NULL AND scope<>'[]' ORDER BY created_at", self.d.now())]
        out: dict[str, dict[str, Any]] = {}
        with self.d.db.read() as tx:
            queued = {r["blob_id"] for r in tx.q("SELECT blob_id FROM entry_analyses WHERE status='queued'")}
            for mid, scope in sessions:
                cands, _ = self.candidates(tx, scope)
                for c in cands:
                    if c["blob_id"] in queued and c["blob_id"] not in out:
                        out[c["blob_id"]] = {"blob_id": c["blob_id"], "session_id": mid, "folder_id": c["folder_id"], "path": c["path"], "name": c["name"]}
        return list(out.values())[:3]

    def _still_selected(self, item: dict[str, Any]) -> bool:
        """모델 호출 직전 확인: 그 공고가 열려 있고 만료 전이며, 그 폴더가 지금 범위에 있고, 그 항목(경로·내용)이 아직 폴더에 있는가."""
        with self.d.tempdb.read() as ttx:
            s = ttx.one("SELECT closed, expires_at, scope FROM posting_sessions WHERE id=?", item["session_id"])
        if not s or s["closed"] or s["expires_at"] <= self.d.now() or item["folder_id"] not in (loads(s["scope"], []) or []):
            return False
        with self.d.db.read() as tx:
            return bool(tx.val("SELECT 1 FROM folder_entries WHERE folder_id=? AND path=? AND blob_id=?", item["folder_id"], item["path"], item["blob_id"]))

    def _drop(self, blob_id: str, sent: int) -> str:
        """범위가 바뀌어 더 보내지 않음. 다른 열린 공고가 같은 내용을 고르고 있으면 그 공고 항목으로 다시 줄 세운다."""
        still = any(x["blob_id"] == blob_id for x in self.pending_entries_all())
        with self.d.db.uow() as tx:
            if still:
                tx.x("UPDATE entry_analyses SET updated_at=? WHERE blob_id=?", self.d.now(), blob_id)
            else:
                tx.x("UPDATE entry_analyses SET status='dropped', reason=?, updated_at=? WHERE blob_id=? AND status='queued'",
                     "공고가 닫히거나 범위가 바뀌어 보내지 않았어요" if not sent else f"범위가 바뀌어 {sent}개 묶음만 보내고 멈췄어요", self.d.now(), blob_id)
        return "dropped" if not sent else "stopped"

    def pending_entries_all(self) -> list[dict[str, Any]]:
        with self.d.tempdb.read() as ttx:
            sessions = [(r["id"], loads(r["scope"], []) or []) for r in ttx.q(
                "SELECT id, scope FROM posting_sessions WHERE closed=0 AND expires_at > ? AND scope IS NOT NULL AND scope<>'[]'", self.d.now())]
        with self.d.db.read() as tx:
            return [{"blob_id": c["blob_id"]} for _, scope in sessions for c in self.candidates(tx, scope)[0]]

    def process_entry(self, item: dict[str, Any]) -> str:
        """후보 파일 하나 읽기: 파서(글자·스캔 OCR, 이 맥) → GPT 분석(기술·역할·본인 참여). 결과는 Blob별 캐시(같은 내용은 한 번만).
        모델 입력의 이름은 고른 폴더 항목의 이름만 쓰고, 묶음마다 보내기 직전에 범위를 다시 확인한다.
        반환: done(보내고 분석 완료) / failed(보냈지만 실패) / dropped(보내기 전에 범위가 바뀜, 0건 전송) / stopped(일부 보낸 뒤 멈춤)."""
        from inkwell.ai_routing import user_paused
        from inkwell.extraction.domain import merge_profiles, plan_chunks
        d = self.d
        if user_paused(d):
            return "waiting_ai"
        blob_id, name = item["blob_id"], item["name"] or "자료"
        with d.db.read() as tx:
            b = tx.one("SELECT * FROM blobs WHERE id=?", blob_id)
        if not b:
            return "gone"
        sent = 0
        try:
            data = d.blobs.read(b["storage_key"])
            fmt = d.parsers.detect(data[:8192], name, b["mime"])
            res = d.parsers.parse(fmt, data, name)
            segs = [{"id": f"e{i}", "text": s.text, "label": s.locator.label(), "loc": s.locator.to_dict()} for i, s in enumerate(res.segments, 1) if s.text.strip()]
            if not segs:
                raise ValueError("글자를 읽지 못했어요")
            plan = plan_chunks([{"id": s["id"], "text": s["text"]} for s in segs], budget=6000, max_calls=3, tail_calls=1)
            parts = []
            for c in plan.chunks:
                if not self._still_selected(item):  # 보내기 직전 범위 재확인(닫기·만료·선택 해제)
                    return self._drop(blob_id, sent)
                sent += 1
                parts.append(d.ai.profile({"title": name, "segments": c.items}, []))
            prof = merge_profiles(parts)
            status, reason = "done", None
        except Exception as ex:
            if type(ex).__name__ in ("AiUnavailable", "UserPaused"):
                return "waiting_ai"
            segs, prof, status, reason = [], None, "failed", (("전송 후 실패: " if sent else "보내기 전 실패: ") + str(ex))[:200]
        with d.db.uow() as tx:
            tx.x("UPDATE entry_analyses SET status=?, segments=?, profile=?, reason=?, updated_at=? WHERE blob_id=?", status, dumps(segs), dumps(prof), reason, d.now(), blob_id)
        # 이 파일을 기다리던 공고 세션은 다시 평가
        for mid in self.postings.pending_scope():
            self.postings.evaluate(mid)
        return status

    def evaluate_entries(self, tx: Any, folder_ids: list[str], req: Any) -> dict[str, Any]:
        """폴더 후보 파일 평가. 아직 안 읽은 파일은 읽기 대기열에 넣고 ‘아직 읽지 않은 범위’로 알린다."""
        cands, scope = self.candidates(tx, folder_ids)
        evals, waiting, failed, queue = [], [], [], []
        for c in cands:
            a = tx.one("SELECT * FROM entry_analyses WHERE blob_id=?", c["blob_id"])
            if not a:
                queue.append(c["blob_id"])  # 읽기 대기열에 넣는 것은 호출한 쪽이 쓰기 트랜잭션으로
                a = {"status": "queued"}
            if a["status"] == "dropped":  # 예전에 범위가 바뀌어 보내지 않은 파일을 다시 고름 → 다시 줄 세움
                queue.append(c["blob_id"])
                a = {"status": "queued"}
            if a["status"] == "queued":
                waiting.append(c["location"])
                continue
            if a["status"] != "done":
                failed.append({"location": c["location"], "reason": a.get("reason")})
                continue
            evals.append(_eval_entry(c, loads(a["segments"], []), loads(a["profile"], {}), req))
        return {"evaluations": evals, "queue": queue, "scope": {**scope, "analyzed": len(evals), "waiting": waiting, "failed": failed}}


def _eval_entry(c: dict[str, Any], segs: list[dict[str, Any]], prof: dict[str, Any], req: Any) -> dict[str, Any]:
    """폴더 안 파일 하나를 기존 규칙으로 평가(참여 확인은 파일에 붙일 수 없어 모델 판정만 → 모호하면 확인 후보)."""
    by = {s["id"]: s for s in segs}
    q = lambda sid: (by.get(sid) or {}).get("text", "")[:200] if sid else ""  # noqa: E731
    vp = VersionProfile(f"entry:{c['blob_id']}", prof.get("ownership") or "review", prof.get("ownership_segment_id"), q(prof.get("ownership_segment_id")),
                        tuple(SkillClaim(s["name"], s.get("status", "used"), s.get("mine"), s.get("segment_id"), q(s.get("segment_id"))) for s in prof.get("skills") or []),
                        tuple(RoleClaim(r["name"], r.get("mine"), r.get("segment_id"), q(r.get("segment_id"))) for r in prof.get("roles") or []),
                        tuple(t["name"] for t in prof.get("topics") or []))
    verdict = judge_ownership(vp, None)
    skills, roles = counted_claims(vp, verdict, None)
    sc = score_posting(req, [s.name for s in skills], [r.name for r in roles])

    def ev(sid: str | None) -> dict[str, Any] | None:
        s = by.get(sid or "")
        if not s:
            return None
        return {"quote": s["text"][:200], "label": s.get("label") or "", "locator": s.get("loc"), "entry": {"folder_id": c["folder_id"], "path": c["path"]}}

    skill_ev = {s.name: ev(s.segment_id) for s in skills}
    return {
        "document_id": f"{c['folder_id']}:{c['path']}", "entry": {"folder_id": c["folder_id"], "path": c["path"], "location": c["location"]},
        "title": c["name"], "version_id": None, "ownership": verdict.verdict, "ownership_reason": verdict.reason, "by_user": False,
        "ownership_evidence": ev(prof.get("ownership_segment_id")), "total": str(sc.total), "skill": str(sc.skill), "role": sc.role,
        "no_skill_axis": sc.no_skill_axis, "no_role_axis": sc.no_role_axis,
        "matched_required": [{"label": l, "evidence": next((e for k, e in skill_ev.items() if k.lower() in l.lower() or l.lower() in k.lower()), None)} for l in sc.matched_required],
        "matched_preferred": [{"label": l, "evidence": next((e for k, e in skill_ev.items() if k.lower() in l.lower() or l.lower() in k.lower()), None)} for l in sc.matched_preferred],
        "matched_role": sc.matched_role, "role_evidence": next((ev(r.segment_id) for r in roles if normalize_role(r.name) == sc.matched_role), None),
        "skills": [s.name for s in skills], "roles": [r.name for r in roles], "all_roles": [r.name for r in vp.roles if r.mine is not False],
    }


def one_line(p: dict[str, Any], doc_label: str) -> str:
    """‘어떤 공고 조건이 내 자료의 어느 페이지·문단과 맞았는지’ 한 줄."""
    parts = []
    for k, items in (("필수", p.get("matched_required") or []), ("우대", p.get("matched_preferred") or [])):
        for m in items:
            ev = m.get("evidence") or {}
            parts.append(f"{k} {m['label']} ↔ {doc_label}{(' ' + ev['label']) if ev.get('label') else ''}")
    if p.get("matched_role"):
        ev = p.get("role_evidence") or {}
        parts.append(f"역할 {p['matched_role']} ↔ {doc_label}{(' ' + ev['label']) if ev.get('label') else ''}")
    return " · ".join(parts[:4]) or "맞은 조건 없음"


__all__ = ["PostingIntake", "one_line", "Locator"]
