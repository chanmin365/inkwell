"""‘AI에게 요청’(2026-12-07): 사용자의 말 → 모델이 만든 단계 계획(steps) → 서버가 검증한 기존 기능을 순서대로 실행.

- 모델은 무엇을 할지(단계·조건)만 정한다. 대상 자료는 서버가 자료실에서 직접 찾고(find), 바꾸는 일은 기존 기능 규칙대로 한다.
- 단계: find(찾기·조건) → versions(수정본 비교) → collect(통에 담기) / match(공고 맞춤) / save(버튼 저장) / trash(휴지통) / purge(확인 절차로 넘김) / open.
- 조회만 하는 요청은 자료실을 바꾸지 않는다. 바꾼 내용(통 소속·휴지통·저장 버튼)은 run_changes·result.changes에 남겨 되돌린다(RequestRuns.undo).
- 같은 이름 폴더가 여럿이면 후보를 보여 주고 한 번 묻는다(needs_input). 자료가 없거나 아직 읽지 못했으면 무엇이 부족한지 알린다.
- 폴더는 폴더 카드 한 건으로 다룬다(안의 파일을 낱개 자료로 만들지 않음).
사용처: requests.application.RequestRuns.process(intent='plan').
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from inkwell.search.domain import resolve_period
from inkwell.shared.kernel import roll_ref
from inkwell.shared.app import Deps, display_title, dumps, loads
from inkwell.shared.kernel import Invalid, NotInScope, compact, normalize_name

KIND_OF_FORMAT = {"pdf": "pdf", "pptx": "slide", "xlsx": "sheet", "csv": "sheet", "docx": "doc", "hwp": "doc", "hwpx": "doc",
                  "image": "image", "text": "text", "md": "text", "code": "code"}
EXT_KIND = {"slide": ("ppt", "pptx", "key", "odp"), "pdf": ("pdf",), "sheet": ("xls", "xlsx", "csv", "numbers"),
            "doc": ("doc", "docx", "hwp", "hwpx", "pages", "odt"), "image": ("png", "jpg", "jpeg", "gif", "webp", "heic", "bmp"),
            "text": ("md", "txt"), "code": ("py", "js", "ts", "tsx", "jsx", "kt", "java", "c", "cpp", "swift", "html", "css", "go", "rs")}
NAME_HINT = {"slide": ("발표", "프레젠테이션")}  # 한글 낱말은 포함 여부로
NAME_HINT_EN = {"slide": re.compile(r"(?:^|[^a-z])(?:slides?|presentation|ppt)(?:[^a-z]|$)")}  # 영문은 낱말 경계로(AppTabs의 ‘ppt’ 같은 우연 일치 방지)


# 한글·영문 표기 별칭(모델이 한쪽만 적어도 같은 낱말로 찾게). 기술 이름은 posting.domain._SKILL_ALIASES를 함께 쓴다.
SPELLINGS = [("웹", "web"), ("앱", "app"), ("모바일", "mobile"), ("프로젝트", "project"), ("포트폴리오", "portfolio"), ("이력서", "resume"),
             ("발표", "presentation"), ("디자인", "design"), ("게임", "game"), ("서버", "server"), ("데이터", "data"), ("보고서", "report"),
             ("과제", "assignment", "homework"), ("강의", "lecture"), ("사진", "photo"), ("영상", "video"), ("견적서", "quote", "estimate")]


# 요청 문장에 형식 낱말이 있는데 모델이 형식 조건을 빠뜨리면 서버가 채운다(모델 실수로 엉뚱한 자료가 담기지 않게)
FORMAT_WORDS = {"slide": ("ppt", "pptx", "발표자료", "발표 자료", "슬라이드", "키노트", "프레젠테이션"), "pdf": ("pdf",),
                "sheet": ("엑셀", "excel", "xlsx", "스프레드시트", "csv"), "image": ("사진", "이미지", "png", "jpg"),
                "doc": ("워드", "docx", "hwp", "한글 파일")}


def reinforce(text: str, steps: list[dict[str, Any]]) -> list[str]:
    """찾기가 하나뿐인 계획에, 문장에 나온 형식(예: PPT)이 조건에 없으면 넣는다. 반환: 보탠 형식 이름(결과 카드에 알림)."""
    finds = [x for x in steps if x.get("op") == "find"]
    if len(finds) == 1 and finds[0].get("what") == "folder" and finds[0].get("kinds") and not finds[0].get("contains"):
        finds[0]["contains"], finds[0]["kinds"] = finds[0]["kinds"], []
    if len(finds) != 1 or finds[0].get("kinds") or finds[0].get("contains"):
        return []
    low = (text or "").lower()
    named = " ".join((finds[0].get("terms") or []) + (finds[0].get("any_terms") or [])).lower()
    for w in named.split():  # 검색어에 이미 쓴 낱말(예: 폴더 이름 ‘축제 사진’의 ‘사진’)은 형식 조건으로 보지 않는다
        low = low.replace(w, " ")
    kinds = [k for k, ws in FORMAT_WORDS.items() if any(re.search(rf"(?:^|[^a-z0-9]){re.escape(w)}(?:[^a-z0-9]|$)", low) if w.isascii() else w in low for w in ws)]
    if not kinds:
        return []
    f = finds[0]
    f["contains" if f.get("what") == "folder" else "kinds"] = kinds
    return [KIND_KO[k] for k in kinds]


def variants(term: str) -> list[str]:
    """낱말의 다른 표기들(자기 자신 포함). 사용처: PlanRunner._find의 글자 조건."""
    from inkwell.posting.domain import _SKILL_ALIASES
    c = compact(term).lower()
    out = [term]
    for g in SPELLINGS:
        if c in g:
            out += [x for x in g if x != c]
    canon = _SKILL_ALIASES.get(c)
    if canon:
        out += [k for k, v in _SKILL_ALIASES.items() if v == canon and k != c]
    # 두 글자 이하 영문 별칭(ts·js·cv 등)은 다른 낱말 속에도 흔히 들어 있어(components의 ts) 원래 낱말이 아니면 쓰지 않는다
    return [x for x in dict.fromkeys(out) if x == term or not re.fullmatch(r"[a-z0-9.+]{1,2}", x)]


def path_has(path: str, term: str) -> bool:
    """폴더 안 경로에 낱말이 있는가. 한글 등은 포함 여부, 영문·숫자는 낱말 경계(web ≠ webview·cobweb)."""
    p, t = path.lower(), compact(term).lower()
    if not t:
        return False
    if re.fullmatch(r"[a-z0-9]+", t):
        return re.search(rf"(?:^|[^a-z0-9]){re.escape(t)}(?:[^a-z0-9]|$)", p) is not None
    return t in p.replace(" ", "")
# ‘그 폴더에 PDF가 있는지’처럼 앞에서 찾은 폴더의 안을 가리키는 말(이어진 찾기를 합치지 않고 확인으로)
INSIDE_WORDS = re.compile(r"폴더\s*(?:에|안|속|내부|의)|그\s*안|거기|있는지|있으면|들어\s*있")
KIND_KO = {"pdf": "PDF", "slide": "발표자료", "sheet": "표", "doc": "문서", "image": "이미지", "text": "글", "code": "코드"}
OP_KO = {"find": "찾기", "versions": "수정본 비교", "collect": "통에 담기", "match": "공고 맞춤", "save": "버튼 저장", "trash": "휴지통으로", "purge": "영구 삭제", "open": "열기"}


class NeedsInput(Exception):
    def __init__(self, needs: dict[str, Any]) -> None:
        super().__init__(needs.get("message"))
        self.needs = needs


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s + ("T00:00:00+09:00" if len(s) == 10 else ""))
    except ValueError:
        return None


class PlanRunner:
    def __init__(self, deps: Deps, runs: Any) -> None:
        self.d = deps
        self.runs = runs  # RequestRuns(검색·공고·저장 버튼에 접근)

    # ───────────────────────── 계획 만들기 ─────────────────────────
    def context(self, run_id: str) -> dict[str, Any]:
        with self.d.db.read() as tx:
            folders = [display_title(x) for x in tx.q("SELECT * FROM documents WHERE kind='folder' AND visibility='active' ORDER BY created_at DESC LIMIT 40")]
            rolls = [x["name"] for x in tx.q("SELECT name FROM rolls WHERE deleted_at IS NULL AND kind<>'system' ORDER BY created_at DESC LIMIT 40")]
            prev = self.previous(tx, run_id)
        return {"folders": folders, "rolls": rolls, "previous": prev["text"] if prev else None}

    def cloud_context(self, run_id: str, text: str) -> dict[str, Any]:
        """ChatGPT로 보낼 최소 문맥: 폴더·통 이름·자료 내용은 보내지 않는다.
        ‘방금 요청’을 가리키는 말이 있을 때만 이전 요청 문장(사용자가 쓴 문장)을 넣는다."""
        if not re.search(r"방금|아까|이전|직전|앞의|앞서|저번", text):
            return {}
        with self.d.db.read() as tx:
            prev = self.previous(tx, run_id)
        return {"previous": prev["text"][:300]} if prev else {}

    @staticmethod
    def previous(tx: Any, run_id: str) -> dict[str, Any] | None:
        """‘방금 요청’: 이 실행보다 먼저 끝난 요청 중 가장 최근(저장만 하는 요청은 건너뜀)."""
        me = tx.one("SELECT created_at FROM request_runs WHERE id=?", run_id)
        for r in tx.q("SELECT * FROM request_runs WHERE id<>? AND created_at<=? AND status='succeeded' ORDER BY created_at DESC LIMIT 20", run_id, me["created_at"] if me else "9999"):
            steps = (loads(r["conditions"], {}) or {}).get("steps") or []
            if steps and all(s.get("op") == "save" for s in steps):
                continue
            return r
        return None

    # ───────────────────────── 실행 ─────────────────────────
    def run(self, run_id: str, r: dict[str, Any], cond: dict[str, Any]) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        """반환: (status, result, needs). 바꾸는 단계는 각자 짧은 트랜잭션으로 기존 규칙대로 처리한다."""
        steps = cond.get("steps") or []
        if not steps:
            return "failed", None, None
        picks = cond.get("picks") or {}
        st: dict[str, Any] = {"cur": None, "log": [], "docs": {}, "compare": [], "missing": [], "changes": {}, "posting": None, "open": None,
                              "targets": set(), "single": None}
        added = reinforce(r["text"] or "", steps)
        if added:
            st["missing"].append(f"요청에 있는 형식({', '.join(added)})을 찾기 조건에 넣었어요")
        try:
            for i, step in enumerate(steps):
                getattr(self, f"_{step['op']}")(run_id, r, cond, i, step, st, picks)
        except NeedsInput as e:
            return "needs_input", None, e.needs
        cur = st["cur"] or []
        with self.d.db.read() as tx:
            cards = [self._card(tx, did, st["docs"].get(did)) for did in cur[:60]]
        result = {"summary": cond.get("summary"), "steps": st["log"], "documents": cards, "total": len(cur), "comparisons": st["compare"],
                  "missing": st["missing"], "changes": st["changes"], "posting": st["posting"], "open": st["open"],
                  "changed": bool(st["changes"]), "result_snapshot": [{"document_id": c["document_id"], "version_id": c["version_id"]} for c in cards]}
        return "succeeded", result, None

    def _card(self, tx: Any, did: str, why: dict[str, Any] | None) -> dict[str, Any]:
        doc = tx.one("SELECT * FROM documents WHERE id=?", did)
        v = tx.one("SELECT format, ext, text_status FROM versions WHERE id=?", doc["current_version_id"]) or {}
        out = {"document_id": did, "version_id": doc["current_version_id"], "title": display_title(doc), "kind": doc["kind"], "format": v.get("format"),
               "visibility": doc["visibility"], "why": (why or {}).get("why", []), "evidence": (why or {}).get("evidence", [])[:3]}
        if doc["kind"] == "folder":
            from inkwell.folders.application import folder_stats
            out["folder"] = folder_stats(tx, did)
            out["matched_files"] = (why or {}).get("files", [])[:5]
        return out

    # ───────────────────────── find ─────────────────────────
    def _is_check(self, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any]) -> bool:
        """앞 찾기에 이어진 찾기가 ‘새 대상 추가’가 아니라 ‘앞 대상 안을 확인’인가(QA-01).
        모델이 check로 표시했거나, 앞 찾기가 대상 하나(one)를 가리켰거나, 앞 대상이 모두 폴더이고 요청이 그 안을 말할 때."""
        if i == 0 or st["cur"] is None or (cond.get("steps") or [{}])[i - 1].get("op") != "find":
            return False
        if step.get("check") or st.get("single") is not None:
            return True
        with self.d.db.read() as tx:
            kinds = {x["kind"] for did in st["cur"] for x in [tx.one("SELECT kind FROM documents WHERE id=?", did)] if x}
        return kinds == {"folder"} and step.get("what") != "folder" and bool(INSIDE_WORDS.search(r.get("text") or ""))

    def _check(self, i: int, step: dict[str, Any], st: dict[str, Any], text: str) -> None:
        """확인 단계: 앞에서 정한 대상(폴더 ID) 범위 안에서만 본다. 대상은 늘리지 않고, 맞는 파일은 근거로 붙인다.
        조건을 만족하지 못한 대상은 빼고 이유를 남긴다(‘있으면 그 폴더만’)."""
        words = [w for t in (step.get("terms") or []) + (step.get("any_terms") or []) for w in t.split() if w.strip()]
        kinds = list(dict.fromkeys((step.get("kinds") or []) + (step.get("contains") or [])))
        rest = []
        for w in words:  # ‘발표자료’·‘PDF’처럼 형식을 가리키는 낱말은 형식 조건으로
            k = next((k for k, ws in FORMAT_WORDS.items() if compact(w).lower() in [compact(x).lower() for x in ws]), None)
            if k and k not in kinds:
                kinds.append(k)
            elif not k:
                rest.append(w)

        def entry_ok(nm: str, path: str) -> bool:
            low = nm.lower()
            for k in kinds:
                exts, hints, hint_en = EXT_KIND.get(k, ()), NAME_HINT.get(k, ()), NAME_HINT_EN.get(k)
                if not (low.rsplit(".", 1)[-1] in exts or any(h in low for h in hints) or (hint_en and hint_en.search(low))):
                    return False
            return all(any(path_has(path, v) for v in variants(w)) for w in rest)
        keep, dropped = [], []
        with self.d.db.read() as tx:
            for did in st["cur"]:
                doc = tx.one("SELECT * FROM documents WHERE id=?", did)
                if doc["kind"] == "folder":
                    found = [e["path"] for e in tx.q("SELECT path, name FROM folder_entries WHERE folder_id=? ORDER BY path", did) if entry_ok(e["name"], e["path"])][:5]
                else:  # 폴더가 아닌 대상은 그 자료 자체의 형식·이름으로 확인
                    v = tx.one("SELECT format FROM versions WHERE id=?", doc["current_version_id"]) or {}
                    t = display_title(doc)
                    ok = (not kinds or KIND_OF_FORMAT.get(v.get("format") or "") in kinds) and all(any(path_has(t, x) for x in variants(w)) for w in rest)
                    found = [t] if ok else []
                if found:
                    keep.append(did)
                    w = st["docs"].setdefault(did, {"why": [], "evidence": [], "files": []})
                    w["files"] = list(dict.fromkeys(found + (w.get("files") or [])))
                    w["why"] = sorted(set(w.get("why") or []) | {"확인: 안에 " + "·".join(KIND_KO[k] for k in kinds) if kinds else "확인"})
                else:
                    dropped.append(display_title(doc))
        what = "·".join([KIND_KO[k] for k in kinds] + [f"‘{w}’" for w in rest]) or "조건"
        st["cur"] = keep
        st["log"].append({"op": "find", "label": "확인", "detail": f"앞에서 찾은 {len(keep) + len(dropped)}개 안에서만 {what} 확인 → {len(keep)}개 통과"
                          + (f" · 근거 {', '.join(st['docs'][keep[0]]['files'][:3])}" if keep else ""), "count": len(keep), "check": True})
        if dropped:
            st["missing"].append(f"{', '.join(dropped[:3])} 안에서 {what}을(를) 찾지 못해 대상에서 뺐어요")

    def _find(self, run_id: str, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any], picks: dict[str, Any]) -> None:
        if self._is_check(r, cond, i, step, st):
            self._check(i, step, st, r.get("text") or "")
            return
        d = self.d
        search = self.runs.search
        stages: list[tuple[str, int]] = []
        why: dict[str, dict[str, Any]] = {}
        with d.db.read() as tx:
            rows = tx.q("SELECT d.*, v.format, v.issued_at, v.text_status FROM documents d JOIN versions v ON v.id=d.current_version_id WHERE d.visibility='active' "
                        "AND NOT EXISTS (SELECT 1 FROM captures c WHERE c.document_id=d.id AND c.item_key='posting')")
            what = step.get("what", "any")
            if what == "folder" and step.get("kinds") and not step.get("contains"):
                step = {**step, "contains": step["kinds"], "kinds": []}  # 폴더의 ‘형식’은 안에 든 파일 형식(모델이 kinds에 적어도)
            prev_op = (cond.get("steps") or [{}])[i - 1].get("op") if i > 0 else None
            union_with = None
            if st["cur"] is not None and prev_op == "find":  # 찾기가 이어지면 ‘A와 B’ → 합친다(조건은 한 find 안에서 좁힘)
                union_with = list(st["cur"])
            elif st["cur"] is not None:  # 비교·공고 맞춤 뒤의 찾기는 그 결과 안에서 다시 좁히기
                rows = [x for x in rows if x["id"] in set(st["cur"])]
            if what == "folder":
                rows = [x for x in rows if x["kind"] == "folder"]
            elif what == "file":
                rows = [x for x in rows if x["kind"] != "folder"]
            label = {"folder": "폴더", "file": "자료", "any": "자료"}[what]
            stages.append((f"전체 {label}", len(rows)))
            if step.get("in_roll"):
                rr = tx.q("SELECT id FROM rolls WHERE norm_name=? AND deleted_at IS NULL", normalize_name(step["in_roll"]))
                if not rr:
                    st["missing"].append(f"{roll_ref(step['in_roll'])}을 찾지 못했어요")
                    rows = []
                else:
                    from inkwell.rolls.application import roll_members
                    mem = {m["document_id"] for x in rr for m in roll_members(tx, x["id"])}
                    rows = [x for x in rows if x["id"] in mem]
                stages.append((f"{roll_ref(step['in_roll'])} 안", len(rows)))
            unread = [x for x in rows if x["kind"] != "folder" and x["text_status"] in ("queued", "running")]
            # 글자 조건: terms는 모두, any_terms는 하나 이상. 폴더는 이름과 안의 파일 이름·경로로도 맞춘다
            docs_map = search._docs(tx, None, {x["id"] for x in rows})
            def hits_for(term: str) -> dict[str, dict[str, Any]]:
                out: dict[str, dict[str, Any]] = {}
                for t in variants(term):  # 웹 ↔ web 같은 다른 표기도 같은 낱말로
                    for k, h in one_hits(t).items():
                        o = out.setdefault(k, {"why": [], "evidence": []})
                        o["why"] = sorted(set(o["why"]) | set(h["why"]) | ({f"‘{t}’"} if t != term else set()))
                        o["evidence"] += h["evidence"][:2]
                        if h.get("files"):
                            o["files"] = o.get("files", []) + h["files"]
                return out

            def one_hits(term: str) -> dict[str, dict[str, Any]]:
                out = {k: {"why": sorted(v["why"]), "evidence": v["evidence"]} for k, v in search._keyword(tx, docs_map, [term]).items()}
                c = compact(term).lower()
                for x in rows:
                    if x["kind"] != "folder":
                        continue
                    if c and c in compact(display_title(x)).lower():
                        out.setdefault(x["id"], {"why": [], "evidence": []})["why"].append("폴더 이름")
                    else:
                        fs = [f for f in tx.q("SELECT path FROM folder_entries WHERE folder_id=? AND instr(lower(replace(path,' ','')), ?) > 0", x["id"], c) if path_has(f["path"], term)][:5]
                        if fs:
                            h = out.setdefault(x["id"], {"why": [], "evidence": []})
                            h["why"].append("안의 파일 이름")
                            h["files"] = [f["path"] for f in fs]
                return out
            # 핵심어는 낱말로 나눠 모두 맞아야 한다(‘웹 프로젝트’ → 웹 + 프로젝트: ‘웹 쇼핑몰 프로젝트’도 맞음)
            terms = [t for t in step.get("terms") or [] if t.strip()]
            group_hits: list[set[str]] = []
            for t in terms:
                ok_t: set[str] | None = None
                for wd in t.split():
                    h = hits_for(wd)
                    ok_t = set(h) if ok_t is None else ok_t & set(h)
                    for k, v in h.items():
                        w = why.setdefault(k, {"why": [], "evidence": [], "files": []})
                        w["why"] = sorted(set(w["why"]) | set(v["why"]))
                        w["evidence"] += v["evidence"][:2]
                        w["files"] += v.get("files", [])
                group_hits.append(ok_t or set())
            if terms:
                base = len(rows)
                both = [x for x in rows if all(x["id"] in g for g in group_hits)]
                if not both and len(terms) >= 2 and any(x["id"] in g for x in rows for g in group_hits):
                    # ‘이력서와 포트폴리오’처럼 서로 다른 자료를 함께 찾는 말: 둘 다 든 자료가 없으면 하나라도 든 자료로
                    rows = [x for x in rows if any(x["id"] in g for g in group_hits)]
                    st["missing"].append(f"{'·'.join(terms)}가 모두 든 자료가 없어 하나라도 든 자료를 모았어요")
                    stages.append((" 또는 ".join(f"‘{t}’" for t in terms) + " 포함", len(rows)))
                else:
                    rows = both
                    stages.append((" + ".join(f"‘{t}’" for t in terms) + " 포함" if base else "글자 조건", len(rows)))
            if step.get("any_terms"):
                ok: set[str] = set()
                for t in step["any_terms"]:
                    h = hits_for(t)
                    ok |= set(h)
                    for k, v in h.items():
                        w = why.setdefault(k, {"why": [], "evidence": [], "files": []})
                        w["why"] = sorted(set(w["why"]) | set(v["why"]) | {f"‘{t}’"})
                        w["files"] += v.get("files", [])
                rows = [x for x in rows if x["id"] in ok]
                stages.append((" 또는 ".join(f"‘{t}’" for t in step["any_terms"]) + " 포함", len(rows)))
            if step.get("kinds") and what != "folder":
                kept = [x for x in rows if x["kind"] == "folder" or KIND_OF_FORMAT.get(x["format"] or "") in step["kinds"]]
                kl = "·".join(KIND_KO[k] for k in step["kinds"])
                if not kept and rows:  # 형식 추정이 너무 좁으면(예: 견적서를 ‘문서’로만) 형식 조건을 빼고 알린다
                    st["missing"].append(f"{kl} 형식인 자료가 없어 형식 조건 없이 찾았어요")
                    stages.append((f"형식 {kl}(맞는 자료가 없어 뺌)", len(rows)))
                else:
                    rows = kept
                    stages.append((f"형식 {kl}", len(rows)))
            if step.get("contains"):
                keep = []
                for x in rows:
                    if x["kind"] != "folder":
                        continue
                    found = []
                    for k in step["contains"]:
                        exts = EXT_KIND.get(k, ())
                        hints, hint_en = NAME_HINT.get(k, ()), NAME_HINT_EN.get(k)
                        for e in tx.q("SELECT path, name FROM folder_entries WHERE folder_id=?", x["id"]):
                            nm = e["name"].lower()
                            if nm.rsplit(".", 1)[-1] in exts or any(h in nm for h in hints) or (hint_en and hint_en.search(nm)):
                                found.append(e["path"])
                                if len(found) >= 3:
                                    break
                    if found:
                        keep.append(x)
                        w = why.setdefault(x["id"], {"why": [], "evidence": [], "files": []})
                        w["why"] = sorted(set(w["why"]) | {"안에 " + "·".join(KIND_KO[k] for k in step["contains"])})
                        w["files"] = found + w["files"]
                rows = keep
                stages.append(("안에 " + "·".join(KIND_KO[k] for k in step["contains"]) + " 있음", len(rows)))
            if step.get("period"):
                p = resolve_period(step["period"], d.now_dt(), ZoneInfo(d.settings.timezone))
                if not p:
                    st["missing"].append(f"기간 ‘{step['period']}’을(를) 날짜로 바꾸지 못해 기간 조건 없이 찾았어요")
                else:
                    made = step.get("period_basis") == "made"
                    keep = []
                    for x in rows:
                        if made and x["kind"] == "folder":
                            ts = [_dt(e["last_modified"]) for e in tx.q("SELECT last_modified FROM folder_entries WHERE folder_id=? AND last_modified IS NOT NULL", x["id"])]
                        elif made and x["issued_at"]:
                            ts = [_dt(x["issued_at"])]
                        else:  # 만든 날을 모르면 저장한 날로
                            ts = [_dt(c["captured_at"]) for c in tx.q("SELECT captured_at FROM captures WHERE document_id=?", x["id"])]
                        if any(p.contains(t) for t in ts if t):
                            keep.append(x)
                    rows = keep
                    stages.append((f"{'만든' if made else '받은'} 때 {step['period']}({p.label})", len(rows)))
            if step.get("has_versions"):
                rows = [x for x in rows if tx.val("SELECT COUNT(*) FROM versions WHERE document_id=?", x["id"]) >= 2]
                stages.append(("수정본 있음", len(rows)))
            ids = [x["id"] for x in rows]
            # 같은 이름 폴더가 여럿 → 한 번 묻기(답은 picks에 남아 다시 실행)
            if str(i) in picks:
                chosen = picks[str(i)]
                ids = [x for x in ids if chosen == "all" or x in chosen]
                stages.append(("고른 폴더", len(ids)))
            elif what == "folder" and len(ids) >= 2:
                by: dict[str, list[dict[str, Any]]] = {}
                for x in rows:
                    by.setdefault(normalize_name(display_title(x)), []).append(x)
                dup = [g for g in by.values() if len(g) >= 2]
                if dup or step.get("one"):
                    from inkwell.folders.application import folder_stats
                    opts = []
                    for x in rows[:12]:  # 같은 이름이라도 구분되게: 파일 수·안의 파일 예·파일 날짜
                        fs = folder_stats(tx, x["id"])
                        ex = [e["path"] for e in tx.q("SELECT path FROM folder_entries WHERE folder_id=? ORDER BY path LIMIT 2", x["id"])]
                        lm = tx.val("SELECT MAX(last_modified) FROM folder_entries WHERE folder_id=?", x["id"]) or tx.val("SELECT MAX(captured_at) FROM captures WHERE document_id=?", x["id"]) or ""
                        opts.append({"id": f"pick:{x['id']}", "label": f"{display_title(x)} · 파일 {fs['files']:,}개({', '.join(ex)}{' 등' if fs['files'] > 2 else ''}) · 파일 날짜 {lm[:10]}", "document_id": x["id"]})
                    raise NeedsInput({"kind": "pick", "step": i, "message": f"이름이 같은{' ' if dup else ''}폴더가 {len(rows)}개 있어요. 어느 폴더로 할까요?" if dup else f"맞는 폴더가 {len(rows)}개예요. 어느 폴더로 할까요?",
                                      "options": opts + [{"id": "pick:all", "label": f"모두({len(rows)}개)"}, {"id": "cancel", "label": "취소"}]})
        for k in ids:
            st["docs"].setdefault(k, why.get(k, {"why": ["조건"], "evidence": [], "files": []}))
        st["cur"] = list(dict.fromkeys((union_with or []) + ids))
        st["targets"] |= set(st["cur"])  # 바꾸는 단계가 받을 수 있는 대상(확인 단계의 근거 파일은 들어가지 않음)
        if step.get("one") and st.get("single") is None:
            st["single"] = set(ids)  # ‘그 폴더’: 이 찾기가 정한 대상 밖으로 넓히지 않는다
        detail = " → ".join(f"{a} {n}개" for a, n in stages)
        st["log"].append({"op": "find", "label": "찾기", "detail": detail, "count": len(ids)})
        if not ids:
            zero = next((a for a, n in stages if n == 0), None)
            st["missing"].append(f"조건에 맞는 자료가 없어요{f' · [{zero}] 조건에서 0개가 됐어요' if zero else ''}")
        if unread and (step.get("terms") or step.get("any_terms")):
            st["missing"].append(f"아직 본문을 읽는 중인 자료 {len(unread)}개는 내용으로 확인하지 못했어요")

    # ───────────────────────── versions ─────────────────────────
    def _versions(self, run_id: str, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any], picks: dict[str, Any]) -> None:
        import re
        cur = st["cur"] or []
        keep, no_ver = [], 0
        cmp = self.runs.compare if hasattr(self.runs, "compare") else None
        from inkwell.versions.application import CompareVersions
        cmp = cmp or CompareVersions(self.d)
        num = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:원|만원|천원|₩|%)?")
        for did in cur:
            with self.d.db.read() as tx:
                vs = tx.q("SELECT id, created_at FROM versions WHERE document_id=? ORDER BY created_at", did)
                title = display_title(tx.one("SELECT * FROM documents WHERE id=?", did))
            if len(vs) < 2:
                no_ver += 1
                continue
            out = cmp.execute(vs[-2]["id"], vs[-1]["id"])
            items = []
            if out.get("mode") == "table":
                for c in out.get("rows", []):
                    deltas = c.get("deltas") or {}
                    amount = any(isinstance(x, dict) and x.get("delta") not in (None, 0, "0") for x in deltas.values()) or bool(deltas)
                    items.append({"kind": c["kind"], "item": (c.get("right") or c.get("left") or {}).get("item"), "deltas": deltas,
                                  "where": (c.get("right") or c.get("left") or {}).get("range"), "amount": amount})
            elif out.get("mode") == "text":
                import difflib
                for p in out.get("paragraphs", []):
                    where = f"{p['right'][0]['para']}번째 문단" if p["right"] else (f"이전 {p['left'][0]['para']}번째 문단" if p["left"] else "")
                    # 바뀐 문단 안에서 줄(없으면 문장) 단위로 다시 맞춰 달라진 줄만 보여 준다
                    split = lambda t: [x.strip() for x in re.split(r"\n|(?<=[.!?])\s+", t) if x.strip()]
                    ll = split("\n".join(x["text"] for x in p["left"]))
                    rl = split("\n".join(x["text"] for x in p["right"]))
                    sm = difflib.SequenceMatcher(a=ll, b=rl, autojunk=False)
                    for op, a0, a1, b0, b1 in sm.get_opcodes():
                        if op == "equal":
                            continue
                        lt, rt = " / ".join(ll[a0:a1]), " / ".join(rl[b0:b1])
                        amount = sorted(num.findall(lt)) != sorted(num.findall(rt))
                        items.append({"kind": {"replace": "changed", "delete": "removed", "insert": "added"}[op], "before": lt[:200], "after": rt[:200],
                                      "where": f"{where} {b0 + 1}번째 줄" if rl else where, "amount": amount})
            if step.get("only") == "amount":
                items = [x for x in items if x["amount"]]
            if items:
                keep.append(did)
                st["compare"].append({"document_id": did, "title": title, "left_version_id": vs[-2]["id"], "right_version_id": vs[-1]["id"], "mode": out.get("mode"), "items": items[:12]})
        st["cur"] = keep
        what = "금액·숫자가 바뀐" if step.get("only") == "amount" else "내용이 바뀐"
        st["log"].append({"op": "versions", "label": "수정본 비교", "detail": f"{len(cur)}개 중 수정본이 있는 {len(cur) - no_ver}개를 비교 → {what} 자료 {len(keep)}개", "count": len(keep)})
        if cur and no_ver == len(cur):
            st["missing"].append("찾은 자료에 수정본(새 버전)이 없어 비교하지 못했어요")

    # ───────────────────────── collect ─────────────────────────
    def _collect(self, run_id: str, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any], picks: dict[str, Any]) -> None:
        d = self.d
        name = (step.get("roll") or "").strip()
        cur = list(st["cur"] or [])
        # 서버 검증: 찾기가 대상으로 정한 자료만, ‘그 폴더’ 요청이면 그 찾기의 대상만 담는다(확인 근거·범위 밖 자료는 거부)
        allowed = st["single"] if st.get("single") is not None else st["targets"]
        out_of_scope = [did for did in cur if did not in allowed]
        if out_of_scope:
            cur = [did for did in cur if did in allowed]
            st["missing"].append(f"요청한 대상 범위 밖의 자료 {len(out_of_scope)}개는 담지 않았어요")
        if not name:
            raise NeedsInput({"kind": "roll_name", "step": i, "message": "어느 통에 담을까요? 통 이름을 알려 주세요", "options": [{"id": "name", "label": "이 이름으로 담기", "input": True}, {"id": "cancel", "label": "취소"}]})
        if not cur:
            st["log"].append({"op": "collect", "label": "통에 담기", "detail": f"담을 자료가 없어 {roll_ref(name)}을 만들지 않았어요", "count": 0})
            return
        now = d.now()
        with d.db.uow() as tx:
            chosen = picks.get(f"roll{i}")
            rolls = tx.q("SELECT * FROM rolls WHERE norm_name=? AND deleted_at IS NULL AND kind<>'system'", normalize_name(name))
            if chosen:
                rolls = [x for x in rolls if x["id"] == chosen]
            if len(rolls) > 1:
                raise NeedsInput({"kind": "pick_roll", "step": i, "message": f"‘{name}’ 이름의 통이 {len(rolls)}개예요. 어디에 담을까요?",
                                  "options": [{"id": f"roll:{x['id']}", "label": f"{x['name']} · {tx.val('SELECT COUNT(*) FROM memberships WHERE roll_id=? AND state IN (?,?)', x['id'], 'auto', 'confirmed')}컷"} for x in rolls] + [{"id": "cancel", "label": "취소"}]})
            created = None
            if rolls:
                roll_id = rolls[0]["id"]
            else:
                roll_id = created = d.ids.new("roll")
                tx.insert("rolls", {"id": roll_id, "name": name, "norm_name": normalize_name(name), "kind": "purpose",
                                    "reason": f"요청 ‘{(r['text'] or '')[:60]}’로 모았어요", "created_at": now, "created_by_run_id": run_id})
            added, already = [], []
            for did in cur:
                m = tx.one("SELECT * FROM memberships WHERE roll_id=? AND document_id=?", roll_id, did)
                if m and m["state"] in ("auto", "confirmed"):
                    already.append(did)
                    continue
                if m:  # 사용자가 이 통에서 뺀 자료는 다시 넣지 않는다
                    already.append(did)
                    continue
                mid = d.ids.new("mem")
                tx.insert("memberships", {"id": mid, "roll_id": roll_id, "document_id": did, "state": "auto", "origin": "request", "origin_run_id": run_id,
                                          "reason": {"run_id": run_id, "why": (st["docs"].get(did) or {}).get("why")}, "created_at": now, "updated_at": now})
                tx.insert("run_changes", {"run_id": run_id, "membership_id": mid, "roll_id": roll_id, "document_id": did, "created_revision": 1})
                added.append(did)
            if created:
                tx.x("UPDATE request_runs SET created_roll_id=? WHERE id=?", created, run_id)
            tx.x("UPDATE request_runs SET target_roll_id=? WHERE id=?", roll_id, run_id)
        if added or created:  # 새로 넣은 것이 없으면 ‘바뀜’·되돌리기를 보여 주지 않는다
            st["changes"]["roll"] = {"roll_id": roll_id, "name": name, "created": bool(created), "added": added, "already": already}
        st["log"].append({"op": "collect", "label": "통에 담기", "detail": f"{roll_ref(name)}{'(새로 만듦)' if created else ''}에 {len(added)}개 추가" + (f" · 이미 있던 {len(already)}개는 그대로" if already else ""), "count": len(added)})

    # ───────────────────────── group(폴더 모으기) ─────────────────────────
    def _group(self, run_id: str, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any], picks: dict[str, Any]) -> None:
        from inkwell.folders.application import group_into
        name = (step.get("name") or "").strip()
        if not name:
            raise NeedsInput({"kind": "group_name", "step": i, "message": "새 폴더 이름을 정해 주세요", "options": [{"id": "name", "label": "이 이름으로 모으기", "input": True}, {"id": "cancel", "label": "취소"}]})
        cur = st["cur"] or []
        with self.d.db.uow() as tx:
            if not cur:  # 다시 실행: 원본이 이미 모음 폴더 안이면 그 폴더를 알려 준다
                from inkwell.shared.kernel import normalize_name as nn
                ex = [x for x in tx.q("SELECT id, title FROM documents WHERE kind='folder' AND visibility='active'") if nn(x["title"]) == nn(name)]
                st["log"].append({"op": "group", "label": "폴더로 모으기", "detail": f"모을 폴더가 없어 ‘{name}’ 폴더를 만들지 않았어요" + (" · 이미 같은 이름의 모음 폴더가 있어요" if ex else ""), "count": 0})
                if ex:
                    st["cur"] = [ex[0]["id"]]
                    st["targets"].add(ex[0]["id"])
                return
            g = group_into(tx, self.d, name, cur, run_id)
        if g["created"]:
            st["changes"]["grouped"] = {"folder_id": g["folder_id"], "name": name, "moved": g["moved"], "files": g["files"]}
            st["log"].append({"op": "group", "label": "폴더로 모으기", "detail": f"새 폴더 ‘{name}’에 {len(g['moved'])}개를 하위 폴더로 모음(파일 {g['files']}개, 원본은 숨김·되돌리기 가능)", "count": len(g["moved"])})
        else:
            st["log"].append({"op": "group", "label": "폴더로 모으기", "detail": f"이미 ‘{name}’ 폴더에 모여 있어 바꾸지 않았어요", "count": 0})
        st["cur"] = [g["folder_id"]]
        st["targets"].add(g["folder_id"])

    # ───────────────────────── match ─────────────────────────
    def _match(self, run_id: str, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any], picks: dict[str, Any]) -> None:
        from inkwell.shared.kernel import Expired
        sid = r["posting_session_id"]
        try:
            if not sid:
                raise Expired("열린 공고가 없어요")
            res = self.runs.postings.get(sid, limit=10 ** 6, threshold=r["threshold"])
        except Expired:
            raise NeedsInput({"kind": "posting_required", "step": i, "message": "이 요청은 공고가 필요해요. ‘공고 맞춤’에서 공고를 붙여 넣은 뒤 다시 요청해 주세요",
                              "options": [{"id": "open_posting", "label": "공고 맞춤 열기"}, {"id": "cancel", "label": "취소"}]})
        if res.get("status") == "processing":
            raise NeedsInput({"kind": "posting_processing", "step": i, "message": "공고를 아직 분석하는 중이에요. 잠시 뒤 ‘다시 실행’을 눌러 주세요",
                              "options": [{"id": "retry", "label": "다시 실행"}, {"id": "cancel", "label": "취소"}]})
        # 추천(기준점 이상 + 내 작업)을 먼저, 그다음 공고와 맞는 점이 있는 자료(참여 확인 전 후보 포함)를 이유와 함께
        def reasons(p: dict[str, Any]) -> list[str]:
            out = [f"필수 {x['label']}" for x in p.get("matched_required") or []] + [f"우대 {x['label']}" for x in p.get("matched_preferred") or []]
            if p.get("matched_role"):
                out.append(f"역할 {p['matched_role']}")
            return out
        rows = [{**p, "tier": "추천"} for p in res.get("picks", []) if p.get("recommended")]
        rows += [{**p, "tier": "내 작업 · 기준점 미만"} for p in res.get("picks", []) if not p.get("recommended") and reasons(p)]
        rows += [{**p, "tier": "참여 확인 필요"} for p in res.get("review_candidates", []) if reasons(p)]
        if st["cur"]:  # 앞에서 찾은 자료(예: 이력서·포트폴리오)는 공고 평가에 없더라도 요건을 직접 대 본다
            inside = [p for p in rows if p["document_id"] in set(st["cur"])]
            have = {p["document_id"] for p in inside}
            reqs = [("필수", x["name"]) for x in res.get("req") or []] + [("우대", x["name"]) for x in res.get("pref") or []]
            with self.d.db.read() as tx:
                for did in st["cur"]:
                    if did in have:
                        continue
                    hit = self._req_hits(tx, did, reqs)
                    if hit:
                        doc = tx.one("SELECT * FROM documents WHERE id=?", did)
                        own = (tx.one("SELECT ownership FROM version_profiles WHERE version_id=?", doc["current_version_id"]) or {}).get("ownership")
                        inside.append({"document_id": did, "title": display_title(doc), "tier": "내용으로 비교",
                                       "matched_required": [{"label": l, "evidence": e} for k, l, e in hit if k == "필수"],
                                       "matched_preferred": [{"label": l, "evidence": e} for k, l, e in hit if k == "우대"],
                                       "ownership_reason": "내 작업으로 확인되지 않아 추천 점수에는 넣지 않았어요(자료 상세에서 ‘참여 확인’ 가능)" if own != "own" else None})
            inside.sort(key=lambda p: (p["tier"] != "추천", -(2 * len(p.get("matched_required") or []) + len(p.get("matched_preferred") or []))))
            rows = inside
        st["posting"] = {"posting_session_id": sid, "picks": [{"document_id": p["document_id"], "title": p.get("title"), "tier": p["tier"], "score": p.get("score_display"),
                                                              "reasons": reasons(p), "ownership_reason": p.get("ownership_reason")} for p in rows[:12]],
                         "recommended_count": res.get("recommended_count", 0), "missing_skills": [m["label"] for m in res.get("missing_skills") or []][:8]}
        st["cur"] = [p["document_id"] for p in rows]
        st["targets"] |= set(st["cur"])  # 공고 맞춤이 고른 자료도 바꾸는 단계의 대상
        for p in rows:
            st["docs"][p["document_id"]] = {"why": [p["tier"]] + reasons(p)[:4] + ([f"점수 {p['score_display']}"] if p.get("score_display") else []),
                                            "evidence": [x["evidence"] for x in (p.get("matched_required") or []) + (p.get("matched_preferred") or []) if isinstance(x.get("evidence"), dict)][:3]}
        n_rec = sum(1 for p in rows if p["tier"] == "추천")
        st["log"].append({"op": "match", "label": "공고 맞춤", "detail": f"열린 공고의 요건과 내 자료를 비교 → 추천 {n_rec}개, 맞는 점이 있는 자료 {len(rows) - n_rec}개", "count": len(rows)})
        if not rows:
            st["missing"].append("공고 요건과 맞는 내 자료를 찾지 못했어요(분석이 끝나지 않은 자료는 비교하지 못해요)")
        elif not n_rec:
            st["missing"].append("기준점을 넘은 ‘내 작업’ 자료가 없어요 · 자료 상세에서 ‘참여 확인’을 하면 추천에 들어가요")

    def _req_hits(self, tx: Any, did: str, reqs: list[tuple[str, str]]) -> list[tuple[str, str, Any]]:
        """공고 요건을 자료 본문에 직접 대 본다: 요건의 핵심 낱말(‘경험·사용’ 같은 말 제외)이 모두 본문에 있으면 맞음. 근거 위치를 함께."""
        search = self.runs.search
        docs = search._docs(tx, None, {did})
        out = []
        for kind, label in reqs:
            words = [w for w in re.split(r"[\s,/·]+", label) if len(w) >= 2 and w not in ("경험", "사용", "능력", "가능", "이해", "우대", "관련", "역량", "활용")]
            if not words:
                continue
            ev = None
            ok = True
            for w in words:
                hit = None
                for v in variants(w):
                    hit = search._keyword(tx, docs, [v]).get(did)
                    if hit:
                        break
                if not hit:
                    ok = False
                    break
                ev = ev or next((e for e in hit["evidence"] if e.get("segment_id")), None)
            if ok:
                out.append((kind, label, ev))
        return out

    # ───────────────────────── save ─────────────────────────
    def _save(self, run_id: str, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any], picks: dict[str, Any]) -> None:
        name = step.get("name")
        if not name:
            raise NeedsInput({"kind": "save_name", "step": i, "message": "버튼 이름을 정해 주세요", "options": [{"id": "name", "label": "이 이름으로 저장", "input": True}, {"id": "cancel", "label": "취소"}]})
        target = run_id
        if step.get("which") == "previous" or len(cond.get("steps") or []) == 1:
            with self.d.db.read() as tx:
                prev = self.previous(tx, run_id)
            if not prev:
                st["missing"].append("저장할 ‘방금 요청’을 찾지 못했어요")
                st["log"].append({"op": "save", "label": "버튼 저장", "detail": "저장할 요청이 없어 저장하지 않았어요", "count": 0})
                return
            target = prev["id"]
        sr = self.runs.saved.create(target, name)
        with self.d.db.read() as tx:
            text = tx.val("SELECT text FROM request_runs WHERE id=?", target)
        st["changes"]["saved"] = {"id": sr["id"], "name": sr["name"], "text": text}
        st["log"].append({"op": "save", "label": "버튼 저장", "detail": f"‘{text}’를 ‘{sr['name']}’ 버튼으로 저장 · 누를 때마다 그때의 자료와 조건으로 다시 실행해요", "count": 1})

    # ───────────────────────── trash / purge / open ─────────────────────────
    def _trash(self, run_id: str, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any], picks: dict[str, Any]) -> None:
        cur = st["cur"] or []
        now = self.d.now()
        moved = []
        with self.d.db.uow() as tx:
            for did in cur:
                if tx.x("UPDATE documents SET visibility='trash', trashed_at=?, revision=revision+1 WHERE id=? AND visibility='active'", now, did):
                    moved.append(did)
        st["changes"]["trashed"] = moved
        st["log"].append({"op": "trash", "label": "휴지통으로", "detail": f"{len(moved)}개를 휴지통으로 옮겼어요(되돌리기 가능)", "count": len(moved)})

    def _purge(self, run_id: str, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any], picks: dict[str, Any]) -> None:
        st["missing"].append("영구 삭제는 되돌릴 수 없어 여기서 하지 않아요. 휴지통 화면의 ‘휴지통 비우기’ 확인 창에서 해 주세요")
        st["log"].append({"op": "purge", "label": "영구 삭제", "detail": "확인 절차가 필요해 실행하지 않았어요", "count": 0})

    def _open(self, run_id: str, r: dict[str, Any], cond: dict[str, Any], i: int, step: dict[str, Any], st: dict[str, Any], picks: dict[str, Any]) -> None:
        cur = st["cur"] or []
        # 비교·공고 추천처럼 결과 카드 자체가 답이면 자료를 따로 열지 않는다(차이를 보여 달라는 요청에서 화면이 넘어가지 않게)
        st["open"] = cur[0] if len(cur) == 1 and not st["compare"] and not st["posting"] else None
        st["log"].append({"op": "open", "label": "열기", "detail": "찾은 자료를 바로 열어요" if st["open"] else f"찾은 {len(cur)}개를 아래에서 열 수 있어요", "count": len(cur)})
