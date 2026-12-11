"""공고 맞춤(R12)의 판정 규칙 — 순수 함수만 둔다(원칙 5).

- normalize_skill / normalize_role: 표기 정규화(JS=JavaScript, ‘UI 디자인’→디자인)
- build_requirements: 필수·우대 중복 제거, ‘A 또는 B’ 대안 묶음
- judge_ownership: own / review / reference 판정과 근거
- score_posting / is_recommended: 80·20 점수식, 기준점 ‘초과’ 판정(Fraction)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Iterable

from inkwell.shared.kernel import NeedsInput, normalize_name

# ───────────────────────── 기술·역할 정규화 ─────────────────────────
_SKILL_ALIASES: dict[str, str] = {
    "js": "JavaScript", "javascript": "JavaScript", "자바스크립트": "JavaScript", "ecmascript": "JavaScript",
    "ts": "TypeScript", "typescript": "TypeScript", "타입스크립트": "TypeScript",
    "react": "React", "reactjs": "React", "react.js": "React", "리액트": "React",
    "vue": "Vue", "vuejs": "Vue", "vue.js": "Vue", "뷰": "Vue",
    "next": "Next.js", "nextjs": "Next.js", "next.js": "Next.js",
    "node": "Node.js", "nodejs": "Node.js", "node.js": "Node.js", "노드": "Node.js",
    "docker": "Docker", "도커": "Docker", "kubernetes": "Kubernetes", "k8s": "Kubernetes",
    "figma": "Figma", "피그마": "Figma", "photoshop": "Photoshop", "포토샵": "Photoshop",
    "illustrator": "Illustrator", "일러스트레이터": "Illustrator",
    "python": "Python", "파이썬": "Python", "java": "Java", "자바": "Java",
    "spring": "Spring", "스프링": "Spring", "springboot": "Spring", "kotlin": "Kotlin", "코틀린": "Kotlin",
    "swift": "Swift", "flutter": "Flutter", "플러터": "Flutter", "dart": "Dart",
    "sql": "SQL", "mysql": "MySQL", "postgresql": "PostgreSQL", "postgres": "PostgreSQL",
    "git": "Git", "github": "GitHub", "aws": "AWS", "css": "CSS", "html": "HTML",
    "tailwind": "Tailwind CSS", "tailwindcss": "Tailwind CSS", "fastapi": "FastAPI", "django": "Django",
    "opencv": "OpenCV", "pytorch": "PyTorch", "tensorflow": "TensorFlow", "c++": "C++", "cpp": "C++", "c": "C",
}

_ROLE_ALIASES: dict[str, str] = {
    "프론트엔드": "프론트엔드", "프런트엔드": "프론트엔드", "frontend": "프론트엔드", "fe": "프론트엔드",
    "웹프론트엔드": "프론트엔드", "프론트엔드개발": "프론트엔드", "프론트엔드개발자": "프론트엔드", "프론트": "프론트엔드",
    "백엔드": "백엔드", "backend": "백엔드", "be": "백엔드", "서버": "백엔드", "백엔드개발": "백엔드", "백엔드개발자": "백엔드",
    "디자인": "디자인", "ui디자인": "디자인", "ux디자인": "디자인", "uiux디자인": "디자인", "uiux": "디자인",
    "프로덕트디자인": "디자인", "프로덕트디자이너": "디자인", "디자이너": "디자인", "ui디자이너": "디자인",
    "웹디자인": "디자인", "시각디자인": "디자인", "포스터디자인": "디자인", "productdesign": "디자인",
    "기획": "기획", "서비스기획": "기획", "pm": "기획", "기획자": "기획",
    "데이터분석": "데이터", "데이터": "데이터", "ml": "데이터", "머신러닝": "데이터",
    "모바일": "모바일", "앱개발": "모바일", "안드로이드": "모바일", "ios": "모바일",
    "풀스택": "풀스택", "fullstack": "풀스택",
}


_KO_TAIL = re.compile(r"^(.*?[A-Za-z][A-Za-z0-9.+#/\- ]*?)\s+[가-힣][가-힣\s·]*(?:경험|능력|역량|이해|지식|숙련|가능자|가능)$")


def normalize_skill(raw: str) -> str:
    """기술 표기 하나를 정규명으로. 모르는 표기는 원문 대소문자를 살려 돌려준다.
    ‘REST API 연동 경험’·‘Git 사용 능력’처럼 영문 기술명 뒤의 한글 설명은 떼고 기술명만(원문 문장은 근거에 남는다)."""
    raw = raw.strip()
    m = _KO_TAIL.match(raw)
    if m:
        raw = m.group(1).strip()
    key = re.sub(r"\s+", "", raw.lower())
    return _SKILL_ALIASES.get(key, raw)


def normalize_role(raw: str) -> str:
    key = normalize_name(raw).replace("·", "")
    return _ROLE_ALIASES.get(key, raw.strip())


def skill_key(raw: str) -> str:
    return normalize_skill(raw).lower()


# ───────────────────────── 요건 만들기 ─────────────────────────
@dataclass(frozen=True)
class Requirement:
    """요건 하나. 대안(‘React 또는 Vue’)은 options에 여러 개, 하나만 충족해도 1건."""

    options: frozenset[str]  # skill_key 집합
    label: str
    evidence: str = ""  # 공고 원문에서 필수/우대 구분 근거 문장


@dataclass(frozen=True)
class Requirements:
    required: tuple[Requirement, ...]
    preferred: tuple[Requirement, ...]
    roles: tuple[str, ...]  # 정규화된 역할

    @property
    def empty(self) -> bool:
        return not self.required and not self.preferred and not self.roles


def _split_alternatives(item: str) -> list[str]:
    # ‘or’는 낱말일 때만(‘Cursor’, ‘Vector’ 안의 or로 자르지 않음)
    return [p for p in re.split(r"\s*(?:또는|(?<![A-Za-z])or(?![A-Za-z])|/|\|)\s*", item) if p.strip()]


def build_requirements(required: Iterable[str | dict], preferred: Iterable[str | dict], roles: Iterable[str]) -> Requirements:
    """추출값을 정규화한다. 필수·우대에 모두 있으면 필수 한 건만(R12-1, T28)."""

    def mk(items: Iterable[str | dict]) -> list[Requirement]:
        out: list[Requirement] = []
        seen: set[frozenset[str]] = set()
        for it in items:
            text = it if isinstance(it, str) else str(it.get("name", ""))
            ev = "" if isinstance(it, str) else str(it.get("evidence", ""))
            opts = frozenset(skill_key(p) for p in _split_alternatives(text))
            if not opts or opts in seen:
                continue
            seen.add(opts)
            label = " 또는 ".join(normalize_skill(p) for p in _split_alternatives(text))
            out.append(Requirement(opts, label, ev))
        return out

    req = mk(required)
    req_keys = set().union(*[r.options for r in req]) if req else set()
    pref = [p for p in mk(preferred) if not (p.options & req_keys)]
    role_list: list[str] = []
    for r in roles:
        n = normalize_role(r)
        if n and n not in role_list:
            role_list.append(n)
    return Requirements(tuple(req), tuple(pref), tuple(role_list))


# ───────────────────────── 참여(자격) 판정 ─────────────────────────
@dataclass(frozen=True)
class SkillClaim:
    """파일에서 추출한 기술 하나. status: used(실제 사용) / considered(도입 검토) / other(남이 담당)."""

    name: str
    status: str
    mine: bool | None  # 내 담당 부분인지(팀 문서). None = 알 수 없음
    segment_id: str | None = None
    quote: str = ""


@dataclass(frozen=True)
class RoleClaim:
    name: str
    mine: bool | None
    segment_id: str | None = None
    quote: str = ""


@dataclass(frozen=True)
class VersionProfile:
    """버전 하나의 AI 추출 결과(어댑터에서 스키마 검증 후 도메인 타입으로 변환됨)."""

    version_id: str
    ownership: str  # own / review / reference (모델 제안)
    ownership_segment_id: str | None = None
    ownership_quote: str = ""
    skills: tuple[SkillClaim, ...] = ()
    roles: tuple[RoleClaim, ...] = ()
    topics: tuple[str, ...] = ()


@dataclass(frozen=True)
class Participation:
    """사용자가 남긴 참여 확인. confirmed=False는 ‘내 작업 아님’ 확인, revoked는 철회."""

    version_id: str
    confirmed: bool
    note: str = ""
    segment_id: str | None = None
    quote: str = ""
    revoked: bool = False


@dataclass(frozen=True)
class OwnershipVerdict:
    verdict: str  # own / review / reference
    reason: str
    segment_id: str | None = None
    quote: str = ""
    by_user: bool = False


def judge_ownership(profile: VersionProfile | None, participation: Participation | None) -> OwnershipVerdict:
    """R12 추천 자격. 경로·파일명·저장 행위로는 own을 주지 않는다.

    - 사용자 참여 확인(철회되지 않음)이 근거(구절 또는 메모)와 함께 있으면 그 판정이 우선.
    - 모델이 own이라 해도 원문 근거 구간이 없으면 review(확인 후보)로 낮춘다.
    """
    if participation and not participation.revoked:
        if participation.confirmed and (participation.note.strip() or participation.segment_id):
            return OwnershipVerdict("own", "사용자 참여 확인", participation.segment_id, participation.quote or participation.note, True)
        if not participation.confirmed:
            return OwnershipVerdict("reference", "사용자가 내 작업이 아니라고 확인", participation.segment_id, participation.note, True)
    if profile is None:
        return OwnershipVerdict("review", "분석 대기")
    if profile.ownership == "own":
        if profile.ownership_segment_id:
            return OwnershipVerdict("own", "본인 작성·담당 원문", profile.ownership_segment_id, profile.ownership_quote)
        return OwnershipVerdict("review", "본인 근거 구간 없음")
    if profile.ownership == "reference":
        return OwnershipVerdict("reference", "타인 작성 자료·교안·스크랩", profile.ownership_segment_id, profile.ownership_quote)
    return OwnershipVerdict("review", "참여 주체를 확인할 수 없음", profile.ownership_segment_id, profile.ownership_quote)


def counted_claims(profile: VersionProfile | None, verdict: OwnershipVerdict, participation: Participation | None) -> tuple[list[SkillClaim], list[RoleClaim]]:
    """점수에 쓸 기술·역할. 실제 사용(used)이면서 내 담당인 것만(‘도입 검토’, ‘남이 담당’ 제외).

    사용자 확인으로 own이 된 팀 문서는 확인한 구간·메모에 걸린 기술만 센다
    (‘사용자 확인만으로 기술 점수까지 만점으로 바뀌지 않는다’, R12-4).
    """
    if profile is None or verdict.verdict != "own":
        return [], []
    if verdict.by_user and participation is not None:
        note = (participation.note + " " + participation.quote).lower()

        def hit(seg: str | None, name: str) -> bool:
            return (seg is not None and seg == participation.segment_id) or (name.lower() in note) or (normalize_skill(name).lower() in note)

        skills = [s for s in profile.skills if s.status == "used" and s.mine is not False and hit(s.segment_id, s.name)]
        roles = [r for r in profile.roles if r.mine is not False and hit(r.segment_id, r.name)]
        return skills, roles
    skills = [s for s in profile.skills if s.status == "used" and s.mine is True]
    roles = [r for r in profile.roles if r.mine is True]
    return skills, roles


# ───────────────────────── 점수·추천 ─────────────────────────
@dataclass(frozen=True)
class Score:
    total: Fraction
    skill: Fraction
    role: int
    no_skill_axis: bool
    no_role_axis: bool
    matched_required: tuple[str, ...] = ()
    matched_preferred: tuple[str, ...] = ()
    matched_role: str | None = None

    def display(self, threshold: int | None = None) -> str:
        """화면 표시. 기준과 같게 보이는데 판정이 다르면 소수 자릿수를 늘린다(R12)."""
        for digits in (0, 1, 2, 4):
            s = f"{float(self.total):.{digits}f}"
            if threshold is None or Fraction(s) != threshold or self.total == threshold:
                return s
        return f"{float(self.total):.6f}"


def _hits(r: Requirement, have: set[str]) -> bool:
    """요건 충족: 기술명이 같거나, 실제 공고처럼 요건이 문장(‘Claude Code, Codex, Cursor 등 AI 기반 개발도구 경험’)이면
    내 기술명이 그 문장 안에 낱말로 들어 있을 때(‘Java’가 ‘JavaScript’에, ‘Go’가 ‘Google’에 걸리지 않게 영문·숫자 경계 확인)."""
    if r.options & have:
        return True
    if not re.search(r"[가-힣,]", r.label):  # ‘React Native’ 같은 기술명 요건은 정확히 같을 때만(React로 충족 X)
        return False
    ocr = lambda t: re.sub(r"(?<![A-Za-z])Al(?![A-Za-z])", "AI", t)  # 이미지 공고 OCR이 ‘AI’를 ‘Al’(소문자 L)로 읽는 경우
    text = " / ".join([ocr(r.label).lower(), *sorted(ocr(o) for o in r.options)])
    return any(len(h) >= 2 and re.search(rf"(?<![0-9a-z]){re.escape(h)}(?![0-9a-z])", text) for h in have)


def score_posting(req: Requirements, skills: Iterable[str], roles: Iterable[str]) -> Score:
    """R12-2 점수식. 빠진 축의 점수를 다른 축에 옮기지 않는다. 둘 다 없으면 NeedsInput."""
    if req.empty:
        raise NeedsInput("역할이나 기술 요건을 추가해 주세요")
    have = {skill_key(s) for s in skills}
    have_roles = {normalize_role(r) for r in roles}
    m_req = [r.label for r in req.required if _hits(r, have)]
    m_pref = [r.label for r in req.preferred if _hits(r, have)]
    denom = Fraction(len(req.required)) + Fraction(1, 2) * len(req.preferred)
    if denom == 0:
        skill = Fraction(0)
    else:
        skill = Fraction(80) * (Fraction(len(m_req)) + Fraction(1, 2) * len(m_pref)) / denom
    matched_role = next((r for r in req.roles if r in have_roles), None)
    role = 20 if matched_role else 0
    return Score(skill + role, skill, role, denom == 0, not req.roles, tuple(m_req), tuple(m_pref), matched_role)


def is_recommended(ownership: str, score: Score | Fraction, threshold: int) -> bool:
    """own이고 반올림 전 총점이 기준점을 ‘초과’할 때만 추천(같으면 제외, 개수 제한 없음)."""
    total = score.total if isinstance(score, Score) else score
    return ownership == "own" and total > Fraction(threshold)


def validate_threshold(value: object) -> int:
    """기준점은 0~100 정수. 범위 밖·비정수는 422(T22)."""
    from inkwell.shared.kernel import Invalid

    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        else:
            raise Invalid("기준점은 0~100 사이 정수여야 해요")
    if not 0 <= int(value) <= 100:
        raise Invalid("기준점은 0~100 사이 정수여야 해요")
    return int(value)


def rank_key(document_id: str, score: Score) -> tuple[Fraction, str]:
    """점수 내림차순, 동률은 document_id 오름차순(안정 정렬)."""
    return (-score.total, document_id)


@dataclass
class MissingSkill:
    label: str
    kind: str  # required / preferred
    note: str = "분석한 내 작업 자료에서 근거를 찾지 못함"


def missing_skills(req: Requirements, own_skill_sets: Iterable[Iterable[str]]) -> list[MissingSkill]:
    """미확인 기술: 분석한 own 파일 전체에서 근거가 없는 요건(점수 기준과 무관)."""
    have: set[str] = set()
    for s in own_skill_sets:
        have |= {skill_key(x) for x in s}
    out = [MissingSkill(r.label, "required") for r in req.required if not (r.options & have)]
    out += [MissingSkill(r.label, "preferred") for r in req.preferred if not (r.options & have)]
    return out


@dataclass
class RoleFocusResult:
    keep: bool
    reason: str = ""


def role_focus_ok(focus: str | None, file_roles: Iterable[str], posting_roles: Iterable[str]) -> RoleFocusResult:
    """저장 버튼의 역할 초점: 점수 식은 그대로 두고, 내 담당 역할 근거가 초점과 맞는 파일만 남긴다."""
    if not focus:
        return RoleFocusResult(True)
    f = normalize_role(focus)
    if f not in {normalize_role(r) for r in posting_roles}:
        return RoleFocusResult(False, f"공고에는 {f} 역할이 없어요")
    return RoleFocusResult(f in {normalize_role(r) for r in file_roles})


@dataclass
class FileEvaluation:
    """파일 하나의 평가 결과(공고 결과 picks 한 줄의 도메인 표현)."""

    document_id: str
    version_id: str
    ownership: OwnershipVerdict
    score: Score
    skills: list[SkillClaim] = field(default_factory=list)
    roles: list[RoleClaim] = field(default_factory=list)
