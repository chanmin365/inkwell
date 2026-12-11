"""공고 출처(R15): 등록한 출처에서 공고 목록을 직접 읽는다. 인터넷은 이 모듈의 수집 단계에서만 쓴다.

- Greenhouse 공개 기업 채용판: https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true (키 없음)
- 고용24 채용정보 Open API: 사용자가 넣은 인증키가 있을 때만(키는 비밀 폴더에 두고 화면·백업에 내보내지 않음). 실연결 미검증.
- 공고 본문 → 요건(사전 추출: 기술 사전과 ‘자격 요건/우대’ 같은 절 제목), 인재풀 구분, 마감일·경력·원격 같은 지원 조건.
  모델 요건 추출(extract_posting)은 job_recs가 추린 공고에만 덧붙인다(모델이 준비되지 않았으면 사전 추출 그대로).
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from inkwell.posting.domain import _SKILL_ALIASES, normalize_skill
from inkwell.shared.kernel import Invalid

GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
GREENHOUSE_BOARD = "https://boards-api.greenhouse.io/v1/boards/{board}"
WORK24 = ("https://www.work24.go.kr/cm/openApi/call/wk/callOpenApiSvcInfo210L01.do"
          "?authKey={key}&callTp=L&returnType=XML&startPage=1&display=100{kw}")
BOARD_RE = re.compile(r"^[A-Za-z0-9_-]{2,60}$")
UA = "INKWELL/0.1 (local job match)"


class SourceError(Exception):
    """출처 하나를 읽지 못함(다른 출처는 계속). message는 화면에 그대로."""


@dataclass
class RawPosting:
    source: str
    external_id: str
    title: str
    url: str | None
    company: str | None = None
    location: str | None = None
    body: str = ""
    posted_at: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)  # 출처가 따로 준 조건(고용24 마감일·경력 등)

    @property
    def content_hash(self) -> str:
        return hashlib.sha256("\n".join([self.title, self.location or "", self.body, json.dumps(self.extra, sort_keys=True, ensure_ascii=False)]).encode()).hexdigest()[:24]


# ───────────────────────── 출처 설정 ─────────────────────────
def check_sources(items: Any) -> list[dict[str, str]]:
    """희망 조건에 넣을 출처 목록 검증: greenhouse(board) / work24(keyword)."""
    if not isinstance(items, list) or not items:
        raise Invalid("공고를 가져올 출처를 하나 이상 골라 주세요")
    out: list[dict[str, str]] = []
    for it in items[:10]:
        kind = (it or {}).get("kind")
        if kind == "greenhouse":
            board = str(it.get("board", "")).strip().lower()
            if not BOARD_RE.match(board):
                raise Invalid("Greenhouse 채용판 이름은 영문·숫자·-·_ 2~60자예요(예: boards.greenhouse.io/<이름>)")
            out.append({"kind": "greenhouse", "board": board})
        elif kind == "work24":
            out.append({"kind": "work24", "keyword": str(it.get("keyword", "")).strip()[:40]})
        else:
            raise Invalid("출처는 greenhouse 또는 work24예요")
    return out


def secrets_dir() -> Path:
    return Path(os.environ.get("INKWELL_SECRETS", "/secrets"))


def work24_key() -> str | None:
    p = secrets_dir() / "work24.key"
    try:
        k = p.read_text().strip()
    except OSError:
        return None
    return k or None


def set_work24_key(key: str | None) -> dict[str, Any]:
    p = secrets_dir() / "work24.key"
    if not key:
        p.unlink(missing_ok=True)
        return {"configured": False}
    key = key.strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-=+/]{8,200}", key):
        raise Invalid("고용24 인증키 형식이 아니에요")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(key)
    os.chmod(p, 0o600)
    return {"configured": True}


# ───────────────────────── 수집 ─────────────────────────
def _get(fetch: Callable[..., Any], url: str, what: str) -> bytes:
    try:
        r = fetch(url, ua=UA)
    except Exception as e:  # noqa: BLE001 — 연결·차단 실패는 출처 오류로
        raise SourceError(f"{what}에 연결하지 못했어요 · {str(e)[:120]}") from e
    if r.status == 404:
        raise SourceError(f"{what}을(를) 찾지 못했어요(404) · 이름을 확인해 주세요")
    if r.status >= 400 or not r.body:
        raise SourceError(f"{what} 응답 오류({r.status})")
    return r.body


def html_text(raw: str) -> str:
    """Greenhouse content(HTML이 한 번 더 이스케이프됨) → 줄 단위 글."""
    s = html.unescape(html.unescape(raw or ""))
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<\s*(br|/p|/li|/h[1-6]|/div|/tr|li)\b[^>]*>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip(" •-–·\t") for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def fetch_greenhouse(fetch: Callable[..., Any], board: str) -> list[RawPosting]:
    what = f"Greenhouse 채용판 ‘{board}’"
    data = json.loads(_get(fetch, GREENHOUSE.format(board=quote(board)), what))
    company = board
    try:
        company = json.loads(_get(fetch, GREENHOUSE_BOARD.format(board=quote(board)), what)).get("name") or board
    except (SourceError, ValueError):
        pass
    out = []
    for j in data.get("jobs", []):
        out.append(RawPosting(f"greenhouse:{board}", str(j["id"]), (j.get("title") or "").strip(), j.get("absolute_url"), company,
                              ((j.get("location") or {}).get("name") or "").strip() or None, html_text(j.get("content", "")),
                              j.get("first_published") or j.get("updated_at")))
    return out


def fetch_work24(fetch: Callable[..., Any], keyword: str) -> list[RawPosting]:
    """고용24 채용정보 목록(XML). 응답 필드 이름은 공개 문서 기준이며 실연결은 미검증."""
    key = work24_key()
    if not key:
        raise SourceError("고용24 인증키가 없어요 · 공고 출처 설정에서 인증키를 넣어 주세요")
    kw = f"&keyword={quote(keyword)}" if keyword else ""
    body = _get(fetch, WORK24.format(key=quote(key), kw=kw), "고용24 채용정보")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise SourceError("고용24 응답을 읽지 못했어요(XML 아님) · 인증키를 확인해 주세요") from e
    err = root.findtext(".//messageCd") or root.findtext(".//error")
    if err and not root.findall(".//wanted"):
        raise SourceError(f"고용24 오류 · {root.findtext('.//message') or err}")
    out = []
    for w in root.findall(".//wanted"):
        g = lambda k: (w.findtext(k) or "").strip()  # noqa: E731
        lines = [f"{k}: {g(t)}" for k, t in (("공고명", "title"), ("회사", "company"), ("근무지역", "region"), ("경력", "career"), ("학력", "minEdubg"),
                                              ("급여", "sal"), ("고용형태", "empTpNm"), ("마감일", "closeDt")) if g(t)]
        out.append(RawPosting("work24", g("wantedAuthNo"), g("title"), g("wantedInfoUrl") or None, g("company") or None, g("region") or None,
                              "\n".join(lines), g("regDt") or None, {"close": g("closeDt"), "career": g("career")}))
    return [p for p in out if p.external_id and p.title]


def fetch_source(fetch: Callable[..., Any], src: dict[str, str]) -> list[RawPosting]:
    if src["kind"] == "greenhouse":
        return fetch_greenhouse(fetch, src["board"])
    return fetch_work24(fetch, src.get("keyword", ""))


def source_label(source: str) -> str:
    return f"Greenhouse · {source.split(':', 1)[1]}" if source.startswith("greenhouse:") else "고용24" if source == "work24" else source


# ───────────────────────── 공고 읽기(규칙) ─────────────────────────
TALENT = re.compile(r"talent\s*(pool|community|network)|general\s*(application|interest)|future\s*opportunit|open\s*application|"
                    r"expression\s*of\s*interest|join\s*our\s*talent|인재\s*풀|인재\s*등록|상시\s*인재", re.I)


def is_talent_pool(title: str, body: str) -> bool:
    """실제 모집 공고가 아니라 지원서를 미리 받아 두는 인재풀(제목 또는 본문 첫머리)."""
    return bool(TALENT.search(title) or TALENT.search(body[:400]))


_EXTRA = ["Go", "Golang", "Rust", "Ruby", "Rails", "PHP", "Scala", "GraphQL", "Redis", "Kafka", "Terraform", "GCP", "Azure", "Linux", "Spark",
          "Airflow", "MongoDB", "Elasticsearch", "gRPC", "Unity", "SwiftUI", "Jest", "Redux", "Webpack", "Vite", "Express", "NestJS", "Pandas",
          "NumPy", "Storybook", "Cypress", "Playwright", "LLM", "Tableau", "Excel", "Jira", "Sketch", "Zeplin", "After Effects", "Premiere"]
_SKIP = {"c", "ts", "be", "fe", "next", "node", "뷰", "노드", "react"}  # 한 글자·흔한 낱말은 따로(오탐)
_CASED = {"Go", "REST"}  # 대소문자까지 같을 때만


def _patterns() -> list[tuple[re.Pattern[str], str]]:
    keys = [(k, normalize_skill(k)) for k in _SKILL_ALIASES if k not in _SKIP] + [(k.lower(), k) for k in _EXTRA if k not in _CASED]
    keys += [("react", "React"), ("next.js", "Next.js"), ("node.js", "Node.js"), ("rest api", "REST")]
    pats = []
    for k, name in sorted(set(keys), key=lambda x: -len(x[0])):
        tail = r"(?![A-Za-z0-9+#])" if re.search(r"[A-Za-z]", k) else ""  # 한글 기술명은 뒤 조사 허용
        pats.append((re.compile(rf"(?<![A-Za-z0-9가-힣.+#]){re.escape(k)}{tail}", re.I), name))
    for k in _CASED:
        pats.append((re.compile(rf"(?<![A-Za-z0-9.]){k}(?![A-Za-z0-9-])"), k))
    return pats


PATS = _patterns()
REQ_HEAD = re.compile(r"자격\s*요건|지원\s*자격|필수\s*(요건|사항|역량|조건)?|요구\s*(사항|역량)|requirements?|qualifications?|what\s+you('|’)?ll\s+need|"
                      r"what\s+we('|’)?re\s+looking\s+for|you(('|’)?ll)?\s+(have|bring|should)|must[\s-]have|minimum|basic\s+qual|about\s+you|skills", re.I)
PREF_HEAD = re.compile(r"우대|preferred|nice[\s-]to[\s-]have|bonus|plus|desired|extra\s+credit|it('|’)?s\s+a\s+plus", re.I)
OTHER_HEAD = re.compile(r"주요\s*업무|담당\s*업무|responsibilit|what\s+you('|’)?ll\s+do|about\s+(the\s+)?(role|team|us|company)|benefits?|복리|혜택|전형|perks|"
                        r"compensation|salary|equal\s+opportunit|our\s+(mission|values)|how\s+\S+\s+supports|please\s+note|hiring\s+guideline|privacy|why\s+join|"
                        r"who\s+we\s+are|채용\s*(안내|절차)|회사\s*소개|팀\s*소개|근무\s*(조건|환경)", re.I)  # 요건 절이 끝나는 제목(팀 소개·채용 안내)
INLINE_PREF = re.compile(r"(is|are|would\s+be)\s+a\s+(plus|bonus)|nice[\s-]to[\s-]have|preferred|우대", re.I)  # 요건 절 안의 ‘… is a plus’ 줄은 우대
CLAUSE_ALT = re.compile(r",\s*or\b|\bor\s+(other|similar|equivalent|related)|또는|혹은", re.I)  # 기술 하나 + 사전에 없는 대안(‘LLM …, or AI 백엔드 경험’)
ROLE_WORDS = [(re.compile(r"front[\s-]?end|프론트|프런트|web\s+(developer|engineer)", re.I), "프론트엔드"),
              (re.compile(r"back[\s-]?end|백엔드|server[\s-]side|서버\s*개발|platform\s+engineer|api\s+engineer", re.I), "백엔드"),
              (re.compile(r"full[\s-]?stack|풀스택", re.I), "풀스택"),
              (re.compile(r"\bios\b|android|mobile|모바일|앱\s*개발", re.I), "모바일"),
              (re.compile(r"data\s+(scien|analy|engineer)|machine\s+learning|\bml\b|데이터|머신\s*러닝|ai\s+engineer", re.I), "데이터"),
              (re.compile(r"design(er)?\b|디자인|디자이너|\bux\b|\bui\b", re.I), "디자인"),
              (re.compile(r"product\s+manag|program\s+manag|기획|\bpm\b|product\s+owner", re.I), "기획")]


def _is_head(ln: str) -> bool:
    ln = ln.strip()  # 짧은 줄, 또는 ‘…이 있으면 좋아요:’처럼 콜론으로 끝나는 안내 줄(긴 우대 안내 문장)
    return (len(ln) <= 60 and not ln.endswith((".", "다.", "요."))) or (len(ln) <= 140 and ln.endswith((":", "：")))


def find_skills(line: str) -> list[str]:
    return list(dict.fromkeys(n for _, _, n in find_spans(line)))  # 원문에 나온 순서(해시 순서와 무관)


GAP_OR = {"or", "and/or", "또는", "혹은", "나", "이나", "/"}
GAP_JOIN = GAP_OR | {"", "on"}  # 기술 사이가 이것뿐이면 한 목록(‘Go, Rust, or Python’, ‘Ruby on Rails’)


def alt_runs(line: str, skills: list[str]) -> list[list[str]]:
    """한 줄의 기술을 나열 단위로 묶는다. 사이에 쉼표·빗금·or만 있고 or(또는)가 하나라도 있으면 ‘이 중 하나’ 한 요건, 아니면 따로."""
    spans = [x for x in find_spans(line) if x[2] in skills]
    runs: list[list[tuple[int, int, str]]] = []
    ors: list[bool] = []
    for sp in spans:
        if runs:
            gap = re.sub(r"[\s,()]+", " ", line[runs[-1][-1][1]:sp[0]]).strip().lower()
            if gap in GAP_JOIN or gap.replace(" ", "") in GAP_JOIN:
                runs[-1].append(sp)
                ors[-1] = ors[-1] or gap in GAP_OR or gap.replace(" ", "") in GAP_OR
                continue
        runs.append([sp])
        ors.append(False)
    out: list[list[str]] = []
    for run, is_or in zip(runs, ors):
        is_or = is_or or (len(run) > 1 and bool(re.match(r"[\s,]*(or|또는|혹은)\b", line[run[-1][1]:], re.I)))  # ‘…, PHP, or Laravel’(끝 대안이 사전 밖)
        names = list(dict.fromkeys(n for _, _, n in run))
        out += [names] if is_or else [[n] for n in names]
    return out


def find_spans(line: str) -> list[tuple[int, int, str]]:
    found, rest = [], line
    for pat, name in PATS:
        m = pat.search(rest)
        if m:
            found.append((m.start(), m.end(), name))
            rest = rest[:m.start()] + " " * (m.end() - m.start()) + rest[m.end():]  # 긴 이름부터 쓰고 지움(JavaScript 안의 Java 중복 없음)
    return sorted(found)


def find_roles(text: str) -> list[str]:
    return [r for pat, r in ROLE_WORDS if pat.search(text)]


DICT_VER = "d7"  # 사전 추출 규칙이 바뀌면 올린다(같은 공고도 요건을 다시 읽음)
TECH_TITLE = re.compile(r"engineer|developer|programmer|software|개발|엔지니어|프로그래머", re.I)


def dict_requirements(title: str, body: str, company: str = "") -> dict[str, Any]:
    """사전 추출: 절 제목(자격 요건·우대·주요 업무)으로 줄을 나누고 각 줄에서 기술 사전에 있는 이름을 찾는다.
    절 제목이 없으면 본문 전체의 기술을 필수로 본다(구분 없음 표시). 역할은 제목에서. 근거는 원문 줄 번호와 문장."""
    sec = None
    has_heads = False
    req: list[dict[str, Any]] = []
    pref: list[dict[str, Any]] = []
    loose: list[dict[str, Any]] = []
    for n, ln in enumerate(body.splitlines(), 1):
        if _is_head(ln):
            if PREF_HEAD.search(ln):
                sec, has_heads = "pref", True
                continue
            if OTHER_HEAD.search(ln):
                sec, has_heads = "other", True
                continue
            if REQ_HEAD.search(ln):
                sec, has_heads = "req", True
                continue
        skills = [s for s in find_skills(ln)  # 회사 이름(예: Figma 채용판의 ‘Figma’)은 기술 요건이 아니다
                  if not (company and re.search(rf"(?<![0-9a-z]){re.escape(s.lower())}(?![0-9a-z])", company.lower()))]
        if not skills:
            continue
        to = req if sec == "req" and not INLINE_PREF.search(ln) else pref if sec in ("req", "pref") else loose
        alt = len(skills) == 1 and bool(CLAUSE_ALT.search(ln))  # 대안이 사전 밖 경험이면 맞췄는지 알 수 없어 ‘확인 필요’
        for run in alt_runs(ln, skills):  # ‘REST, GraphQL or gRPC’ = 셋 중 하나
            to.append({"name": " 또는 ".join(run), "evidence": ln[:200], "line": n, **({"check": True} if alt else {})})
    if not has_heads:
        req, loose = loose, []

    def dedup(xs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        for x in xs:
            seen.setdefault(x["name"], x)  # 처음 나온 줄을 근거로
        return list(seen.values())
    roles = [{"name": r, "evidence": title, "line": 0} for r in find_roles(title)]
    req = [{"name": s, "evidence": title, "line": 0} for s in find_skills(title)
           if not (company and re.search(rf"(?<![0-9a-z]){re.escape(s.lower())}(?![0-9a-z])", company.lower()))] + req  # 제목에 적은 기술은 핵심 요건
    return {"required": dedup(req), "preferred": dedup(pref), "roles": roles, "mentioned": dedup(loose), "sections": has_heads,
            "tech_title": bool(TECH_TITLE.search(title))}


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _date(y: str, m: str, d: str) -> str | None:
    try:
        y4 = int(y) + (2000 if len(y) == 2 else 0)
        return date(y4, int(m), int(d)).isoformat()
    except ValueError:
        return None


def posting_facts(p: RawPosting) -> dict[str, Any]:
    """지원 조건: 마감일(상시면 always), 최소 경력(년), 신입 가능, 원격, 근무지. 못 읽은 항목은 None(화면에 ‘원문 확인’)."""
    text = f"{p.title}\n{p.location or ''}\n{p.body}"
    facts: dict[str, Any] = {"deadline": None, "always": False, "min_years": None, "newcomer": None, "location": p.location,
                             "remote": bool(re.search(r"remote|원격|재택", text, re.I))}
    close = (p.extra or {}).get("close") or ""
    if re.search(r"채용\s*시\s*(까지|마감)|상시\s*채용|수시\s*채용", close + "\n" + text):
        facts["always"] = True
    m = re.search(r"(\d{2,4})[-./](\d{1,2})[-./](\d{1,2})", close)
    if m:
        facts["deadline"] = _date(*m.groups())
    if not facts["deadline"]:
        m = re.search(r"(?:마감|접수\s*기간|지원\s*기한)[^0-9\n]{0,12}(?:\d{4}[.\-/년 ]+\d{1,2}[.\-/월 ]+\d{1,2}\D{1,8})?(\d{4})[.\-/년 ]+(\d{1,2})[.\-/월 ]+(\d{1,2})", text)
        m = m or re.search(r"(?:apply\s+by|deadline|applications?\s+close[sd]?(?:\s+on)?)[:\s]+(\d{4})-(\d{1,2})-(\d{1,2})", text, re.I)
        if m:
            facts["deadline"] = _date(*m.groups())
        else:
            m = re.search(r"(?:apply\s+by|deadline|applications?\s+close[sd]?(?:\s+on)?)[:\s]+([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})", text, re.I)
            if m and m.group(1).lower()[:3] in MONTHS:
                facts["deadline"] = _date(m.group(3), str(MONTHS[m.group(1).lower()[:3]]), m.group(2))
    career = (p.extra or {}).get("career") or ""
    if re.search(r"신입|new\s*grad|entry[\s-]level|junior|intern|인턴|경력\s*무관|관계\s*없음", career + "\n" + text, re.I):
        facts["newcomer"] = True
    yrs = [int(x) for x in re.findall(r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)(?:\s+of)?[^.\n]{0,40}experience", text, re.I)]
    yrs += [int(x) for x in re.findall(r"경력\s*(\d{1,2})\s*년\s*(?:이상|↑)", career + "\n" + text)]
    if yrs:
        facts["min_years"] = min(yrs)
        if facts["newcomer"] is None:
            facts["newcomer"] = False
    return facts


def check_eligibility(facts: dict[str, Any], kind: str, cond: dict[str, Any], today: date) -> list[dict[str, Any]]:
    """추천 점수와 별개의 지원 조건 확인. ok=False면 추천에서 빠지고 이유를 보여 준다. None = 원문 확인 필요."""
    out: list[dict[str, Any]] = []
    if kind == "talent_pool":
        out.append({"key": "kind", "ok": False, "label": "인재풀", "detail": "실제 모집 공고가 아니라 지원서를 미리 받는 인재풀이에요"})
    if facts.get("deadline"):
        d = date.fromisoformat(facts["deadline"])
        out.append({"key": "deadline", "ok": d >= today, "label": f"마감 {facts['deadline']}", "detail": "마감일이 지났어요" if d < today else f"D-{(d - today).days}"})
    elif facts.get("always"):
        out.append({"key": "deadline", "ok": True, "label": "상시 채용", "detail": "채용 시 마감 · 원문 확인"})
    else:
        out.append({"key": "deadline", "ok": None, "label": "마감일 미기재", "detail": "공고에 마감일이 없어요 · 원문에서 확인해 주세요"})
    years = cond.get("career_years")
    if isinstance(years, int) and not isinstance(years, bool):
        need = facts.get("min_years")
        if need is not None:
            out.append({"key": "career", "ok": years >= need, "label": f"경력 {need}년 이상", "detail": f"내 경력 {years}년" + ("" if years >= need else " · 요구 경력보다 짧아요")})
        elif facts.get("newcomer"):
            out.append({"key": "career", "ok": True, "label": "신입 가능", "detail": "경력 요구 없음"})
        else:
            out.append({"key": "career", "ok": None, "label": "경력 조건 미확인", "detail": "원문에서 경력 조건을 찾지 못했어요"})
    locs = [x.strip().lower() for x in cond.get("locations") or [] if str(x).strip()]
    if locs:
        here = (facts.get("location") or "").lower()
        ok = (facts.get("remote") and any(x in ("remote", "원격", "재택") for x in locs)) or any(x in here for x in locs)
        ok = True if ok else (None if not here and not facts.get("remote") else False)  # 근무지를 못 읽었으면 미확인(빼지 않음)
        out.append({"key": "location", "ok": ok, "label": facts.get("location") or "근무지 미기재",
                    "detail": "희망 지역과 맞아요" if ok else ("근무지를 읽지 못했어요 · 원문 확인" if ok is None else f"희망 지역({', '.join(cond['locations'])})이 아니에요")})
    return out
