"""공고 맞춤(R12) 유스케이스. 공고 원문과 분석 결과는 임시 영역(temp DB)에만 둔다(TTL 1시간, 백업 제외).

자료당 한 번, 현재 열람 버전으로 평가하고 version_id를 고정한다. 기준점을 바꾸면 모델을 다시 부르지 않고
저장된 점수로 추천만 다시 판정한다. 참여 확인·철회와 휴지통은 조회할 때마다 다시 반영한다.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from inkwell.catalog.application import CaptureItem, CaptureItems
from inkwell.posting.domain import (
    Participation, RoleClaim, Score, SkillClaim, VersionProfile, build_requirements, counted_claims, is_recommended, judge_ownership,
    missing_skills, normalize_role, role_focus_ok, score_posting, skill_key, validate_threshold,
)
from inkwell.shared.app import Deps, display_title, dumps, loads
from inkwell.shared.kernel import Conflict, Expired, Invalid, Locator, NeedsInput, NotInScope, compact, norm_text


def text_hash(t: str) -> str:
    return hashlib.sha256(norm_text(t).encode()).hexdigest()


def get_threshold(tx: Any) -> int:
    return int(tx.val("SELECT value FROM settings WHERE key='recommend_threshold'") or 50)


def load_profile(tx: Any, vid: str) -> VersionProfile | None:
    p = tx.one("SELECT * FROM version_profiles WHERE version_id=?", vid)
    if not p or not p["profiled"]:
        return None  # 빠른 요약만 있고 주제·참여 분석은 아직
    q = lambda sid: (tx.val("SELECT raw_text FROM segments WHERE id=?", sid) or "")[:200] if sid else ""
    return VersionProfile(
        vid, p["ownership"] or "review", p["ownership_segment_id"], q(p["ownership_segment_id"]),
        tuple(SkillClaim(s["name"], s["status"], s.get("mine"), s.get("segment_id"), q(s.get("segment_id"))) for s in loads(p["skills"], [])),
        tuple(RoleClaim(r["name"], r.get("mine"), r.get("segment_id"), q(r.get("segment_id"))) for r in loads(p["roles"], [])),
        tuple(t["name"] for t in loads(p["topics"], [])),
    )


def load_participation(tx: Any, vid: str) -> Participation | None:
    r = tx.one("SELECT * FROM participations WHERE version_id=?", vid)
    if not r:
        return None
    return Participation(vid, bool(r["confirmed"]), r["note"], r["segment_id"], r["quote"], bool(r["revoked"]))


def _ev(tx: Any, vid: str, sid: str | None, quote: str = "") -> dict[str, Any] | None:
    if not sid:
        return {"version_id": vid, "quote": quote, "locator": {"kind": "field", "name": "내 참여 메모"}, "label": "내 참여 메모"} if quote else None
    s = tx.one("SELECT id, raw_text, locator FROM segments WHERE id=?", sid)
    if not s:
        return None
    loc = Locator.from_dict(loads(s["locator"]))
    return {"segment_id": s["id"], "version_id": vid, "quote": s["raw_text"][:200], "locator": loc.to_dict(), "label": loc.label()}


def evaluate_documents(tx: Any, reqs: dict[str, Any], self_hash: str | None = None, doc_filter: set[str] | None = None, fixed_versions: dict[str, str] | None = None) -> dict[str, Any]:
    """활성 자료 전체를 자료당 한 번 평가한다(통 수와 무관). fixed_versions가 있으면 그 버전으로."""
    req = build_requirements(reqs.get("required", []), reqs.get("preferred", []), [r["name"] if isinstance(r, dict) else r for r in reqs.get("roles", [])])
    if req.empty:
        raise NeedsInput("역할이나 기술 요건을 추가해 주세요")
    evals, unprocessed, partial = [], [], []
    for d in tx.q("SELECT d.*, v.id AS vid, v.text_status, v.blob_id, v.body_text FROM documents d JOIN versions v ON v.id=d.current_version_id WHERE d.visibility='active' ORDER BY d.id"):
        if doc_filter is not None and d["id"] not in doc_filter:
            continue
        vid = (fixed_versions or {}).get(d["id"], d["vid"])
        if self_hash:
            body = " ".join(r["raw_text"] for r in tx.q("SELECT raw_text FROM segments WHERE version_id=? ORDER BY ordinal", vid))
            if (d["body_text"] and text_hash(d["body_text"]) == self_hash) or (body and text_hash(body) == self_hash):
                continue  # 분석 중인 공고 자체는 자기 일치로 후보에 넣지 않음(T27)
        prof = load_profile(tx, vid)
        if prof is None:
            unprocessed.append({"document_id": d["id"], "title": display_title(d), "reason": "분석 대기" if d["text_status"] in ("queued", "running") else f"본문 {d['text_status']}"})
            continue
        if d["text_status"] == "partial":
            partial.append(d["id"])
        evals.append(_eval_one(tx, d["id"], display_title(d), vid, prof, req))
    return {"requirements": req, "evaluations": evals, "unprocessed": unprocessed, "partial": partial}


def _eval_one(tx: Any, did: str, title: str, vid: str, prof: VersionProfile, req: Any) -> dict[str, Any]:
    part = load_participation(tx, vid)
    verdict = judge_ownership(prof, part)
    skills, roles = counted_claims(prof, verdict, part)
    sc = score_posting(req, [s.name for s in skills], [r.name for r in roles])
    skill_ev = {s.name: _ev(tx, vid, s.segment_id) for s in skills}
    return {
        "document_id": did, "title": title, "version_id": vid, "ownership": verdict.verdict, "ownership_reason": verdict.reason, "by_user": verdict.by_user,
        "ownership_evidence": _ev(tx, vid, verdict.segment_id, verdict.quote), "total": str(sc.total), "skill": str(sc.skill), "role": sc.role,
        "no_skill_axis": sc.no_skill_axis, "no_role_axis": sc.no_role_axis,
        "matched_required": [{"label": l, "evidence": next((e for k, e in skill_ev.items() if any(o in l.lower() for o in [k.lower()]) or k.lower() in l.lower()), None)} for l in sc.matched_required],
        "matched_preferred": [{"label": l, "evidence": next((e for k, e in skill_ev.items() if k.lower() in l.lower()), None)} for l in sc.matched_preferred],
        "matched_role": sc.matched_role, "role_evidence": next((_ev(tx, vid, r.segment_id) for r in roles if normalize_role(r.name) == sc.matched_role), None),
        "skills": [s.name for s in skills], "roles": [r.name for r in roles], "all_roles": [r.name for r in prof.roles if r.mine is not False],
    }


def req_to_json(req: Any, raw: dict[str, Any]) -> dict[str, Any]:
    ev = {x["name"]: x.get("evidence", "") for k in ("required", "preferred") for x in raw.get(k, []) if isinstance(x, dict)}
    return {
        "required": [{"name": r.label, "evidence": r.evidence or ev.get(r.label, "")} for r in req.required],
        "preferred": [{"name": r.label, "evidence": r.evidence or ev.get(r.label, "")} for r in req.preferred],
        "roles": [{"name": r, "evidence": next((x.get("evidence", "") for x in raw.get("roles", []) if isinstance(x, dict) and normalize_role(x["name"]) == r), "")} for r in req.roles],
    }


def present(tx: Any, evals: list[dict[str, Any]], req_raw: dict[str, Any], threshold: int, role_focus: str | None = None) -> dict[str, Any]:
    """저장된 평가 → 화면 결과. 휴지통·버전 변경·참여 확인 변화는 매번 다시 확인한다."""
    req = build_requirements(req_raw.get("required", []), req_raw.get("preferred", []), [r["name"] if isinstance(r, dict) else r for r in req_raw.get("roles", [])])
    picks, reviews, own_skill_sets = [], [], []
    focus_msg = None
    for e in evals:
        if e.get("entry"):  # 폴더 안 파일(낱개 자료 아님): 폴더가 지금도 활성인지만 확인
            if not tx.val("SELECT 1 FROM documents WHERE id=? AND visibility='active'", e["entry"]["folder_id"]):
                continue
            stale = False
        else:
            doc = tx.one("SELECT * FROM documents WHERE id=?", e["document_id"])
            if not doc or doc["visibility"] != "active":
                continue  # 결과 표시 후 삭제된 자료는 즉시 제외
            stale = doc["current_version_id"] != e["version_id"]
            prof = load_profile(tx, e["version_id"])
            if prof is not None:
                e = {**e, **_eval_one(tx, e["document_id"], display_title(doc), e["version_id"], prof, req)}  # 참여 확인·철회 반영(모델 재호출 없음)
        total = Fraction(e["total"])
        sc = Score(total, Fraction(e["skill"]), e["role"], e["no_skill_axis"], e["no_role_axis"])
        rec = is_recommended(e["ownership"], sc, threshold) and not stale
        if role_focus:
            rf = role_focus_ok(role_focus, e["all_roles"], req.roles)
            if not rf.keep:
                focus_msg = rf.reason or focus_msg
                continue
        rolls = [r["id"] for r in tx.q("SELECT r.id FROM memberships m JOIN rolls r ON r.id=m.roll_id WHERE m.document_id=? AND m.state IN ('auto','confirmed') AND r.deleted_at IS NULL ORDER BY r.created_at", e["document_id"])]
        from inkwell.posting.intake import one_line
        row = {**e, "score": float(total), "score_display": sc.display(threshold), "recommended": rec, "needs_reanalysis": stale, "roll_ids": rolls,
               "line": one_line(e, (e.get("entry") or {}).get("location") or e.get("title") or "")}
        if e["ownership"] == "own":
            own_skill_sets.append(e["skills"])
            picks.append(row)
        elif e["ownership"] == "review":
            reviews.append(row)
    picks.sort(key=lambda r: (-Fraction(r["total"]), r["document_id"]))
    reviews.sort(key=lambda r: (-Fraction(r["total"]), r["document_id"]))
    miss = [{"label": m.label, "kind": m.kind, "note": m.note} for m in missing_skills(req, own_skill_sets)]
    rec = [p for p in picks if p["recommended"]]
    return {"picks": picks, "review_candidates": reviews, "missing_skills": miss, "recommended_count": len(rec),
            "recommended_rolls": sorted({r for p in rec for r in p["roll_ids"]}), "role_focus_message": focus_msg,
            "axes": {"no_skill_axis": not req.required and not req.preferred, "no_role_axis": not req.roles}}


class Postings:
    def __init__(self, deps: Deps, capture: CaptureItems) -> None:
        self.d = deps
        self.capture = capture

    def analyze(self, request_key: str, text: str, requirements: dict[str, Any] | None = None, scope: list[str] | None = None, provider: str | None = None) -> dict[str, Any]:
        if not request_key:
            raise Invalid("request_key가 필요해요")
        from inkwell.ai_routing import choose
        prov, model = choose(self.d, provider)
        if not (text or "").strip():
            raise Invalid("공고 본문을 붙여넣어 주세요")
        now = self.d.now_dt()
        with self.d.tempdb.uow() as tx:
            ex = tx.one("SELECT * FROM posting_sessions WHERE request_key=?", request_key)
            if ex:
                return {"match_id": ex["id"], "status": ex["status"]}
            mid = self.d.ids.new("match")
            segs = [{"id": f"t{i}", "text": ln.strip(), "loc": {"kind": "text", "n": i}} for i, ln in enumerate([x for x in text.splitlines() if x.strip()], 1)]
            tx.insert("posting_sessions", {"id": mid, "request_key": request_key, "text": text, "text_sha256": text_hash(text), "status": "processing",
                                           "source": dumps({"kind": "text"}), "segments": dumps(segs), "fetch": dumps({"stage": "요건 분석 대기", "status": "ok", "notes": []}),
                                           "scope": dumps(scope) if scope else None, "ai_provider": prov, "ai_model": model,
                                           "requirements": dumps(requirements) if requirements else None, "user_edited": int(bool(requirements)),
                                           "created_at": now.isoformat(), "expires_at": (now + timedelta(seconds=self.d.settings.posting_ttl_seconds)).isoformat()})
        if requirements:
            self.evaluate(mid)
        return {"match_id": mid, "status": "processing"}

    def _session(self, tx: Any, mid: str, allow_expired: bool = False) -> dict[str, Any]:
        s = tx.one("SELECT * FROM posting_sessions WHERE id=?", mid)
        if not s or s["closed"]:
            raise Expired("공고 분석이 종료됐어요. 공고를 다시 붙여넣어 주세요")
        if not allow_expired and datetime.fromisoformat(s["expires_at"]) <= self.d.now_dt():
            raise Expired("공고 분석이 만료됐어요(1시간). 공고를 다시 붙여넣어 주세요")
        return s

    def edit_requirements(self, mid: str, requirements: dict[str, Any]) -> dict[str, Any]:
        with self.d.tempdb.uow() as tx:
            old = loads(self._session(tx, mid)["requirements"], {}) or {}
            requirements = {**{k: v for k, v in old.items() if k not in ("required", "preferred", "roles")}, **requirements}  # 회사·직무·기타 조건은 유지
            tx.x("UPDATE posting_sessions SET requirements=?, user_edited=1, status='processing' WHERE id=?", dumps(requirements), mid)
        return self.evaluate(mid)

    def process_ai(self, mid: str) -> str:
        """워커: 공고 요건 추출(로컬 AI) → 평가. 모델이 없으면 processing 상태로 대기."""
        with self.d.tempdb.read() as tx:
            s = self._session(tx, mid)
        if s["requirements"]:
            self.evaluate(mid)
            return "evaluated"
        from inkwell.extraction.domain import merge_postings, plan_text_windows

        from inkwell.ai_routing import ModeSwitched, ai_for, is_cloud_error
        attempt = s["ai_attempt"]
        try:
            ai = ai_for(self.d, s["ai_provider"], s["ai_model"])  # 시작할 때 기록한 방식(설정을 바꿔도 넘어가지 않음)
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "UserPaused":
                return "waiting_ai"  # 일시 중지: processing 그대로(재개하면 이어서)
            if type(e).__name__ != "ModeSwitched":
                raise
            with self.d.tempdb.uow() as tx:
                tx.x("UPDATE posting_sessions SET status='failed', ai_error=? WHERE id=? AND ai_attempt=? AND status='processing'",
                     dumps({"kind": "mode_switched", "message": str(e), "retryable": True}), mid, attempt)
            return "failed"
        wins, text_cov = plan_text_windows(s["text"], size=3500, max_calls=16)  # 공고 하단의 지원 조건까지. 창 크기는 gpt-oss 4096 토큰 문맥에 맞춤
        try:
            parts = [ai.extract_posting(w) for w in wins]  # 클라우드에는 공고에서 읽은 텍스트 창만 간다
            raw = merge_postings(parts)
            raw["text_coverage"] = text_cov
            info = next((p.get("info") for p in parts if p.get("info")), None) or {}
            for p in parts[1:]:  # 회사·직무는 처음 보인 값, 기타 조건은 모든 창에서
                for k in ("company", "position"):
                    info.setdefault(k, (p.get("info") or {}).get(k))
            raw["info"] = info
            for k in ("other_required", "other_preferred"):
                seen, out = set(), []
                for p in parts:
                    for it in p.get(k, []) or []:
                        key = compact(it["name"])
                        if key not in seen:
                            seen.add(key)
                            out.append(it)
                raw[k] = out
            from inkwell.posting.intake import PostingIntake
            raw = PostingIntake(self.d, self).attach_evidence(mid, raw)
        except Exception as e:
            if type(e).__name__ == "AiUnavailable":
                return "waiting_ai"
            err = e.to_dict() if is_cloud_error(e) else None  # 한도·권한·로그인 오류는 자동 재시도하지 않음(failed에서 멈춤)
            with self.d.tempdb.uow() as tx:  # 그 사이 사용자가 요건을 고쳤거나 다시 시도했으면 이 실패는 버린다
                tx.x("UPDATE posting_sessions SET status='failed', coverage=?, ai_error=? WHERE id=? AND ai_attempt=? AND user_edited=0 AND status='processing'",
                     dumps({"reason": (err["message"] if err else str(e))[:200]}), dumps(err) if err else None, mid, attempt)
            return "failed"
        with self.d.tempdb.uow() as tx:
            s2 = tx.one("SELECT * FROM posting_sessions WHERE id=?", mid)
            if not s2 or s2["closed"] or datetime.fromisoformat(s2["expires_at"]) <= self.d.now_dt():
                return "discarded"  # 종료·만료 뒤에는 결과를 폐기(임시 데이터가 다시 생기지 않게)
            if s2["user_edited"] or s2["requirements"] or s2["ai_attempt"] != attempt:
                return "discarded"  # 늦게 온 응답이 사용자가 고친 요건·새 시도를 덮지 않게
            tx.x("UPDATE posting_sessions SET requirements=?, model=?, ai_error=NULL WHERE id=?", dumps(raw), f"{s['ai_provider'] or 'local'}:{s['ai_model'] or ai.name}", mid)
        self.evaluate(mid)
        return "evaluated"

    def evaluate(self, mid: str) -> dict[str, Any]:
        with self.d.tempdb.read() as ttx:
            s = self._session(ttx, mid)
        raw = loads(s["requirements"], {})
        queue: list[str] = []
        with self.d.db.read() as tx:
            try:
                r = evaluate_documents(tx, raw, s["text_sha256"])
                status = "partial" if r["unprocessed"] or r["partial"] else "complete"
                req_json = req_to_json(r["requirements"], raw)
                for k in ("text_coverage", "info", "other_required", "other_preferred"):
                    req_json[k] = raw.get(k)
                # 원문 위치·표시는 정규화한 이름으로 잇는다(모델의 ‘프론트 엔드 개발자’ → 역할 ‘프론트엔드’)
                key = lambda k, n: normalize_role(n) if k == "roles" else skill_key(n)
                src = {(k, key(k, x["name"])): x for k in ("required", "preferred", "roles") for x in raw.get(k, []) if isinstance(x, dict)}
                for k in ("required", "preferred", "roles"):
                    for x in req_json[k]:
                        o = src.get((k, key(k, x["name"]))) or {}
                        x["source"] = o.get("source")
                        for f in ("unsure", "derived", "user"):
                            if o.get(f):
                                x[f] = o[f]
                evals = r["evaluations"]
                cov = {"total": len(evals) + len(r["unprocessed"]), "analyzed": len(evals), "partial": len(r["partial"]), "unprocessed": r["unprocessed"],
                       "posting_text": raw.get("text_coverage")}
                scope = loads(s["scope"], []) or []
                if scope:  # 사용자가 고른 폴더 안 후보 파일도(낱개 자료로 등록하지 않음)
                    from inkwell.posting.intake import PostingIntake
                    fe = PostingIntake(self.d, self).evaluate_entries(tx, scope, r["requirements"])
                    evals = evals + fe["evaluations"]
                    cov["folders"] = fe["scope"]
                    queue = fe["queue"]
                    if fe["scope"]["waiting"]:
                        status = "partial"
            except NeedsInput:
                status, req_json, evals, cov = "needs_input", {"required": [], "preferred": [], "roles": []}, [], {"reason": "역할이나 기술을 추가해 주세요"}
        if queue:
            with self.d.db.uow() as tx:
                for b in queue:
                    tx.x("INSERT INTO entry_analyses(blob_id, status, updated_at) VALUES (?,?,?) ON CONFLICT(blob_id) DO UPDATE SET status='queued', reason=NULL, updated_at=excluded.updated_at WHERE entry_analyses.status='dropped'", b, "queued", self.d.now())
        with self.d.tempdb.uow() as tx:
            tx.x("UPDATE posting_sessions SET status=?, requirements=?, evaluations=?, coverage=? WHERE id=? AND closed=0", status, dumps(req_json), dumps(evals), dumps(cov), mid)
        return {"match_id": mid, "status": status}

    def get(self, mid: str, cursor: str | None = None, limit: int = 20, role_focus: str | None = None, threshold: int | None = None) -> dict[str, Any]:
        with self.d.tempdb.read() as ttx:
            s = self._session(ttx, mid)
        ai_state = None
        with self.d.db.read() as tx:
            th = threshold if threshold is not None else get_threshold(tx)
            with self.d.tempdb.read() as ttx:
                assets = ttx.q("SELECT id, kind, url, width, height FROM posting_assets WHERE session_id=? ORDER BY rowid", mid)
            base = {"match_id": mid, "status": s["status"], "threshold": th, "expires_at": s["expires_at"], "user_edited": bool(s["user_edited"]),
                    "coverage": loads(s["coverage"], {}), "model": s["model"], "source": loads(s["source"], {}) or {"kind": "text"},
                    "fetch": loads(s["fetch"], {}) or {}, "assets": assets, "scope": loads(s["scope"], []) or [],
                    "ai_provider": s["ai_provider"] or "local", "ai_model": s["ai_model"], "ai_error": loads(s["ai_error"], None)}
            req = loads(s["requirements"], None)
            if s["status"] in ("fetching", "fetch_failed"):
                return {**base, "waiting_reason": (base["fetch"].get("detail") or "공고를 가져오는 중") if s["status"] == "fetching" else "본문을 가져오지 못했어요",
                        "req": [], "pref": [], "role": [], "picks": [], "review_candidates": [], "missing_skills": [], "next_cursor": None}
            if s["status"] == "processing" and not s["evaluations"]:
                from inkwell.ai_routing import waiting_reason
                why = waiting_reason(self.d, s["ai_provider"])  # 일시 중지·로그인·한도·인터넷·로컬 AI 미준비를 구분(기록된 방식 기준 문구)
                ai_state = why or ("ChatGPT로 요건 분석 중" if s["ai_provider"] == "chatgpt" else "로컬 AI로 요건 분석 중")
                return {**base, "waiting_reason": ai_state, "req": [], "pref": [], "role": [], "picks": [], "review_candidates": [], "missing_skills": [], "next_cursor": None}
            req = req or {"required": [], "preferred": [], "roles": []}
            if s["status"] == "needs_input":
                return {**base, "req": [], "pref": [], "role": [], "picks": [], "review_candidates": [], "missing_skills": [], "recommended_count": 0, "next_cursor": None,
                        "message": "역할이나 기술을 추가해 주세요"}
            res = present(tx, loads(s["evaluations"], []), req, th, role_focus)
        start = int(cursor or 0)
        picks = res["picks"]
        extra = {"info": req.get("info") or {}, "other_required": req.get("other_required") or [], "other_preferred": req.get("other_preferred") or []}
        return {**base, **extra, "req": req["required"], "pref": req["preferred"], "role": req["roles"], **{k: v for k, v in res.items() if k != "picks"},
                "picks": picks[start:start + limit], "total_picks": len(picks), "next_cursor": str(start + limit) if start + limit < len(picks) else None}

    def close(self, mid: str) -> dict[str, Any]:
        with self.d.tempdb.uow() as tx:
            tx.x("DELETE FROM posting_sessions WHERE id=?", mid)
        return {"closed": mid}

    def save(self, mid: str, request_key: str) -> dict[str, Any]:
        """공고 원문을 명시적으로 자료실에 저장. 같은 요청의 재전송은 기존 ID(새 세션에서도)."""
        rid = f"posting-save:{request_key}"
        with self.d.db.read() as tx:
            c = tx.one("SELECT * FROM captures WHERE client_request_id=? AND item_key='posting'", rid)
        if c:
            return {"status": "existing", "capture_id": c["id"], "document_id": c["document_id"], "version_id": c["version_id"]}
        with self.d.tempdb.read() as tx:
            s = self._session(tx, mid)
        src = loads(s["source"], {}) or {}
        head = f"공고 링크: {src['url']}\n\n" if src.get("url") else ""
        items = [CaptureItem("posting", "text", "text", filename="공고.txt", text=head + s["text"])]
        with self.d.tempdb.read() as tx:  # 공고 이미지 사본도 함께 보관(사용자가 ‘자료실에도 저장’을 고른 때만)
            assets = tx.q("SELECT id, mime, temp_path FROM posting_assets WHERE session_id=? ORDER BY rowid", mid)
        for a in assets:
            try:
                with open(a["temp_path"], "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp", "application/pdf": ".pdf"}.get((a["mime"] or "").split(";")[0], ".png")
            items.append(CaptureItem(f"posting-asset-{a['id']}", "file", "drop", filename=f"공고 이미지 {a['id']}{ext}", mime=a["mime"] or "", chunks=[data]))
        res = self.capture.execute(rid, items)
        out = res[0].to_dict()
        out["assets_saved"] = sum(1 for x in res[1:] if x.status in ("saved", "existing"))
        return out

    def sweep(self) -> int:
        with self.d.tempdb.uow() as tx:
            return tx.x("DELETE FROM posting_sessions WHERE expires_at <= ? OR closed=1", self.d.now())

    def pending_scope(self) -> list[str]:
        """폴더 범위가 있고 아직 열려 있는 세션(폴더 안 파일을 다 읽으면 다시 평가)."""
        with self.d.tempdb.read() as tx:
            return [r["id"] for r in tx.q("SELECT id FROM posting_sessions WHERE scope IS NOT NULL AND scope<>'[]' AND closed=0 AND expires_at > ? AND status IN ('partial','complete')", self.d.now())]

    def retry(self, mid: str, provider: str | None = None) -> dict[str, Any]:
        """실패한 요건 분석을 다시: 같은 방식(‘다시 시도’) 또는 사용자가 고른 방식(‘로컬 AI로 실행’). 진행 중인 시도는 번호로 무효화."""
        from inkwell.ai_routing import choose_retry
        with self.d.tempdb.read() as tx:
            s = self._session(tx, mid)
        if s["status"] != "failed" or s["user_edited"]:
            raise Invalid("다시 분석할 수 있는 상태가 아니에요")
        prov, model = choose_retry(self.d, provider, s["ai_provider"])
        with self.d.tempdb.uow() as tx:
            tx.x("UPDATE posting_sessions SET status='processing', ai_provider=?, ai_model=?, ai_error=NULL, coverage=NULL, ai_attempt=ai_attempt+1 WHERE id=? AND status='failed'",
                 prov, model, mid)
        return {"match_id": mid, "status": "processing", "ai_provider": prov}

    def provider(self, mid: str) -> str:
        with self.d.tempdb.read() as tx:
            return tx.val("SELECT ai_provider FROM posting_sessions WHERE id=?", mid) or "local"

    def pending(self) -> list[str]:
        with self.d.tempdb.read() as tx:
            return [r["id"] for r in tx.q("SELECT id FROM posting_sessions WHERE status='processing' AND closed=0 AND expires_at > ?", self.d.now())]


class RecommendationSettings:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def get(self) -> dict[str, Any]:
        with self.d.db.read() as tx:
            r = tx.one("SELECT * FROM settings WHERE key='recommend_threshold'")
            return {"threshold": int(r["value"]), "revision": r["revision"]}

    def set(self, threshold: Any, expected_revision: int | None = None) -> dict[str, Any]:
        t = validate_threshold(threshold)
        with self.d.db.uow() as tx:
            r = tx.one("SELECT * FROM settings WHERE key='recommend_threshold'")
            if expected_revision is not None and r["revision"] != expected_revision:
                raise Conflict("설정이 이미 바뀌었어요", latest={"threshold": int(r["value"]), "revision": r["revision"]})
            tx.x("UPDATE settings SET value=?, revision=revision+1 WHERE key='recommend_threshold'", str(t))
        return self.get()


class PortfolioEvidence:
    """PUT /versions/{id}/portfolio-evidence: 참여 판정과 근거 메모·위치(버전별, 새 버전에 승계하지 않음)."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def put(self, version_id: str, confirmed: bool | None, note: str = "", segment_id: str | None = None, revoke: bool = False, expected_revision: int | None = None) -> dict[str, Any]:
        from inkwell.shared.app import active_version

        now = self.d.now()
        with self.d.db.uow() as tx:
            active_version(tx, version_id)
            cur = tx.one("SELECT * FROM participations WHERE version_id=?", version_id)
            if expected_revision is not None and cur and cur["revision"] != expected_revision:
                raise Conflict("참여 확인이 이미 바뀌었어요", latest=cur)
            quote = ""
            if segment_id:
                s = tx.one("SELECT raw_text FROM segments WHERE id=? AND version_id=?", segment_id, version_id)
                if not s:
                    raise NotInScope("이 버전에 해당 위치가 없어요")
                quote = s["raw_text"][:200]
            if revoke:
                if not cur:
                    raise NotInScope("철회할 참여 확인이 없어요")
                tx.x("UPDATE participations SET revoked=1, revision=revision+1, updated_at=? WHERE version_id=?", now, version_id)
            else:
                if confirmed is None:
                    raise Invalid("confirmed 값이 필요해요")
                if confirmed and not note.strip() and not segment_id:
                    raise Invalid("참여 근거(구절 또는 메모)를 함께 남겨 주세요")
                if cur:
                    tx.x("UPDATE participations SET confirmed=?, note=?, segment_id=?, quote=?, revoked=0, revision=revision+1, updated_at=? WHERE version_id=?",
                         int(confirmed), note, segment_id, quote, now, version_id)
                else:
                    tx.insert("participations", {"version_id": version_id, "confirmed": int(confirmed), "note": note, "segment_id": segment_id, "quote": quote, "updated_at": now})
            return tx.one("SELECT * FROM participations WHERE version_id=?", version_id)
