"""내 프로젝트에 맞는 공고(R15): 프로젝트(내 모음) 선택 → 희망 조건 저장 → 등록한 출처에서 공고 수집 → 추천·근거.

- 평가는 공고 맞춤(R12)과 같은 규칙을 쓴다: judge_ownership·counted_claims(내 담당·실제 사용만), score_posting(80·20), is_recommended(기준점 초과).
  다른 점은 근거 범위: 고른 프로젝트에 든 자료(자동·직접 담은 소속, 활성)의 ‘내 작업’ 근거만 묶어 한 번 평가한다.
  다른 프로젝트·팀원 담당·참고 자료는 점수에 들어가지 않는다.
- 추천은 점수와 별개로 지원 조건(마감·경력·희망 지역·희망 직무, 인재풀 여부)을 확인해 하나라도 맞지 않으면 빠진다(이유 표시).
- 공고 목록은 로컬 DB(rec_*)에 둔다. 공고 분석 세션(temp, 1시간 만료)과 따로이며 그 만료 규칙은 건드리지 않는다.
- 수집·평가는 워커가 실행(rec_runs). 같은 프로젝트에 대기·실행 중인 실행이 있으면 새로 만들지 않는다. 실패하면 기록하고 ‘다시 시도’.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from inkwell.posting.application import _ev, get_threshold, load_participation, load_profile
from inkwell.posting.domain import _hits, build_requirements, counted_claims, is_recommended, judge_ownership, normalize_role, score_posting, skill_key
from inkwell.posting.job_sources import (
    DICT_VER, ROLE_WORDS, RawPosting, SourceError, check_eligibility, check_sources, dict_requirements, fetch_source, is_talent_pool, posting_facts, set_work24_key,
    source_label, work24_key,
)
from inkwell.shared.app import Deps, display_title, dumps, loads
from inkwell.shared.kernel import Invalid, NeedsInput, NotInScope

AI_PER_RUN = 5  # 한 번 찾기에서 모델로 요건을 다시 읽는 공고 수(나머지는 사전 추출). ponytail: 고정 상한, 출처가 커지면 설정으로
REFRESH = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
STALE_RUN = timedelta(minutes=15)
AUTO_KEY = "jobrec_auto"  # settings: 자동 추천 켜기·공통 조건·출처(인증키는 비밀 폴더, 여기 없음)
AUTO_SYNC = timedelta(hours=6)  # 새로 ‘내 작업’이 확인된 자료·통을 프로젝트로 다시 살피는 주기
KNOWN_ROLES = [r for _, r in ROLE_WORDS]  # 공고 제목에서 읽을 수 있는 직무만 자동 희망 직무로 쓴다


# ───────────────────────── 프로젝트 근거 ─────────────────────────
def project_docs(tx: Any, roll_id: str) -> list[dict[str, Any]]:
    return tx.q("SELECT d.*, d.current_version_id AS vid FROM memberships m JOIN documents d ON d.id=m.document_id "
                "WHERE m.roll_id=? AND m.state IN ('auto','confirmed') AND d.visibility='active' AND d.current_version_id IS NOT NULL ORDER BY d.id", roll_id)


def project_evidence(tx: Any, roll_id: str) -> dict[str, Any]:
    """프로젝트 안 자료에서 점수에 쓸 기술·역할(내 작업으로 확인된 자료의 내 담당·실제 사용만)과 그 근거."""
    skills: dict[str, dict[str, Any]] = {}
    roles: dict[str, dict[str, Any]] = {}
    own, review, reference, waiting = [], [], [], []
    for d in project_docs(tx, roll_id):
        title = display_title(d)
        prof = load_profile(tx, d["vid"])
        if prof is None:
            waiting.append({"document_id": d["id"], "title": title})
            continue
        part = load_participation(tx, d["vid"])
        verdict = judge_ownership(prof, part)
        row = {"document_id": d["id"], "title": title, "version_id": d["vid"], "reason": verdict.reason}
        if verdict.verdict != "own":
            (review if verdict.verdict == "review" else reference).append(row)
            continue
        own.append(row)
        sk, rl = counted_claims(prof, verdict, part)
        for s in sk:
            skills.setdefault(skill_key(s.name), {"name": s.name, "document_id": d["id"], "title": title,
                                                   "evidence": _ev(tx, d["vid"], s.segment_id) or _ev(tx, d["vid"], verdict.segment_id, verdict.quote)})
        for r in rl:
            roles.setdefault(normalize_role(r.name), {"name": r.name, "document_id": d["id"], "title": title,
                                                      "evidence": _ev(tx, d["vid"], r.segment_id) or _ev(tx, d["vid"], verdict.segment_id, verdict.quote)})
    return {"skills": skills, "roles": roles, "own": own, "review": review, "reference": reference, "waiting": waiting}


def evaluate(req_raw: dict[str, Any], ev: dict[str, Any], facts: dict[str, Any], kind: str, cond: dict[str, Any], threshold: int, today: Any) -> dict[str, Any]:
    """공고 하나 × 프로젝트 근거. 반환: total(문자열 분수), recommended, 맞은 요건과 근거, 빠진 요건, 지원 조건."""
    checks = check_eligibility(facts, kind, cond, today)
    want = [normalize_role(r) for r in cond.get("roles") or [] if str(r).strip()]
    req = build_requirements(req_raw.get("required", []), req_raw.get("preferred", []), [r["name"] for r in req_raw.get("roles", [])])
    if want:
        if req.roles:
            ok = bool(set(want) & set(req.roles))
            checks.append({"key": "role", "ok": ok, "label": "/".join(req.roles), "detail": "희망 직무와 맞아요" if ok else f"희망 직무({', '.join(want)})가 아니에요"})
        elif req_raw.get("tech_title") is False:  # 영업·지원 등 개발 직무가 아닌 제목
            checks.append({"key": "role", "ok": False, "label": "개발 직무 아님", "detail": f"희망 직무({', '.join(want)})와 다른 직무예요"})
        else:
            checks.append({"key": "role", "ok": None, "label": "직무 미확인", "detail": "공고 제목에서 직무를 읽지 못했어요 · 원문 확인"})
    have = set(ev["skills"])

    def line_of(label: str, kind_: str) -> int | None:
        return next((x.get("line") for x in req_raw.get(kind_, []) if x["name"].lower() in label.lower()), None)

    def mine(r: Any) -> dict[str, Any] | None:
        k = next((k for k in r.options if k in have), None) or next(
            (k for k in sorted(have) if re.search(rf"(?<![0-9a-z]){re.escape(k)}(?![0-9a-z])", r.label.lower())), None)
        return ev["skills"].get(k) if k else None
    used = {**cond, "threshold": threshold}  # 이 결과를 계산한 조건(조건이 바뀌면 화면이 이전 결과로 구분)
    try:
        sc = score_posting(req, [v["name"] for v in ev["skills"].values()], [v["name"] for v in ev["roles"].values()])
    except NeedsInput:
        return {"total": "0", "recommended": False, "no_requirements": True, "checks": checks, "matched": [], "missing": [],
                "why": "공고에서 기술·역할 요건을 읽지 못해 점수를 내지 않았어요", "evaluated_for": used}
    matched, missing = [], []
    for kind_, items in (("required", req.required), ("preferred", req.preferred)):
        for r in items:
            m = mine(r) if _hits(r, have) else None
            chk = bool(next((x.get("check") for x in req_raw.get(kind_, []) if x["name"].lower() in r.label.lower()), False))
            item = {"kind": kind_, "label": r.label, "line": line_of(r.label, kind_), "mine": m, "check": chk}
            if chk and not m:  # 원문이 ‘A, 또는 사전에 없는 경험’: 점수는 못 맞춘 필수로 계산, 지원자가 대안을 직접 확인
                item["note"] = "원문에 다른 대안(사전에 없는 경험)이 함께 적혀 있어요 · 해당하면 직접 확인"
            (matched if m else missing).append(item)
    role_ev = ev["roles"].get(sc.matched_role) if sc.matched_role else None
    blocked = [c for c in checks if c["ok"] is False]
    rec = is_recommended("own" if ev["own"] else "review", sc, threshold) and not blocked
    if rec:
        why = f"기준점 {threshold} 초과 · 지원 조건에 걸리는 항목 없음"
    elif blocked and sc.total > threshold:
        why = "점수는 기준점을 넘지만 " + blocked[0]["detail"]
    elif not ev["own"]:
        why = "프로젝트에 ‘내 작업’으로 확인된 자료가 없어요"
    else:
        why = f"점수가 기준점 {threshold} 이하예요"
    return {"total": str(sc.total), "skill": str(sc.skill), "role": sc.role, "recommended": rec, "matched": matched, "missing": missing,
            "matched_role": sc.matched_role, "role_mine": role_ev, "no_skill_axis": sc.no_skill_axis, "no_role_axis": sc.no_role_axis,
            "checks": checks, "why": why, "evaluated_for": used}


def candidates(tx: Any) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """자동 추천 대상 프로젝트: 내 모음과 주제 통 중 ‘내 작업’으로 확인된 자료가 하나 이상 있는 통(통마다 따로 평가)."""
    out = []
    for r in tx.q("SELECT id, name, kind FROM rolls WHERE kind IN ('purpose','topic') AND deleted_at IS NULL ORDER BY kind DESC, created_at, id"):
        ev = project_evidence(tx, r["id"])
        if ev["own"]:
            out.append((r, ev))
    return out


def derive(ev: dict[str, Any], auto: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """프로젝트 근거로 희망 조건·출처를 만든다. 희망 직무 = 내 역할 중 공고에서 읽을 수 있는 직무, 고용24 검색어 = 그 직무와 내 기술 상위."""
    roles = [r for r in dict.fromkeys(normalize_role(v["name"]) for v in ev["roles"].values()) if r in KNOWN_ROLES]
    cond = {"roles": roles, "career_years": auto.get("career_years"), "locations": auto.get("locations") or []}
    sources = [{"kind": "greenhouse", "board": b} for b in auto.get("greenhouse") or []]
    if auto.get("work24"):
        kws = list(dict.fromkeys([*roles, *(v["name"] for v in ev["skills"].values())]))[:3]
        sources += [{"kind": "work24", "keyword": k} for k in kws] or [{"kind": "work24", "keyword": ""}]
    return cond, sources


def display(total: str, threshold: int) -> str:
    """기준점과 같아 보이는데 판정이 다르면 자릿수를 늘린다(공고 맞춤과 같은 표시 규칙)."""
    t = Fraction(total)
    for digits in (0, 1, 2, 4):
        s = f"{float(t):.{digits}f}"
        if Fraction(s) != threshold or t == threshold:
            return s
    return f"{float(t):.6f}"


def _src_key(src: dict[str, str]) -> str:
    return f"greenhouse:{src['board']}" if src["kind"] == "greenhouse" else "work24"


# ───────────────────────── 유스케이스 ─────────────────────────
class JobRecs:
    def __init__(self, deps: Deps) -> None:
        self.d = deps

    # 프로젝트·조건 ─────────────────────────
    def projects(self) -> dict[str, Any]:
        """고를 수 있는 프로젝트: 내 모음(사용자가 만든 목적별 모음). 자료 수와 내 작업 근거 요약."""
        with self.d.db.read() as tx:
            out = []
            for r in tx.q("SELECT id, name, kind FROM rolls WHERE kind IN ('purpose','topic') AND deleted_at IS NULL ORDER BY kind DESC, created_at, id"):
                ev = project_evidence(tx, r["id"])
                if r["kind"] == "topic" and not ev["own"]:
                    continue
                out.append({"roll_id": r["id"], "name": r["name"], "kind": r["kind"], "documents": len(ev["own"]) + len(ev["review"]) + len(ev["reference"]) + len(ev["waiting"]),
                            "own": len(ev["own"]), "skills": [v["name"] for v in ev["skills"].values()], "roles": [v["name"] for v in ev["roles"].values()],
                            "has_profile": bool(tx.val("SELECT 1 FROM rec_profiles WHERE roll_id=?", r["id"]))})
        return {"items": out, "work24": {"configured": work24_key() is not None, "verified": False}}

    def _roll(self, tx: Any, roll_id: str) -> dict[str, Any]:
        r = tx.one("SELECT id, name, kind FROM rolls WHERE id=? AND kind IN ('purpose','topic') AND deleted_at IS NULL", roll_id)
        if not r:
            raise NotInScope("프로젝트(내 모음·주제 통)를 찾지 못했어요")
        return r

    def save_profile(self, roll_id: str, body: dict[str, Any]) -> dict[str, Any]:
        cond_in = body.get("conditions") or {}
        years = cond_in.get("career_years")
        if years is not None and (isinstance(years, bool) or not isinstance(years, int) or not 0 <= years <= 40):
            raise Invalid("경력은 0~40 사이 정수(년)로 적어 주세요 · 신입이면 0")
        cond = {"roles": [str(x).strip()[:20] for x in cond_in.get("roles") or [] if str(x).strip()][:6], "career_years": years,
                "locations": [str(x).strip()[:30] for x in cond_in.get("locations") or [] if str(x).strip()][:6]}
        sources = check_sources(body.get("sources"))
        if any(s["kind"] == "work24" for s in sources) and not work24_key():
            raise Invalid("고용24를 쓰려면 먼저 고용24 인증키를 넣어 주세요")
        auto = body.get("auto_refresh", "off")
        if auto not in ("off", "daily", "weekly"):
            raise Invalid("자동 갱신은 off, daily, weekly 중 하나예요")
        now = self.d.now_dt()
        nxt = (now + REFRESH[auto]).isoformat() if auto != "off" else None
        with self.d.db.uow() as tx:
            self._roll(tx, roll_id)
            tx.x("INSERT INTO rec_profiles(roll_id, conditions, sources, auto_refresh, next_run_at, created_at, updated_at, origin) VALUES (?,?,?,?,?,?,?,'manual') "
                 "ON CONFLICT(roll_id) DO UPDATE SET conditions=excluded.conditions, sources=excluded.sources, auto_refresh=excluded.auto_refresh, "
                 "next_run_at=excluded.next_run_at, updated_at=excluded.updated_at, origin='manual'", roll_id, dumps(cond), dumps(sources), auto, nxt, now.isoformat(), now.isoformat())
            self._reevaluate(tx, roll_id)  # 바꾼 지역·직무·경력을 이미 받은 공고에 바로 적용(새 수집 전에도 이전 조건 결과가 섞이지 않음)
        return self.view(roll_id)

    # 실행 ─────────────────────────
    def run_now(self, roll_id: str, trigger: str = "manual") -> dict[str, Any]:
        """‘지금 공고 찾기’. 이미 대기·실행 중이면 그 실행을 돌려준다(빠른 연속 클릭에 실행이 늘지 않음)."""
        with self.d.db.uow() as tx:
            self._roll(tx, roll_id)
            if not tx.val("SELECT 1 FROM rec_profiles WHERE roll_id=?", roll_id):
                raise Invalid("먼저 희망 조건과 공고 출처를 저장해 주세요")
            cur = tx.one("SELECT * FROM rec_runs WHERE roll_id=? AND status IN ('queued','running') ORDER BY created_at DESC LIMIT 1", roll_id)
            if cur:
                return {"run_id": cur["id"], "status": cur["status"], "already": True}
            rid = self.d.ids.new("recrun")
            tx.insert("rec_runs", {"id": rid, "roll_id": roll_id, "trigger": trigger, "status": "queued", "created_at": self.d.now()})
        return {"run_id": rid, "status": "queued"}

    def retry(self, run_id: str) -> dict[str, Any]:
        with self.d.db.read() as tx:
            r = tx.one("SELECT * FROM rec_runs WHERE id=?", run_id)
        if not r:
            raise NotInScope("실행 기록을 찾지 못했어요")
        if r["status"] != "failed":
            raise Invalid("실패한 실행만 다시 시도할 수 있어요")
        return self.run_now(r["roll_id"], "retry")

    def step(self) -> bool:
        """워커 한 바퀴: 오래 멈춘 실행 정리 → 자동 갱신 예약 → 대기 실행 하나 처리. 처리했으면 True."""
        self.auto_sync()
        restale = self._refresh_stale()
        now = self.d.now_dt()
        with self.d.db.uow() as tx:
            on = self._auto(tx)["enabled"]
            tx.x("UPDATE rec_runs SET status='failed', error=?, finished_at=? WHERE status='running' AND started_at < ?",
                 "실행이 중단됐어요(워커 재시작 등) · 다시 시도해 주세요", now.isoformat(), (now - STALE_RUN).isoformat())
            due = tx.q("SELECT roll_id, auto_refresh FROM rec_profiles WHERE auto_refresh<>'off' AND next_run_at IS NOT NULL AND next_run_at <= ? "
                       "AND (origin='manual' OR ?)", now.isoformat(), int(on))  # 자동 추천이 꺼져 있으면 자동 프로젝트는 예약 실행 없음(직접 설정한 프로젝트는 그대로)
            for r in due:  # 다음 자동 갱신 시각(성공·실패와 무관하게 주기대로. 실패는 목록에 이유와 다시 시도)
                tx.x("UPDATE rec_profiles SET next_run_at=? WHERE roll_id=?", (now + REFRESH[r["auto_refresh"]]).isoformat(), r["roll_id"])
        for r in due:
            try:
                self.run_now(r["roll_id"], "auto")
            except (Invalid, NotInScope):
                pass
        with self.d.db.uow() as tx:
            r = tx.one("SELECT * FROM rec_runs WHERE status='queued' ORDER BY created_at, id LIMIT 1")
            if not r:
                return bool(due) or restale
            if not tx.x("UPDATE rec_runs SET status='running', started_at=? WHERE id=? AND status='queued'", now.isoformat(), r["id"]):
                return True
        try:
            self.process(r["id"])
        except Exception as e:  # noqa: BLE001 — 예상 못 한 오류도 실행을 ‘실패’로 남겨 다시 시도할 수 있게
            self._finish(r["id"], "failed", {}, f"공고를 처리하지 못했어요 · {type(e).__name__}")
        return True

    def process(self, run_id: str) -> str:
        d = self.d
        with d.db.read() as tx:
            run = tx.one("SELECT * FROM rec_runs WHERE id=?", run_id)
            prof = tx.one("SELECT * FROM rec_profiles WHERE roll_id=?", run["roll_id"])
        if not prof:
            return self._finish(run_id, "failed", {}, "희망 조건이 지워졌어요")
        notes, fresh, changed, errors = [], 0, 0, []
        seen: dict[str, set[str]] = {}
        for src in loads(prof["sources"], []):
            name = source_label(_src_key(src))
            try:
                items = fetch_source(d.fetcher.fetch, src)
            except SourceError as e:
                errors.append(str(e))
                continue
            except Exception as e:  # noqa: BLE001 — 형식이 다른 응답 등
                errors.append(f"{name} 응답을 읽지 못했어요 · {type(e).__name__}")
                continue
            notes.append(f"{name} 공고 {len(items)}건")
            seen.setdefault(_src_key(src), set()).update(p.external_id for p in items)
            n_new, n_changed = self._upsert(items)
            fresh += n_new
            changed += n_changed
        if not seen:
            return self._finish(run_id, "failed", {"read": 0, "notes": notes}, " / ".join(errors) or "읽은 출처가 없어요")
        with d.db.uow() as tx:  # 이번에 다시 읽은 출처에서 사라진 공고는 ‘내려감’(목록에서 빠짐, 저장한 공고는 표시만)
            for src, ids in seen.items():
                if not src.startswith("greenhouse:"):  # 검색어 결과(고용24)는 전체 목록이 아니라 빠졌다고 내려간 게 아님(마감은 지원 조건에서)
                    continue
                for row in tx.q("SELECT id, external_id FROM rec_postings WHERE source=? AND gone=0", src):
                    if row["external_id"] not in ids:
                        tx.x("UPDATE rec_postings SET gone=1 WHERE id=?", row["id"])
        read = sum(len(v) for v in seen.values())  # 이 프로젝트가 받은 공고(검색어 여러 개에 같은 공고는 한 번)
        ai_note = self._refine(run["roll_id"], seen)
        if ai_note:
            notes.append(ai_note)
        summary = self._evaluate(run["roll_id"], seen, run_id)
        summary.update({"read": read, "new": fresh, "changed": changed, "notes": notes, "source_errors": errors})
        return self._finish(run_id, "done", summary, None)

    def _finish(self, run_id: str, status: str, summary: dict[str, Any], error: str | None) -> str:
        with self.d.db.uow() as tx:
            tx.x("UPDATE rec_runs SET status=?, summary=?, error=?, finished_at=? WHERE id=?", status, dumps(summary), error, self.d.now(), run_id)
        return status

    def _upsert(self, items: list[RawPosting]) -> tuple[int, int]:
        """출처·외부 id로 한 건. 내용 지문이 같으면 마지막 확인 시각만, 바뀌면 본문·조건을 갱신(요건은 다시 추출)."""
        now, n_new, n_changed = self.d.now(), 0, 0
        with self.d.db.uow() as tx:
            for p in items:
                h = p.content_hash
                row = tx.one("SELECT id, content_hash, extraction, extracted_hash FROM rec_postings WHERE source=? AND external_id=?", p.source, p.external_id)
                if row and row["content_hash"] == h:
                    tx.x("UPDATE rec_postings SET last_seen=?, gone=0 WHERE id=?", now, row["id"])
                    if row["extraction"] == "dict" and row["extracted_hash"] != f"{h}:{DICT_VER}":  # 추출 규칙이 바뀐 뒤 처음 보는 공고
                        tx.x("UPDATE rec_postings SET requirements=?, extracted_hash=? WHERE id=?",
                             dumps(dict_requirements(p.title, p.body, p.company or "")), f"{h}:{DICT_VER}", row["id"])
                    continue
                kind = "talent_pool" if is_talent_pool(p.title, p.body) else "job"
                vals = (p.url, p.title[:200], p.company, p.location, p.body[:60000], h, kind, dumps(posting_facts(p)), dumps(dict_requirements(p.title, p.body, p.company or "")),
                        "dict", f"{h}:{DICT_VER}", p.posted_at, now)
                if row:
                    tx.x("UPDATE rec_postings SET url=?, title=?, company=?, location=?, body=?, content_hash=?, kind=?, facts=?, requirements=?, extraction=?, "
                         "extracted_hash=?, posted_at=?, last_seen=?, gone=0 WHERE id=?", *vals, row["id"])
                    n_changed += 1
                else:
                    tx.x("INSERT INTO rec_postings(url, title, company, location, body, content_hash, kind, facts, requirements, extraction, extracted_hash, "
                         "posted_at, last_seen, id, source, external_id, first_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         *vals, self.d.ids.new("jp"), p.source, p.external_id, now)
                    n_new += 1
        return n_new, n_changed

    def _refine(self, roll_id: str, seen: dict[str, set[str]]) -> str | None:
        """모델이 준비돼 있으면 프로젝트와 겹치는 공고 몇 건만 기존 공고 요건 추출(extract_posting)로 다시 읽는다(기존 AI 설정·방식 그대로)."""
        from inkwell.ai_routing import ai_for, choose, waiting_reason
        try:
            prov, model = choose(self.d, None)
        except Exception as e:  # noqa: BLE001 — ChatGPT 미연결 등: 사전 추출 그대로
            return f"모델 요건 분석 건너뜀 · {str(e)[:80]}"
        why = waiting_reason(self.d, prov)
        if why:
            return f"모델 요건 분석 대기({why}) · 사전 추출로 평가했어요"
        with self.d.db.read() as tx:
            ev = project_evidence(tx, roll_id)
            rows = [r for r in self._linked(tx, seen) if r["kind"] == "job" and r["extraction"] == "dict"]
            rows.sort(key=lambda r: (r["first_seen"], r["id"]), reverse=True)
        mine = set(ev["skills"]) | set(ev["roles"])

        def keys(r: dict[str, Any]) -> set[str]:
            req = loads(r["requirements"], {})
            return {skill_key(x["name"]) for k in ("required", "preferred", "mentioned") for x in req.get(k, [])} | {normalize_role(x["name"]) for x in req.get("roles", [])}
        pick = [r for r in rows if mine & keys(r)][:AI_PER_RUN]
        if not pick:
            return None
        try:
            ai = ai_for(self.d, prov, model)
        except Exception as e:  # noqa: BLE001
            return f"모델 요건 분석 건너뜀 · {str(e)[:80]}"
        done = 0
        for r in pick:
            try:
                raw = ai.extract_posting(f"{r['title']}\n{r['body']}"[:3500])  # 공고 텍스트만 보낸다(내 자료·점수는 로컬)
            except Exception:  # noqa: BLE001 — 한 건 실패는 사전 추출 유지
                continue
            body_lines = r["body"].splitlines()

            def line_of(evid: str) -> int | None:
                evid = (evid or "").strip()
                return next((i for i, ln in enumerate(body_lines, 1) if evid and (evid in ln or ln in evid)), None)
            req = {k: [{"name": x["name"], "evidence": x.get("evidence", ""), "line": line_of(x.get("evidence", ""))} for x in raw.get(k, [])]
                   for k in ("required", "preferred", "roles")}
            if not (req["required"] or req["preferred"] or req["roles"]):
                continue
            old = loads(r["requirements"], {})
            req["mentioned"], req["sections"], req["tech_title"] = old.get("mentioned", []), True, old.get("tech_title")
            with self.d.db.uow() as tx:  # 그 사이 본문이 바뀌었으면 쓰지 않는다
                tx.x("UPDATE rec_postings SET requirements=?, extraction=? WHERE id=? AND content_hash=?", dumps(req), f"ai:{prov}", r["id"], r["content_hash"])
            done += 1
        return f"모델로 요건을 다시 읽은 공고 {done}건" if done else None

    @staticmethod
    def _linked(tx: Any, seen: dict[str, set[str]]) -> list[dict[str, Any]]:
        """이번 실행에서 이 프로젝트의 출처·검색어가 돌려준 공고만(공고 원문 저장소는 공용, 다른 프로젝트 검색 결과는 제외)."""
        out = []
        for src, ids in seen.items():
            out += [p for p in tx.q("SELECT * FROM rec_postings WHERE source=? AND gone=0", src) if p["external_id"] in ids]
        return out

    def _evaluate(self, roll_id: str, seen: dict[str, set[str]], run_id: str) -> dict[str, Any]:
        d = self.d
        today = d.now_dt().date()
        now = d.now()
        n = {"evaluated": 0, "recommended": 0, "talent_pool": 0, "blocked": 0, "new_recommended": 0}
        with d.db.uow() as tx:
            th = get_threshold(tx)
            cond = loads(tx.val("SELECT conditions FROM rec_profiles WHERE roll_id=?", roll_id), {}) or {}
            ev = project_evidence(tx, roll_id)
            for p in self._linked(tx, seen):
                r = evaluate(loads(p["requirements"], {}), ev, loads(p["facts"], {}), p["kind"], cond, th, today)
                n["evaluated"] += 1
                n["recommended"] += int(r["recommended"])
                n["talent_pool"] += int(p["kind"] == "talent_pool")
                n["blocked"] += int(any(c["ok"] is False for c in r["checks"]))
                prev = tx.one("SELECT recommended FROM rec_results WHERE roll_id=? AND posting_id=?", roll_id, p["id"])
                newly = r["recommended"] and not (prev and prev["recommended"])
                n["new_recommended"] += int(newly)
                r["new"] = bool(newly)
                tx.x("INSERT INTO rec_results(roll_id, posting_id, total, recommended, detail, first_run, last_run, updated_at) VALUES (?,?,?,?,?,?,?,?) "
                     "ON CONFLICT(roll_id, posting_id) DO UPDATE SET total=excluded.total, recommended=excluded.recommended, detail=excluded.detail, "
                     "last_run=excluded.last_run, updated_at=excluded.updated_at", roll_id, p["id"], r["total"], int(r["recommended"]), dumps(r), run_id, run_id, now)
        n["evidence"] = {"own": len(ev["own"]), "review": len(ev["review"]), "waiting": len(ev["waiting"])}
        return n

    def _reevaluate(self, tx: Any, roll_id: str) -> int:
        """저장된 공고로 이 프로젝트 결과를 지금 조건·기준점·요건으로 다시 계산(수집 없음). 저장·숨김·처음/마지막 실행은 그대로."""
        cond = loads(tx.val("SELECT conditions FROM rec_profiles WHERE roll_id=?", roll_id), {}) or {}
        th, today, ev = get_threshold(tx), self.d.now_dt().date(), project_evidence(tx, roll_id)
        rows = tx.q("SELECT r.posting_id, r.detail, p.requirements, p.facts, p.kind FROM rec_results r JOIN rec_postings p ON p.id=r.posting_id WHERE r.roll_id=?", roll_id)
        for row in rows:
            r = evaluate(loads(row["requirements"], {}), ev, loads(row["facts"], {}), row["kind"], cond, th, today)
            r["new"] = bool(loads(row["detail"], {}).get("new")) and r["recommended"]
            tx.x("UPDATE rec_results SET total=?, recommended=?, detail=?, updated_at=? WHERE roll_id=? AND posting_id=?",
                 r["total"], int(r["recommended"]), dumps(r), self.d.now(), roll_id, row["posting_id"])
        return len(rows)

    def _refresh_stale(self) -> bool:
        """워커: 사전 추출 규칙이 바뀐 공고는 저장된 본문으로 요건을 다시 읽고, 조건·기준점·요건이 바뀐 프로젝트 결과는 다시 평가한다."""
        with self.d.db.uow() as tx:
            old = tx.q("SELECT id, title, body, company, content_hash FROM rec_postings WHERE extraction='dict' AND "
                       "(extracted_hash IS NULL OR extracted_hash <> content_hash || ':' || ?)", DICT_VER)
            for p in old:
                tx.x("UPDATE rec_postings SET requirements=?, extracted_hash=? WHERE id=?",
                     dumps(dict_requirements(p["title"], p["body"], p["company"] or "")), f"{p['content_hash']}:{DICT_VER}", p["id"])
            th, n = get_threshold(tx), 0
            for prof in tx.q("SELECT roll_id, conditions FROM rec_profiles"):
                det = tx.val("SELECT detail FROM rec_results WHERE roll_id=? LIMIT 1", prof["roll_id"])  # 다시 평가하면 모든 줄이 같은 조건이라 한 줄만 본다
                if det is None:
                    continue
                if old or loads(det, {}).get("evaluated_for") != {**(loads(prof["conditions"], {}) or {}), "threshold": th}:
                    n += self._reevaluate(tx, prof["roll_id"])
        return bool(old or n)

    # 조회·표시 ─────────────────────────
    def view(self, roll_id: str, show_hidden: bool = False) -> dict[str, Any]:
        with self.d.db.read() as tx:
            roll = self._roll(tx, roll_id)
            prof = tx.one("SELECT * FROM rec_profiles WHERE roll_id=?", roll_id)
            run = tx.one("SELECT * FROM rec_runs WHERE roll_id=? ORDER BY created_at DESC, id DESC LIMIT 1", roll_id)
            ev = project_evidence(tx, roll_id)
            th = get_threshold(tx)
            last_done = tx.val("SELECT id FROM rec_runs WHERE roll_id=? AND status='done' ORDER BY created_at DESC, id DESC LIMIT 1", roll_id)
            rows = tx.q("SELECT r.*, p.title, p.company, p.location, p.url, p.source, p.kind, p.extraction, p.gone, p.first_seen, p.posted_at "
                        "FROM rec_results r JOIN rec_postings p ON p.id=r.posting_id WHERE r.roll_id=?", roll_id)
        groups: dict[str, list[dict[str, Any]]] = {"recommended": [], "other": [], "talent_pool": [], "excluded": [], "saved": [], "hidden": [], "stale": []}
        want = {**(loads(prof["conditions"], {}) or {}), "threshold": th} if prof else None
        for r in rows:
            det = loads(r["detail"], {})
            stale = det.get("evaluated_for") != want
            item = {**det, "posting_id": r["posting_id"], "title": r["title"], "company": r["company"], "location": r["location"], "url": r["url"],
                    "source": r["source"], "source_label": source_label(r["source"]), "kind": r["kind"], "extraction": r["extraction"],
                    "score": float(Fraction(r["total"])), "score_display": display(r["total"], th), "recommended": bool(r["recommended"]) and not r["gone"] and not stale, "stale": stale,
                    "mark": r["mark"], "gone": bool(r["gone"]), "posted_at": r["posted_at"]}
            if r["mark"] == "hidden":
                groups["hidden"].append(item)
                continue
            if r["mark"] == "saved":
                groups["saved"].append(item)
            if r["gone"] or (last_done and r["last_run"] != last_done):  # 최근 성공한 찾기에서 이 프로젝트가 받지 않은 공고는 현재 목록에서 뺀다
                continue
            if stale:  # 지금 조건·기준점으로 아직 다시 평가하지 않은 결과(워커가 곧 다시 평가)
                groups["stale"].append(item)
            elif r["kind"] == "talent_pool":
                groups["talent_pool"].append(item)
            elif item["recommended"]:
                groups["recommended"].append(item)
            elif any(c["ok"] is False for c in det.get("checks", [])):
                groups["excluded"].append(item)
            else:
                groups["other"].append(item)
        for g in groups.values():
            g.sort(key=lambda x: (-x["score"], x["title"], x["posting_id"]))
        hidden = len(groups["hidden"])
        if not show_hidden:
            groups["hidden"] = []
        return {"roll_id": roll_id, "name": roll["name"], "threshold": th, "results_from": last_done,
                "profile": None if not prof else {"conditions": loads(prof["conditions"], {}), "sources": loads(prof["sources"], []),
                                                  "auto_refresh": prof["auto_refresh"], "next_run_at": prof["next_run_at"]},
                "run": None if not run else {"id": run["id"], "status": run["status"], "trigger": run["trigger"], "summary": loads(run["summary"], {}),
                                             "error": run["error"], "created_at": run["created_at"], "finished_at": run["finished_at"]},
                "evidence": {"skills": list(ev["skills"].values()), "roles": list(ev["roles"].values()), "own": ev["own"], "review": ev["review"],
                             "reference": ev["reference"], "waiting": ev["waiting"]},
                "hidden_count": hidden, **groups, "work24": {"configured": work24_key() is not None, "verified": False}}

    def posting(self, posting_id: str) -> dict[str, Any]:
        """공고 원문 확인: 출처에서 읽은 본문(줄 번호)과 원문 링크, 요건을 읽은 줄."""
        with self.d.db.read() as tx:
            p = tx.one("SELECT * FROM rec_postings WHERE id=?", posting_id)
        if not p:
            raise NotInScope("공고를 찾지 못했어요")
        return {"posting_id": p["id"], "title": p["title"], "company": p["company"], "location": p["location"], "url": p["url"], "source": p["source"],
                "source_label": source_label(p["source"]), "kind": p["kind"], "lines": p["body"].splitlines(), "requirements": loads(p["requirements"], {}),
                "extraction": p["extraction"], "facts": loads(p["facts"], {}), "first_seen": p["first_seen"], "last_seen": p["last_seen"], "gone": bool(p["gone"])}

    def mark(self, roll_id: str, posting_id: str, mark: str) -> dict[str, Any]:
        if mark not in ("none", "saved", "hidden"):
            raise Invalid("표시는 none, saved, hidden 중 하나예요")
        with self.d.db.uow() as tx:
            if not tx.x("UPDATE rec_results SET mark=?, updated_at=? WHERE roll_id=? AND posting_id=?", mark, self.d.now(), roll_id, posting_id):
                raise NotInScope("이 프로젝트의 공고가 아니에요")
        return {"posting_id": posting_id, "mark": mark}

    # 자동 추천 ─────────────────────────
    def _auto(self, tx: Any) -> dict[str, Any]:
        return {"enabled": False, "greenhouse": [], "work24": False, "career_years": None, "locations": [], "auto_refresh": "daily", "synced_at": None,
                **(loads(tx.val("SELECT value FROM settings WHERE key=?", AUTO_KEY), {}) or {})}

    def _put_auto(self, tx: Any, auto: dict[str, Any]) -> None:
        tx.x("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, revision=revision+1", AUTO_KEY, dumps(auto))

    def save_auto(self, body: dict[str, Any]) -> dict[str, Any]:
        """자동 추천 설정: 켜기, 공통 조건(경력·지역), 출처(Greenhouse 채용판·고용24), 갱신 주기. 저장하면 다음 워커 바퀴에 프로젝트를 다시 살핀다."""
        years = body.get("career_years")
        if years is not None and (isinstance(years, bool) or not isinstance(years, int) or not 0 <= years <= 40):
            raise Invalid("경력은 0~40 사이 정수(년)로 적어 주세요 · 신입이면 0")
        boards = [s["board"] for s in check_sources([{"kind": "greenhouse", "board": b} for b in body.get("greenhouse") or []] or [{"kind": "work24"}])
                  if s["kind"] == "greenhouse"]
        work24 = bool(body.get("work24"))
        if work24 and not work24_key():
            raise Invalid("고용24를 쓰려면 먼저 고용24 인증키를 넣어 주세요")
        enabled = bool(body.get("enabled"))
        if enabled and not boards and not work24:
            raise Invalid("공고를 가져올 출처를 하나 이상 골라 주세요(국내 공고는 고용24)")
        refresh = body.get("auto_refresh", "daily")
        if refresh not in REFRESH:
            raise Invalid("자동 추천 갱신은 daily 또는 weekly예요")
        now = self.d.now_dt()
        with self.d.db.uow() as tx:
            if not enabled:  # 대기 중인 자동 실행은 취소(실행 중인 것은 끝까지 · 사용자가 누른 찾기는 그대로)
                tx.x("UPDATE rec_runs SET status='cancelled', error=?, finished_at=? WHERE status='queued' AND trigger='auto' "
                     "AND roll_id IN (SELECT roll_id FROM rec_profiles WHERE origin='auto')", "자동 추천을 꺼서 취소했어요", now.isoformat())
            for p in tx.q("SELECT roll_id, auto_refresh, next_run_at FROM rec_profiles WHERE origin='auto' AND auto_refresh<>?", refresh):
                base = datetime.fromisoformat(p["next_run_at"]) - REFRESH.get(p["auto_refresh"], timedelta()) if p["next_run_at"] else now  # 마지막 예약 기준
                tx.x("UPDATE rec_profiles SET auto_refresh=?, next_run_at=?, updated_at=? WHERE roll_id=?",
                     refresh, (base + REFRESH[refresh]).isoformat(), now.isoformat(), p["roll_id"])
            self._put_auto(tx, {"enabled": enabled, "greenhouse": boards, "work24": work24, "career_years": years, "auto_refresh": refresh,
                                "locations": [str(x).strip()[:30] for x in body.get("locations") or [] if str(x).strip()][:6], "synced_at": None})
        return self.overview()

    def auto_sync(self, force: bool = False) -> int:
        """켜져 있으면 ‘내 작업’ 근거가 있는 통을 프로젝트로 등록·갱신하고 처음이면 바로 찾기를 예약. 직접 고친 프로젝트(manual)는 건드리지 않는다."""
        now = self.d.now_dt()
        with self.d.db.uow() as tx:
            auto = self._auto(tx)
            if not auto["enabled"] or (not force and auto["synced_at"] and now - datetime.fromisoformat(auto["synced_at"]) < AUTO_SYNC):
                return 0
            n = 0
            for r, ev in candidates(tx):
                prof = tx.one("SELECT origin, conditions, sources FROM rec_profiles WHERE roll_id=?", r["id"])
                if prof and prof["origin"] == "manual":
                    continue
                cond, sources = derive(ev, auto)
                if not sources:
                    continue
                if not prof:  # 새 프로젝트: 지금 바로 한 번(다음부터는 주기대로)
                    tx.x("INSERT INTO rec_profiles(roll_id, conditions, sources, auto_refresh, next_run_at, created_at, updated_at, origin) VALUES (?,?,?,?,?,?,?,'auto')",
                         r["id"], dumps(cond), dumps(sources), auto["auto_refresh"], now.isoformat(), now.isoformat(), now.isoformat())
                    n += 1
                elif (loads(prof["conditions"], {}), loads(prof["sources"], [])) != (cond, sources):
                    tx.x("UPDATE rec_profiles SET conditions=?, sources=?, updated_at=? WHERE roll_id=?", dumps(cond), dumps(sources), now.isoformat(), r["id"])
                    self._reevaluate(tx, r["id"])
                    n += 1
            self._put_auto(tx, {**auto, "synced_at": now.isoformat()})
        return n

    def run_auto(self) -> dict[str, Any]:
        """‘지금 자동 추천’: 프로젝트를 다시 살피고 자동 프로젝트 전부 찾기."""
        self.auto_sync(force=True)
        with self.d.db.read() as tx:
            rolls = [r["roll_id"] for r in tx.q("SELECT roll_id FROM rec_profiles WHERE origin='auto'")]
        return {"runs": [self.run_now(r, "auto") for r in rolls]}

    def overview(self) -> dict[str, Any]:
        """자동 추천 한눈에: 설정(인증키 제외), 대상 프로젝트, 프로젝트별로 따로 평가한 추천을 모은 목록(같은 공고는 한 장, 맞은 프로젝트 표시)."""
        with self.d.db.read() as tx:
            auto = self._auto(tx)
            cands = [{"roll_id": r["id"], "name": r["name"], "kind": r["kind"], "own": len(ev["own"]), "skills": [v["name"] for v in ev["skills"].values()],
                      "roles": [v["name"] for v in ev["roles"].values()]} for r, ev in candidates(tx)]
            profs = {p["roll_id"]: p["origin"] for p in tx.q("SELECT roll_id, origin FROM rec_profiles")}
            postings = tx.val("SELECT COUNT(*) FROM rec_postings WHERE gone=0")  # 프로젝트마다 같은 공고를 다시 세지 않는다
        best: dict[str, dict[str, Any]] = {}
        runs = []
        for c in cands:
            c["origin"] = profs.get(c["roll_id"])
            if not c["origin"]:
                continue
            v = self.view(c["roll_id"])
            if v["run"]:
                runs.append({"roll_id": c["roll_id"], "name": c["name"], "origin": c["origin"], **{k: v["run"][k] for k in ("id", "status", "error", "finished_at")},
                             "read": (v["run"]["summary"] or {}).get("read")})
            for it in v["recommended"]:
                proj = {"roll_id": c["roll_id"], "name": c["name"]}
                cur = best.get(it["posting_id"])
                if not cur or it["score"] > cur["score"]:
                    best[it["posting_id"]] = {**it, "project": proj, "projects": [*(cur["projects"] if cur else []), proj]}
                else:
                    cur["projects"].append(proj)
        public = {k: auto[k] for k in ("enabled", "greenhouse", "work24", "career_years", "locations", "auto_refresh", "synced_at")}
        return {"auto": public, "candidates": cands, "postings": postings, "runs": runs,
                "recommended": sorted(best.values(), key=lambda x: (-x["score"], x["title"], x["posting_id"])),
                "work24": {"configured": work24_key() is not None, "verified": False}}

    def set_work24(self, key: str | None) -> dict[str, Any]:
        return {**set_work24_key(key), "verified": False}
