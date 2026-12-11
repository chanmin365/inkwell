"""AI 요청(R13)·저장한 요청(R14) 유스케이스.

StartRequestRun은 실행을 queued로 기록하며 ‘실행에 고정되는 값’을 저장하고 곧바로 run_id를 돌려준다.
워커(ProcessRun)가 해석·평가를 하고, 모으기 커밋은 실행 행 잠금(BEGIN IMMEDIATE) 안에서
취소 요청을 다시 읽어 한쪽만 진행한다(§9.4 취소와 커밋의 동시성).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from inkwell.posting.application import Postings, evaluate_documents, get_threshold, load_participation, load_profile, present
from inkwell.posting.domain import judge_ownership
from inkwell.requests.domain import (
    EXCLUDE_LABELS, Candidate, RequestIntent, RollRef, RunChange, CurrentMembership, SegmentText, TopicRollMembership,
    TargetDecision, cancel_outcome, match_topic, plan_collect, plan_undo, resolve_target, scope_question_needed, short_purpose_name,
)
from inkwell.search.application import SearchLibrary
from inkwell.search.domain import resolve_period
from inkwell.shared.app import Deps, display_title, dumps, loads
from inkwell.shared.kernel import Conflict, Evidence, Expired, Invalid, Locator, NotInScope, normalize_name

SCAN_PAGE = 200


def run_view(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": r["id"], "request_key": r["request_key"], "text": r["text"], "intent": r["intent"], "status": r["status"],
        "cancel_requested": bool(r["cancel_requested"]), "conditions": loads(r["conditions"], {}), "saved_request_id": r["saved_request_id"],
        "saved_request_revision": r["saved_request_revision"], "posting_session_id": r["posting_session_id"], "threshold": r["threshold"],
        "source_run_id": r["source_run_id"], "target_roll_id": r["target_roll_id"], "needs": loads(r["needs"]), "result": loads(r["result"]),
        "undo": loads(r["undo"]), "error": r["error"], "created_at": r["created_at"], "updated_at": r["updated_at"],
        "ai_provider": r["ai_provider"] or "local", "ai_model": r["ai_model"], "ai_error": loads(r["ai_error"]),
    }


class RequestRuns:
    def __init__(self, deps: Deps, search: SearchLibrary, postings: Postings) -> None:
        self.d = deps
        self.search = search
        self.postings = postings

    # ───────────────────────── 시작 ─────────────────────────
    def start(self, request_key: str, text: str | None = None, saved_request_id: str | None = None, saved_request_revision: int | None = None,
              posting_session_id: str | None = None, source_run_id: str | None = None, collect_mode: str | None = None,
              target_roll_id: str | None = None, target_roll_name: str | None = None, conditions: dict[str, Any] | None = None, mode: str | None = None,
              provider: str | None = None) -> dict[str, Any]:
        """POST /request-runs. 같은 request_key는 같은 실행(더블클릭·재전송 합치기)."""
        if not request_key:
            raise Invalid("request_key가 필요해요")
        d = self.d
        now = d.now()
        prov = model = None
        if not (saved_request_id or source_run_id or conditions):
            from inkwell.ai_routing import choose
            prov, model = choose(d, provider)  # 시작할 때 고정(설정을 바꿔도 이 실행은 이 방식)
        with d.db.uow() as tx:
            ex = tx.one("SELECT * FROM request_runs WHERE request_key=?", request_key)
            if ex:
                return run_view(ex)
            row: dict[str, Any] = {"id": d.ids.new("run"), "request_key": request_key, "status": "queued", "created_at": now, "updated_at": now,
                                   "posting_session_id": posting_session_id, "threshold": get_threshold(tx)}
            if source_run_id:  # 결과에서 고른 모으기: 원 실행 결과 전체의 스냅샷이 후보
                src = tx.one("SELECT * FROM request_runs WHERE id=?", source_run_id)
                if not src or src["status"] != "succeeded" or src["intent"] not in ("find", "match"):
                    raise Invalid("모을 수 있는 결과가 없어요")
                res = loads(src["result"], {})
                sc = loads(src["conditions"], {})
                if src["intent"] == "match":
                    why = self._stale_match(tx, src)
                    if why:
                        raise Conflict(why, status="stale")
                    snap, own = res.get("recommended_snapshot", []), True
                else:
                    if collect_mode not in ("all", "own"):
                        raise Invalid("‘전부’ 또는 ‘내 작업만’을 골라 주세요")
                    snap, own = res.get("result_snapshot", []), collect_mode == "own"
                intent = RequestIntent("collect", sc.get("query", ""), sc.get("topic"), "own" if own else "all", sc.get("role_focus"), sc.get("data_scope") or {},
                                       target_roll_id, target_roll_name)
                row.update({"intent": "collect", "conditions": intent.to_dict(), "source_run_id": source_run_id, "candidate_snapshot": snap,
                            "text": f"{'추천' if src['intent'] == 'match' else '검색 결과'} {len(snap)}개 모으기", "posting_session_id": src["posting_session_id"],
                            "threshold": src["threshold"]})
            elif saved_request_id:  # 저장 버튼: 클릭한 화면의 revision·공고를 고정, 다시 해석하지 않음
                sr = tx.one("SELECT * FROM saved_requests WHERE id=? AND deleted=0", saved_request_id)
                if not sr:
                    raise NotInScope("저장한 요청을 찾지 못했어요")
                rev = saved_request_revision or sr["current_revision"]
                rr = tx.one("SELECT * FROM saved_request_revisions WHERE saved_request_id=? AND revision=?", saved_request_id, rev)
                if not rr:
                    raise NotInScope("저장한 요청의 해당 버전을 찾지 못했어요")
                cond = loads(rr["conditions"], {})
                if cond.get("intent") == "collect" and not cond.get("target_roll_id"):
                    cond["target_roll_id"] = sr["bound_roll_id"] or rr["default_roll_id"]
                row.update({"text": rr["text"], "intent": cond.get("intent"), "conditions": cond, "saved_request_id": saved_request_id, "saved_request_revision": rev})
            elif conditions:  # 화면의 명시적 버튼(예: 공고 화면의 ‘추천 모으기…’): 문장 해석 없이 조건 그대로
                intent = RequestIntent.from_dict(conditions).validate()
                if intent.intent == "collect":
                    raise Invalid("모으기는 문장 요청이나 결과에서 시작해 주세요")
                row.update({"text": (text or "").strip() or intent.intent, "intent": intent.intent, "conditions": intent.to_dict()})
            else:
                if not (text or "").strip():
                    raise Invalid("요청 문장을 입력해 주세요")
                row["text"] = text.strip()
                if mode == "plan":  # ‘AI에게 요청’: 모델이 단계 계획을 만들고 서버가 기존 기능을 이어 실행(agent.application)
                    row.update({"intent": "plan", "conditions": {"intent": "plan"}, "ai_provider": prov, "ai_model": model})
                else:  # 자연어 검색 해석도 만들 때 방식·모델을 고정(처리 전에 설정을 바꿔도 섞이지 않게)
                    row.update({"ai_provider": prov, "ai_model": model})
            tx.insert("request_runs", row)
            return run_view(tx.one("SELECT * FROM request_runs WHERE id=?", row["id"]))

    def get(self, run_id: str) -> dict[str, Any]:
        with self.d.db.read() as tx:
            r = tx.one("SELECT * FROM request_runs WHERE id=?", run_id)
            if not r:
                raise NotInScope("요청 실행을 찾지 못했어요")
            v = run_view(r)
            if r["status"] == "queued" and _needs_ai(r):
                from inkwell.ai_routing import waiting_reason
                why = waiting_reason(self.d, r["ai_provider"])  # 지금 모드·기록된 방식 기준(ChatGPT인데 ‘로컬 AI 대기’로 보이지 않게)
                if why:
                    v["waiting"] = why
            return v

    # ───────────────────────── 워커: 임대·실행 ─────────────────────────
    def lease(self, ai_ready: bool, paused: bool = False) -> str | None:
        d = self.d
        now = d.now_dt()
        with d.db.uow() as tx:
            for r in tx.q("SELECT * FROM request_runs WHERE (status='queued') OR (status='running' AND (lease_until IS NULL OR lease_until < ?)) ORDER BY created_at", now.isoformat()):
                if r["status"] == "queued" and _needs_ai(r) and (paused or (not ai_ready and r["ai_provider"] != "chatgpt")):
                    continue  # 문장 해석이 필요한 실행은 모델이 준비될 때까지 queued
                n = tx.x("UPDATE request_runs SET status='running', lease_until=?, updated_at=? WHERE id=? AND status=? AND cancel_requested=0",
                         (now + timedelta(seconds=d.settings.lease_seconds)).isoformat(), now.isoformat(), r["id"], r["status"])
                if n:
                    return r["id"]
                if r["status"] == "running" and r["cancel_requested"]:
                    tx.x("UPDATE request_runs SET status='cancelled', updated_at=? WHERE id=?", now.isoformat(), r["id"])
        return None

    def process(self, run_id: str, before_commit: Any = None) -> dict[str, Any]:
        """실행 하나를 끝까지(또는 needs_input까지). before_commit은 동시성 시험용 장벽."""
        d = self.d
        with d.db.read() as tx:
            r = tx.one("SELECT * FROM request_runs WHERE id=?", run_id)
        try:
            cond = loads(r["conditions"])
            if r["intent"] == "plan":
                return self._plan(run_id, r, cond or {"intent": "plan"})
            if cond is None or r["intent"] is None:
                cond = self._interpret(r)
                if cond is None:
                    return self.get(run_id)
            intent = RequestIntent.from_dict(cond).validate()
            if intent.intent == "find":
                return self._finish(run_id, self._find(intent))
            if intent.intent == "match":
                return self._match(run_id, r, intent)
            return self._collect(run_id, r, intent, before_commit)
        except Invalid as e:
            return self._fail(run_id, e.message)

    def _interpret(self, r: dict[str, Any]) -> dict[str, Any] | None:
        d = self.d
        with d.db.read() as tx:
            topics = [x["name"] for x in tx.q("SELECT name FROM rolls WHERE kind='topic' AND deleted_at IS NULL")]
            rolls = [x["name"] for x in tx.q("SELECT name FROM rolls WHERE kind='purpose' AND deleted_at IS NULL")]
        try:
            from inkwell.ai_routing import ai_for
            ai = ai_for(d, r["ai_provider"], r["ai_model"]) if r["ai_provider"] else d.ai  # 만들 때 고정한 방식
            raw = ai.interpret(r["text"], topics, rolls)
        except Exception as e:
            if type(e).__name__ in ("UserPaused",):
                with d.db.uow() as tx:
                    tx.x("UPDATE request_runs SET status='queued', lease_until=NULL WHERE id=? AND status='running' AND cancel_requested=0", r["id"])
                return None
            if type(e).__name__ == "ModeSwitched":
                with d.db.uow() as tx:
                    tx.x("UPDATE request_runs SET ai_error=? WHERE id=?", dumps({"kind": "mode_switched", "message": str(e), "retryable": True}), r["id"])
                self._fail(r["id"], str(e))
                return None
            if type(e).__name__ == "ChatGptError":  # 검색 의도 해석도 구독 모델: 원인을 남기고 멈춤(무한 재임대 없음)
                with d.db.uow() as tx:
                    tx.x("UPDATE request_runs SET ai_error=? WHERE id=?", dumps(e.to_dict()), r["id"])  # type: ignore[attr-defined]
                self._fail(r["id"], e.message)  # type: ignore[attr-defined]
                return None
            if type(e).__name__ == "AiUnavailable":
                with d.db.uow() as tx:  # 대기 상태로 되돌림(재개 때 다시 해석)
                    tx.x("UPDATE request_runs SET status='queued', lease_until=NULL WHERE id=? AND status='running' AND cancel_requested=0", r["id"])
                    tx.x("UPDATE request_runs SET status='cancelled' WHERE id=? AND status='running' AND cancel_requested=1", r["id"])
                return None
            raise
        if raw["intent"] == "unsupported":
            self._fail(r["id"], "찾기·모으기·공고 맞춤만 할 수 있어요")
            return None
        scope = dict(raw["data_scope"])
        with d.db.read() as tx:  # 통 이름 범위는 ID로 고정(이후 이름이 바뀌어도 같은 통)
            if scope.get("roll_name"):
                rr = tx.q("SELECT id FROM rolls WHERE norm_name=? AND deleted_at IS NULL", normalize_name(scope["roll_name"]))
                if len(rr) == 1:
                    scope["roll_id"] = rr[0]["id"]
        cond = {**raw, "data_scope": scope}
        with d.db.uow() as tx:
            tx.x("UPDATE request_runs SET intent=?, conditions=?, updated_at=? WHERE id=?", raw["intent"], dumps(cond), d.now(), r["id"])
        return cond

    # ───────────────────────── plan(‘AI에게 요청’) ─────────────────────────
    def _plan(self, run_id: str, r: dict[str, Any], cond: dict[str, Any]) -> dict[str, Any]:
        from inkwell.agent.application import PlanRunner
        d = self.d
        runner = PlanRunner(d, self)
        if not cond.get("steps"):
            from inkwell.ai_routing import ai_for, is_cloud_error
            cloud = r["ai_provider"] == "chatgpt"
            try:
                ai = ai_for(d, r["ai_provider"], r["ai_model"])  # 시작할 때 기록한 방식
                raw = ai.plan(r["text"], runner.cloud_context(run_id, r["text"]) if cloud else runner.context(run_id))
            except Exception as e:
                if type(e).__name__ in ("AiUnavailable", "UserPaused"):
                    with d.db.uow() as tx:
                        tx.x("UPDATE request_runs SET status='queued', lease_until=NULL WHERE id=? AND status='running' AND cancel_requested=0", run_id)
                    return self.get(run_id)
                if is_cloud_error(e) or type(e).__name__ == "ModeSwitched":  # 자료를 바꾸기 전 단계에서 멈춤(실행된 단계 없음). 자동 재시도 없음
                    err = e.to_dict() if is_cloud_error(e) else {"kind": "mode_switched", "message": str(e), "retryable": True}
                    with d.db.uow() as tx:
                        tx.x("UPDATE request_runs SET ai_error=? WHERE id=?", dumps(err), run_id)
                    return self._fail(run_id, err["message"])
                return self._fail(run_id, f"요청을 해석하지 못했어요({type(e).__name__}) · 조금 다르게 말해 주세요")
            with d.db.read() as tx:  # 응답이 늦게 와도 그 사이 취소·종료된 실행은 되살리지 않는다
                cur = tx.one("SELECT status, cancel_requested FROM request_runs WHERE id=?", run_id)
            if cur["status"] != "running" or cur["cancel_requested"]:
                return self._fail(run_id, "취소됐어요")
            if not raw["steps"]:
                return self._fail(run_id, "어떤 자료로 무엇을 할지 알아듣지 못했어요 · 대상(예: 학교 축제 폴더)과 원하는 결과(찾기·담기·비교)를 함께 말해 주세요")
            cond = {"intent": "plan", **raw}
            with d.db.uow() as tx:
                tx.x("UPDATE request_runs SET conditions=?, updated_at=? WHERE id=?", dumps(cond), d.now(), run_id)
        status, result, needs = runner.run(run_id, r, cond)
        if status == "failed":
            return self._fail(run_id, "실행할 단계가 없어요")
        return self._finish(run_id, result, status, needs)

    def retry(self, run_id: str, provider: str | None = None) -> dict[str, Any]:
        """계획 단계에서 실패한 ‘AI에게 요청’을 같은 실행으로 다시(같은 request_key·같은 실행 ID라 중복 변경 없음).
        provider: None = 같은 방식(‘다시 시도’), 'local' = 사용자가 고른 ‘로컬 AI로 실행’."""
        from inkwell.ai_routing import choose_retry
        with self.d.db.read() as tx:
            r = tx.one("SELECT * FROM request_runs WHERE id=?", run_id)
        if not r:
            raise NotInScope("요청 실행을 찾지 못했어요")
        if r["status"] != "failed" or r["intent"] not in ("plan", None) or (loads(r["conditions"], {}) or {}).get("steps") or r["undo"]:
            raise Invalid("자료를 바꾸기 전에 멈춘 요청만 다시 시도할 수 있어요")
        prov, model = choose_retry(self.d, provider, r["ai_provider"])
        with self.d.db.uow() as tx:
            tx.x("UPDATE request_runs SET status='queued', error=NULL, ai_error=NULL, ai_provider=?, ai_model=?, lease_until=NULL, updated_at=? WHERE id=? AND status='failed'",
                 prov, model, self.d.now(), run_id)
        return self.get(run_id)

    def _fail(self, run_id: str, msg: str) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            tx.x("UPDATE request_runs SET status=CASE WHEN cancel_requested=1 THEN 'cancelled' ELSE 'failed' END, error=?, lease_until=NULL, updated_at=? WHERE id=? AND status IN ('running','queued')", msg, self.d.now(), run_id)
        return self.get(run_id)

    def _finish(self, run_id: str, result: dict[str, Any], status: str = "succeeded", needs: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            r = tx.one("SELECT * FROM request_runs WHERE id=?", run_id)
            if r["status"] != "running":
                return run_view(r)
            if r["cancel_requested"]:
                tx.x("UPDATE request_runs SET status='cancelled', lease_until=NULL, updated_at=? WHERE id=?", self.d.now(), run_id)
            else:
                tx.x("UPDATE request_runs SET status=?, result=?, needs=?, lease_until=NULL, updated_at=? WHERE id=?", status, dumps(result) if result is not None else None,
                     dumps(needs) if needs else None, self.d.now(), run_id)
        return self.get(run_id)

    # ───────────────────────── find ─────────────────────────
    def _scope_filter(self, intent: RequestIntent) -> tuple[str | None, list[dict[str, Any]]]:
        """data_scope → 검색 조건. 상대 기간은 실행 시작 시각으로 다시 계산한다(§9.7)."""
        s = intent.data_scope or {}
        conds: list[dict[str, Any]] = []
        if s.get("period"):
            p = resolve_period(s["period"], self.d.now_dt(), ZoneInfo(self.d.settings.timezone), s.get("period_basis", "captured"))
            if p:
                conds.append({"kind": "period", "value": p.to_dict(), "label": f"{'저장' if p.basis == 'captured' else '발행'} {s['period']} ({p.label})", "relaxable": False})
        if s.get("type"):
            conds.append({"kind": "type", "value": s["type"], "label": f"유형 {s['type']}", "relaxable": False})
        if s.get("channel"):
            conds.append({"kind": "channel", "value": s["channel"], "label": f"채널 {s['channel']}", "relaxable": False})
        return s.get("roll_id"), conds

    def _find(self, intent: RequestIntent) -> dict[str, Any]:
        roll, scope_conds = self._scope_filter(intent)
        q = " ".join(x for x in [intent.query or intent.topic or ""] if x)
        if intent.filters is not None:  # 화면의 조건 칩 그대로 → 목록과 같은 검색(서버가 칩을 다시 검증)
            res = self.search.execute(q, intent.filters + scope_conds, roll, limit=None)
        elif scope_conds:
            from inkwell.search.domain import parse_query
            from inkwell.search.application import chip

            parsed = [chip(c) for c in parse_query(q, self.d.now_dt(), ZoneInfo(self.d.settings.timezone)).conditions]
            res = self.search.execute(q, parsed + scope_conds, roll, limit=None)
        else:
            res = self.search.execute(q, None, roll, limit=None)
        snap = [{"document_id": h["document_id"], "version_id": h["current_version_id"]} for h in res["hits"]]
        with self.d.db.read() as tx:
            own = 0
            for s in snap:
                v = judge_ownership(load_profile(tx, s["version_id"]), load_participation(tx, s["version_id"]))
                own += v.verdict == "own"
        res["hits"] = res["hits"][:20]
        res["result_snapshot"] = snap
        res["collect_preview"] = {"all": len(snap), "own": own}
        return res

    # ───────────────────────── match ─────────────────────────
    def _stale_match(self, tx: Any, src: dict[str, Any]) -> str | None:
        """추천 결과가 지금 기준과 같은가: 기준점·공고 요건이 바뀌었거나 공고가 닫혔으면 예전 카드로 모을 수 없다."""
        if src["threshold"] != get_threshold(tx):
            return "기준점이 바뀌어 이 추천 결과는 더 이상 쓸 수 없어요 · 새 결과에서 다시 모아 주세요"
        sig = (loads(src["result"], {}) or {}).get("req_sig")
        if sig and sig != self._req_sig(src["posting_session_id"]):
            return "공고 요건이 바뀌어 이 추천 결과는 더 이상 쓸 수 없어요 · 새 결과에서 다시 모아 주세요"
        return None

    def _req_sig(self, sid: str | None) -> str | None:
        import hashlib
        if not sid:
            return None
        with self.d.tempdb.read() as ttx:
            s = ttx.one("SELECT requirements, closed FROM posting_sessions WHERE id=?", sid)
        if not s or s["closed"]:
            return "closed"
        return hashlib.sha256((s["requirements"] or "").encode()).hexdigest()[:16]

    def _match(self, run_id: str, r: dict[str, Any], intent: RequestIntent) -> dict[str, Any]:
        sid = r["posting_session_id"]
        try:
            if not sid:
                raise Expired("열린 공고가 없어요")
            res = self.postings.get(sid, limit=10 ** 6, role_focus=intent.role_focus, threshold=r["threshold"])
        except Expired:
            # 서버는 ‘지금 열린 공고’를 스스로 찾지 않는다 → 공고 선택 또는 붙여넣기
            with self.d.db.read() as tx:
                saved = [{"id": f"posting_doc:{x['id']}", "label": display_title(x)} for x in tx.q(
                    "SELECT d.* FROM documents d JOIN captures c ON c.document_id=d.id WHERE c.item_key='posting' AND d.visibility='active' GROUP BY d.id")]
            return self._finish(run_id, None, "needs_input", {"kind": "posting_required", "message": "이 요청은 공고가 필요해요. 저장한 공고를 고르거나 본문을 붙여 넣어 주세요",
                                                              "options": saved + [{"id": "paste", "label": "본문 붙여 넣기"}, {"id": "cancel", "label": "취소"}]})
        if res["status"] == "processing":
            with self.d.db.uow() as tx:  # 공고 분석이 끝나지 않았으면 잠시 뒤 다시
                tx.x("UPDATE request_runs SET lease_until=? WHERE id=?", (self.d.now_dt() + timedelta(seconds=3)).isoformat(), run_id)
            return self.get(run_id)
        rec = [{"document_id": p["document_id"], "version_id": p["version_id"]} for p in res["picks"] if p["recommended"]]
        res["picks"] = res["picks"][:20]
        res["recommended_snapshot"] = rec
        res["posting_session_id"] = sid
        res["req_sig"] = self._req_sig(sid)  # 모으기 때 같은 결과인지 확인(기준점은 실행 행의 threshold)
        return self._finish(run_id, res)

    # ───────────────────────── collect ─────────────────────────
    def _target(self, tx: Any, r: dict[str, Any], intent: RequestIntent) -> Any:
        cond = loads(r["conditions"], {}) or {}
        if cond.get("force_new_roll"):  # 사용자가 ‘새 통 만들기’를 고름
            return TargetDecision(create_name=cond.get("target_roll_name") or short_purpose_name(intent))
        rolls = [RollRef(x["id"], x["name"], x["kind"], bool(x["deleted_at"]), tx.val("SELECT COUNT(*) FROM memberships WHERE roll_id=? AND state<>'excluded'", x["id"]), x["created_at"])
                 for x in tx.q("SELECT * FROM rolls")]
        bound = None
        if r["saved_request_id"]:
            bound = tx.val("SELECT bound_roll_id FROM saved_requests WHERE id=?", r["saved_request_id"])
        return resolve_target(intent, rolls, bound if not intent.target_roll_id else None)

    def _evaluate(self, tx: Any, r: dict[str, Any], intent: RequestIntent, target_roll: str | None) -> tuple[list[Candidate], set[str], set[str]]:
        """후보 평가. 스냅샷이 있으면 그 전체, 없으면 DocumentScan(활성 문서를 200개씩 끝까지)."""
        snap = loads(r["candidate_snapshot"])
        cands: list[Candidate] = []
        trashed = {x["id"] for x in tx.q("SELECT id FROM documents WHERE visibility<>'active'")}
        if snap is not None:
            for s in snap:
                doc = tx.one("SELECT * FROM documents WHERE id=?", s["document_id"])
                if not doc:
                    continue
                vid = s["version_id"]
                part = load_participation(tx, vid)
                verdict = judge_ownership(load_profile(tx, vid), part)
                cands.append(Candidate(doc["id"], vid, display_title(doc), True, None, verdict.verdict,
                                       Evidence(vid, Locator("field", name="참여"), verdict.quote, verdict.segment_id) if verdict.quote else None,
                                       analyzed=True, in_trash=doc["visibility"] != "active", version_changed=doc["current_version_id"] != vid,
                                       participation_revoked=bool(part and part.revoked)))
            return cands, set(), set()
        roll_scope, scope_conds = self._scope_filter(intent)
        allowed = None
        if roll_scope or scope_conds:
            allowed = set(self.search.run_ids(tx, tuple(_conds(scope_conds, self.d)), roll_scope))
        offset = 0
        own_ids, all_ids = set(), set()
        while True:
            page = tx.q("SELECT d.*, v.text_status, v.ai_status FROM documents d JOIN versions v ON v.id=d.current_version_id WHERE d.visibility='active' "
                        "AND NOT EXISTS (SELECT 1 FROM captures c WHERE c.document_id=d.id AND c.item_key='posting') ORDER BY d.id LIMIT ? OFFSET ?", SCAN_PAGE, offset)
            if not page:
                break
            offset += SCAN_PAGE
            for doc in page:
                if allowed is not None and doc["id"] not in allowed:
                    continue
                vid = doc["current_version_id"]
                prof = load_profile(tx, vid)
                analyzed = prof is not None
                topic_ok, topic_ev = True, None
                if intent.topic:
                    mems = [TopicRollMembership(x["name"], tuple(loads(x["keywords"], [])), x["state"]) for x in tx.q(
                        "SELECT r.name, r.keywords, m.state FROM memberships m JOIN rolls r ON r.id=m.roll_id WHERE m.document_id=? AND r.kind='topic' AND r.deleted_at IS NULL", doc["id"])]
                    segs = [SegmentText(s["id"], vid, s["raw_text"], Locator.from_dict(loads(s["locator"]))) for s in tx.q(
                        "SELECT id, raw_text, locator FROM segments WHERE version_id=? AND generation=(SELECT index_generation FROM versions WHERE id=?) ORDER BY ordinal", vid, vid)]
                    topic_ok, topic_ev, _ = match_topic(intent.topic, [], mems, segs)
                elif intent.query:
                    topic_ok = doc["id"] in set(self.search.run_ids(tx, tuple(_conds([{"kind": "text", "value": t, "label": t} for t in intent.query.split()], self.d))))
                part = load_participation(tx, vid)
                verdict = judge_ownership(prof, part)
                own_ev = None
                if verdict.segment_id or verdict.quote:
                    s = tx.one("SELECT locator, raw_text FROM segments WHERE id=?", verdict.segment_id) if verdict.segment_id else None
                    own_ev = Evidence(vid, Locator.from_dict(loads(s["locator"])) if s else Locator("field", name="내 참여 메모"), (s or {}).get("raw_text", verdict.quote)[:160], verdict.segment_id)
                if intent.ownership == "all":
                    analyzed = doc["text_status"] not in ("queued", "running")  # 참여 판정이 필요 없으면 본문 추출만 끝나면 된다
                cands.append(Candidate(doc["id"], vid, display_title(doc), topic_ok, topic_ev, verdict.verdict, own_ev, analyzed=analyzed, in_trash=doc["id"] in trashed))
                if topic_ok and analyzed:
                    all_ids.add(doc["id"])
                    if verdict.verdict == "own":
                        own_ids.add(doc["id"])
        return cands, own_ids, all_ids

    def _collect(self, run_id: str, r: dict[str, Any], intent: RequestIntent, before_commit: Any) -> dict[str, Any]:
        d = self.d
        with d.db.read() as tx:
            dec = self._target(tx, r, intent)
            if dec.choice:
                return self._finish(run_id, None, "needs_input", dec.choice)
            cands, own_ids, all_ids = self._evaluate(tx, r, intent, dec.roll_id)
        if loads(r["candidate_snapshot"]) is None and scope_question_needed(own_ids, all_ids, intent.ownership):
            # 답하기 전에는 통도 소속도 만들지 않는다
            return self._finish(run_id, None, "needs_input", {"kind": "scope", "message": "어디까지 모을까요?",
                                                              "options": [{"id": "own", "label": f"내 작업물만 · {len(own_ids)}개"}, {"id": "all", "label": f"참고 자료도 포함 · {len(all_ids)}개"}, {"id": "cancel", "label": "취소"}]})
        if before_commit:
            before_commit()
        return self._commit(run_id, intent, dec, require_own=intent.ownership == "own" or (loads(r["candidate_snapshot"]) is not None and intent.ownership == "own"))

    def _commit(self, run_id: str, intent: RequestIntent, dec: Any, require_own: bool) -> dict[str, Any]:
        d = self.d
        now = d.now()
        with d.db.uow() as tx:  # BEGIN IMMEDIATE = 실행 행 잠금(취소 API와 직렬화)
            r = tx.one("SELECT * FROM request_runs WHERE id=?", run_id)
            if r["status"] != "running":
                return run_view(r)
            if r["cancel_requested"]:
                tx.x("UPDATE request_runs SET status='cancelled', lease_until=NULL, updated_at=? WHERE id=?", now, run_id)
                return run_view(tx.one("SELECT * FROM request_runs WHERE id=?", run_id))
            intent = RequestIntent.from_dict(loads(r["conditions"], {}))
            if r["source_run_id"]:  # 확정 직전: 원 추천 결과가 아직 현재 기준(기준점·요건)과 같은지
                src = tx.one("SELECT * FROM request_runs WHERE id=?", r["source_run_id"])
                why = self._stale_match(tx, src) if src and src["intent"] == "match" else None
                if why:
                    tx.x("UPDATE request_runs SET status='failed', error=?, lease_until=NULL, updated_at=? WHERE id=?", why, now, run_id)
                    return run_view(tx.one("SELECT * FROM request_runs WHERE id=?", run_id))
            roll_id = dec.roll_id
            if roll_id and not tx.val("SELECT 1 FROM rolls WHERE id=? AND deleted_at IS NULL", roll_id):
                dec2 = self._target(tx, r, intent)
                if dec2.choice:
                    tx.x("UPDATE request_runs SET status='needs_input', needs=?, lease_until=NULL, updated_at=? WHERE id=?", dumps(dec2.choice), now, run_id)
                    return run_view(tx.one("SELECT * FROM request_runs WHERE id=?", run_id))
            # 커밋 직전 재평가: 휴지통·이 통에서 뺀 자료·버전 변경·참여 확인 철회
            cands, _, _ = self._evaluate(tx, r, intent, roll_id)
            states = {x["document_id"]: x["state"] for x in tx.q("SELECT document_id, state FROM memberships WHERE roll_id=?", roll_id)} if roll_id else {}
            plan = plan_collect(cands, require_own, states)
            created = None
            if plan.add and not roll_id:
                roll_id = created = d.ids.new("roll")
                tx.insert("rolls", {"id": roll_id, "name": dec.create_name, "norm_name": normalize_name(dec.create_name), "kind": "purpose", "reason": f"요청 ‘{r['text'][:60]}’로 모았어요",
                                    "created_at": now, "created_by_run_id": run_id})
            added = []
            for c in plan.add:
                mid = d.ids.new("mem")
                reason = {"topic": c.topic_evidence.to_dict() if c.topic_evidence else None, "ownership": c.ownership_evidence.to_dict() if c.ownership_evidence else None, "run_id": run_id}
                tx.insert("memberships", {"id": mid, "roll_id": roll_id, "document_id": c.document_id, "state": "auto", "origin": "request", "origin_run_id": run_id,
                                          "reason": reason, "created_at": now, "updated_at": now})
                tx.insert("run_changes", {"run_id": run_id, "membership_id": mid, "roll_id": roll_id, "document_id": c.document_id, "created_revision": 1})
                added.append({"document_id": c.document_id, "version_id": c.version_id, "title": c.title, **reason})
            if r["saved_request_id"] and roll_id:  # A′: 첫 추가 실행이 만든 통을 버튼에 묶는다
                tx.x("UPDATE saved_requests SET bound_roll_id=? WHERE id=? AND bound_roll_id IS NULL", roll_id, r["saved_request_id"])
            by_reason: dict[str, list[dict[str, str]]] = {}
            for c, why in plan.excluded:
                by_reason.setdefault(why, []).append({"document_id": c.document_id, "title": c.title})
            name = tx.val("SELECT name FROM rolls WHERE id=?", roll_id) if roll_id else dec.create_name
            result = {"roll_id": roll_id, "roll_name": name, "roll_created": bool(created), "added_count": len(plan.add), "existing_count": len(plan.already),
                      "excluded_count": len(plan.excluded), "unprocessed_count": len(plan.unprocessed), "n": plan.n, "added": added,
                      "existing": [{"document_id": c.document_id, "title": c.title} for c in plan.already],
                      "excluded": [{"reason": k, "label": EXCLUDE_LABELS[k], "count": len(v), "documents": v} for k, v in by_reason.items()],
                      "unprocessed": [{"document_id": c.document_id, "title": c.title} for c in plan.unprocessed],
                      "message": None if plan.add else "새로 추가할 자료가 없어요"}
            tx.x("UPDATE request_runs SET status='succeeded', target_roll_id=?, created_roll_id=?, result=?, lease_until=NULL, updated_at=? WHERE id=?",
                 roll_id, created, dumps(result), now, run_id)
            return run_view(tx.one("SELECT * FROM request_runs WHERE id=?", run_id))

    # ───────────────────────── 선택·취소·되돌리기 ─────────────────────────
    def resolve(self, run_id: str, choice: str, value: str | None = None) -> dict[str, Any]:
        d = self.d
        with d.db.uow() as tx:
            r = tx.one("SELECT * FROM request_runs WHERE id=?", run_id)
            if not r:
                raise NotInScope("요청 실행을 찾지 못했어요")
            if r["status"] != "needs_input":
                raise Conflict("선택을 기다리는 실행이 아니에요", status=r["status"])
            cond = loads(r["conditions"], {})
            needs = loads(r["needs"], {})
            if choice == "cancel" or choice == "open_posting":
                tx.x("UPDATE request_runs SET status='cancelled', updated_at=? WHERE id=?", d.now(), run_id)
                return run_view(tx.one("SELECT * FROM request_runs WHERE id=?", run_id))
            if r["intent"] == "plan":  # 고른 답을 조건에 남기고 처음 단계부터 다시(바꾸는 단계는 아직 실행 전)
                i = needs.get("step", 0)
                picks = cond.setdefault("picks", {})
                if choice.startswith("pick:"):
                    picks[str(i)] = "all" if choice == "pick:all" else [choice[5:]]
                elif choice.startswith("roll:"):
                    picks[f"roll{i}"] = choice[5:]
                elif choice == "name" and (value or "").strip():
                    key = "roll" if needs.get("kind") == "roll_name" else "name"
                    cond["steps"][i][key] = value.strip()[:40]
                elif choice != "retry":
                    raise Invalid("알 수 없는 선택이에요")
                tx.x("UPDATE request_runs SET status='running', conditions=?, needs=NULL, lease_until=NULL, updated_at=? WHERE id=?", dumps(cond), d.now(), run_id)
                return run_view(tx.one("SELECT * FROM request_runs WHERE id=?", run_id))
            upd: dict[str, Any] = {}
            if needs.get("kind") == "scope":
                if choice not in ("own", "all"):
                    raise Invalid("‘내 작업물만’ 또는 ‘참고 자료도 포함’을 골라 주세요")
                cond["ownership"] = choice
            elif needs.get("kind", "").startswith("target"):
                if choice.startswith("use:"):
                    cond["target_roll_id"] = choice[4:]
                    if value == "remember" and r["saved_request_id"]:
                        tx.x("UPDATE saved_requests SET bound_roll_id=? WHERE id=?", choice[4:], r["saved_request_id"])
                elif choice in ("create", "rename"):
                    cond["target_roll_id"] = None
                    cond["target_roll_name"] = (value or cond.get("target_roll_name") or "모은 자료") + ("" if choice == "rename" else "")
                    if needs["kind"] in ("target_ambiguous", "target_is_topic", "target_deleted"):
                        upd["force_create"] = True
                elif choice == "results_only":
                    cond["intent"] = "find"
                else:
                    raise Invalid("알 수 없는 선택이에요")
            elif needs.get("kind") == "posting_required":
                if choice.startswith("posting:"):
                    upd["posting_session_id"] = choice[8:]
                else:
                    raise Invalid("공고를 골라 주세요")
            if upd.get("force_create"):
                cond["force_new_roll"] = True
            tx.x("UPDATE request_runs SET status='running', conditions=?, posting_session_id=COALESCE(?, posting_session_id), needs=NULL, lease_until=NULL, updated_at=? WHERE id=?",
                 dumps(cond), upd.get("posting_session_id"), d.now(), run_id)
            return run_view(tx.one("SELECT * FROM request_runs WHERE id=?", run_id))

    def cancel(self, run_id: str) -> dict[str, Any]:
        with self.d.db.uow() as tx:  # 같은 실행 행을 잠근다
            r = tx.one("SELECT * FROM request_runs WHERE id=?", run_id)
            if not r:
                raise NotInScope("요청 실행을 찾지 못했어요")
            status, flag = cancel_outcome(r["status"])  # succeeded면 409 ‘이미 끝났어요 · 되돌리기’
            tx.x("UPDATE request_runs SET status=?, cancel_requested=?, updated_at=? WHERE id=?", status, int(flag or r["cancel_requested"]), self.d.now(), run_id)
            return run_view(tx.one("SELECT * FROM request_runs WHERE id=?", run_id))

    def undo(self, run_id: str) -> dict[str, Any]:
        d = self.d
        with d.db.uow() as tx:
            r = tx.one("SELECT * FROM request_runs WHERE id=?", run_id)
            if not r:
                raise NotInScope("요청 실행을 찾지 못했어요")
            if r["intent"] not in ("collect", "plan") or r["status"] != "succeeded":
                raise Conflict("완료된 모으기만 되돌릴 수 있어요")
            if r["intent"] == "plan" and not (loads(r["result"], {}) or {}).get("changed"):
                raise Conflict("자료실을 바꾸지 않은 요청이라 되돌릴 것이 없어요")
            prev = loads(r["undo"])
            changes = [RunChange(c["membership_id"], c["roll_id"], c["document_id"], c["created_revision"]) for c in tx.q("SELECT * FROM run_changes WHERE run_id=?", run_id)]
            cur = {m["id"]: CurrentMembership(m["id"], m["state"], m["origin"], m["origin_run_id"], m["revision"])
                   for m in tx.q(f"SELECT * FROM memberships WHERE id IN ({','.join('?' * len(changes)) or 'NULL'})", *[c.membership_id for c in changes])}
            plan = plan_undo(run_id, changes, cur)
            for mid in plan.remove:
                tx.x("DELETE FROM memberships WHERE id=?", mid)
            removed = len(plan.remove) + (prev or {}).get("removed_count", 0)
            roll_cleaned = (prev or {}).get("roll_cleaned", False)
            if r["created_roll_id"] and not roll_cleaned:
                rr = tx.one("SELECT * FROM rolls WHERE id=?", r["created_roll_id"])
                left = tx.val("SELECT COUNT(*) FROM memberships WHERE roll_id=?", r["created_roll_id"])
                if rr and not left and not rr["edited_since_create"] and not rr["user_named"]:
                    tx.x("UPDATE rolls SET deleted_at=? WHERE id=?", d.now(), r["created_roll_id"])
                    roll_cleaned = True
            u = {"removed_count": removed, "skipped_count": plan.skipped, "roll_cleaned": roll_cleaned, "at": (prev or {}).get("at") or d.now()}
            if r["intent"] == "plan":  # 휴지통으로 옮긴 자료 복원, 저장한 버튼 지우기
                ch = (loads(r["result"], {}) or {}).get("changes") or {}
                if not (prev or {}).get("plan_done"):
                    n = 0
                    for did in ch.get("trashed") or []:
                        n += tx.x("UPDATE documents SET visibility='active', trashed_at=NULL, revision=revision+1 WHERE id=? AND visibility='trash'", did)
                    if ch.get("saved"):
                        tx.x("UPDATE saved_requests SET deleted=1 WHERE id=?", ch["saved"]["id"])
                    if ch.get("grouped") and tx.val("SELECT 1 FROM documents WHERE id=?", ch["grouped"]["folder_id"]):
                        from inkwell.folders.application import ungroup
                        n += ungroup(tx, d, ch["grouped"]["folder_id"])
                        u["ungrouped"] = True
                    u.update({"restored_count": n, "saved_removed": bool(ch.get("saved")), "plan_done": True})
                else:
                    u.update({k: prev[k] for k in ("restored_count", "saved_removed", "plan_done", "ungrouped") if k in prev})
            tx.x("UPDATE request_runs SET undo=?, updated_at=? WHERE id=?", dumps(u), d.now(), run_id)
            return u


def _needs_ai(r: dict[str, Any]) -> bool:
    """문장 해석(모델)이 필요한 실행인가: 예전 요청은 intent가 비어 있을 때, ‘AI에게 요청’은 단계가 아직 없을 때."""
    if r["intent"] is None:
        return True
    return r["intent"] == "plan" and not (loads(r["conditions"], {}) or {}).get("steps")


def _conds(raw: list[dict[str, Any]], d: Deps) -> list[Any]:
    from inkwell.search.application import conditions_from_client

    return list(conditions_from_client(raw, d.now_dt(), ZoneInfo(d.settings.timezone)))


class SavedRequests:
    """저장한 요청: 바꿀 수 없는 revision 행. 결과·공고·점수는 저장하지 않는다."""

    def __init__(self, deps: Deps) -> None:
        self.d = deps

    def _view(self, tx: Any, sr: dict[str, Any]) -> dict[str, Any]:
        rr = tx.one("SELECT * FROM saved_request_revisions WHERE saved_request_id=? AND revision=?", sr["id"], sr["current_revision"])
        bound = tx.one("SELECT id, name, deleted_at FROM rolls WHERE id=?", sr["bound_roll_id"]) if sr["bound_roll_id"] else None
        return {"id": sr["id"], "revision": sr["current_revision"], "name": rr["name"], "text": rr["text"], "conditions": loads(rr["conditions"], {}),
                "default_roll_id": rr["default_roll_id"], "needs_posting": bool(rr["needs_posting"]), "bound_roll": bound, "created_at": sr["created_at"]}

    def list(self) -> list[dict[str, Any]]:
        with self.d.db.read() as tx:
            return [self._view(tx, s) for s in tx.q("SELECT * FROM saved_requests WHERE deleted=0 ORDER BY created_at")]

    def create(self, run_id: str, name: str) -> dict[str, Any]:
        if not name.strip():
            raise Invalid("버튼 이름을 정해 주세요")
        d = self.d
        with d.db.uow() as tx:
            r = tx.one("SELECT * FROM request_runs WHERE id=?", run_id)
            if not r or not r["conditions"]:
                raise Invalid("의미가 확정된 실행만 저장할 수 있어요")
            cond = {k: v for k, v in loads(r["conditions"], {}).items() if k in ("intent", "query", "topic", "ownership", "role_focus", "data_scope", "target_roll_id", "target_roll_name", "steps", "summary", "change")}
            if cond.get("intent") == "plan":  # 버튼은 ‘그때의 자료와 조건으로 다시 실행’: 저장·영구 삭제 단계는 빼고, 고른 폴더 답은 남기지 않는다
                cond["steps"] = [x for x in cond.get("steps") or [] if x.get("op") not in ("save", "purge")]
                if not cond["steps"]:
                    raise Invalid("다시 실행할 단계가 없는 요청은 버튼으로 저장할 수 없어요")
            sid = d.ids.new("sreq")
            tx.insert("saved_requests", {"id": sid, "current_revision": 1, "bound_roll_id": r["target_roll_id"] if cond.get("intent") == "collect" else None, "created_at": d.now()})
            tx.insert("saved_request_revisions", {"saved_request_id": sid, "revision": 1, "name": name.strip(), "text": r["text"] or "", "conditions": cond,
                                                  "default_roll_id": cond.get("target_roll_id"), "needs_posting": int(cond.get("intent") == "match" or any(x.get("op") == "match" for x in cond.get("steps") or [])), "created_at": d.now()})
            return self._view(tx, tx.one("SELECT * FROM saved_requests WHERE id=?", sid))

    def update(self, sid: str, expected_revision: int, name: str | None = None, conditions: dict[str, Any] | None = None, default_roll_id: str | None = None) -> dict[str, Any]:
        d = self.d
        with d.db.uow() as tx:
            sr = tx.one("SELECT * FROM saved_requests WHERE id=? AND deleted=0", sid)
            if not sr:
                raise NotInScope("저장한 요청을 찾지 못했어요")
            if sr["current_revision"] != expected_revision:
                raise Conflict("다른 곳에서 먼저 고쳤어요", latest=self._view(tx, sr))
            cur = tx.one("SELECT * FROM saved_request_revisions WHERE saved_request_id=? AND revision=?", sid, sr["current_revision"])
            cond = loads(cur["conditions"], {})
            if conditions:
                RequestIntent.from_dict({**cond, **conditions}).validate()
                cond = {**cond, **conditions}
            nr = sr["current_revision"] + 1
            tx.insert("saved_request_revisions", {"saved_request_id": sid, "revision": nr, "name": (name or cur["name"]).strip(), "text": cur["text"], "conditions": cond,
                                                  "default_roll_id": default_roll_id if default_roll_id is not None else cur["default_roll_id"],
                                                  "needs_posting": int(cond.get("intent") == "match"), "created_at": d.now()})
            tx.x("UPDATE saved_requests SET current_revision=? WHERE id=?", nr, sid)
            if default_roll_id:
                tx.x("UPDATE saved_requests SET bound_roll_id=? WHERE id=?", default_roll_id, sid)
            return self._view(tx, tx.one("SELECT * FROM saved_requests WHERE id=?", sid))

    def delete(self, sid: str) -> dict[str, Any]:
        with self.d.db.uow() as tx:
            n = tx.x("UPDATE saved_requests SET deleted=1 WHERE id=? AND deleted=0", sid)
            if not n:
                raise NotInScope("저장한 요청을 찾지 못했어요")
        return {"deleted": sid}
