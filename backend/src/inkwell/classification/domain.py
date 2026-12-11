"""자동 주제 통 분류(R02-6, R11)와 근거 연결(R05) — 순수 함수.

공통 분류 기준(2026-12-07, 주제별 예외·미리 정한 카테고리 목록 없음):
- 필름통 하나 = 사용자가 다시 찾을 때 고를 **큰 주제 하나**(예: Java, React, 학교 축제).
- 자료마다 **대표 주제 하나**(본문 근거 필수)와 **세부 태그**(장·절 제목, 세부 개념)를 따로 둔다.
  세부 태그는 통을 만들지 않고, 자료에 붙는 태그·검색어로 쓴다.
- 대표 주제가 명확하면 자료 한 건이라도 통을 만든다. 근거가 없거나 제목·파일명 그대로면 미분류.
- 새 통을 만들기 전에 기존 통의 이름·별칭·소속 자료와 비교해 같은 주제면 재사용한다.
  1) 이름·별칭이 같거나 2) 낱말이 포함 관계(‘Java GUI’ ⊃ ‘Java’)이거나
  3) 대표 주제가 기존 통 소속 자료의 세부 태그이고 그 통 이름이 이 자료 본문·태그에도 있으면 같은 통.
- 자동으로 만든 통이 더 좁은 이름이면(‘Java GUI’) 넓은 대표 주제(‘Java’)로 이름을 넓힌다(예전 이름은 별칭).
  사용자가 이름 붙인 통은 이름을 바꾸지 않는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Iterable

from inkwell.shared.kernel import Evidence, compact, normalize_name


@dataclass(frozen=True)
class TopicClaim:
    """자료의 주제 한 개(관계 제안용). main=True가 대표 주제."""
    document_id: str
    topic: str
    evidence: Evidence  # 본문 근거(필수)
    main: bool = False
    title: str = ""


@dataclass(frozen=True)
class DocTopics:
    """분류 입력: 자료 한 건의 대표 주제와 세부 태그."""
    document_id: str
    primary: str | None
    evidence: Evidence | None  # 대표 주제의 본문 근거
    tags: tuple[str, ...] = ()
    titles: str = ""  # 제목·파일명들(줄바꿈 구분)
    text: str = ""  # 본문 일부(통 이름이 본문에 있는지 확인용)
    qualifiers: tuple[str, ...] = ()  # 대표 주제를 한정하는 지역·인물·사례 등(모델이 본문에서 구분, 통 이름에 쓰지 않음)
    field: str = ""  # 넓은 분야(topic_path 첫째, 통 이름으로 쓰지 않음)


@dataclass(frozen=True)
class TopicRoll:
    roll_id: str
    name: str
    keywords: tuple[str, ...]  # 별칭(이 통에 합류한 대표 주제 이름들)
    user_named: bool = False
    members: tuple[str, ...] = ()  # 현재 소속 자료(자동·확정)
    member_tags: tuple[str, ...] = ()  # 소속 자료들의 세부 태그


@dataclass
class RollProposal:
    roll_id: str | None  # 기존 통이면 ID, 새 통이면 None
    name: str
    keywords: list[str]
    reason: str
    example: Evidence
    documents: list[str] = field(default_factory=list)
    rename: str | None = None  # 자동 통 이름을 더 넓은 대표 주제로 넓힐 때


def _norm(t: str) -> str:
    return normalize_name(t)


def same_topic(a: str, b: str) -> bool:
    """낱말 포함 관계면 같은 큰 주제로 본다(‘Java GUI’ ⊃ ‘Java’, ‘학교 축제 부스’ ⊃ ‘학교 축제’).
    부분 겹침(‘React Native’ vs ‘React Hooks’)은 같은 주제로 보지 않는다(모델이 대표 주제를 ‘React’로 주면 합쳐진다)."""
    from inkwell.extraction.domain import topic_tokens
    ta, tb = topic_tokens(a), topic_tokens(b)
    return bool(ta) and bool(tb) and (ta <= tb or tb <= ta)


def _broader(a: str, b: str) -> bool:
    """a가 b보다 넓은 이름인가(낱말이 진부분집합)."""
    from inkwell.extraction.domain import topic_tokens
    ta, tb = topic_tokens(a), topic_tokens(b)
    return bool(ta) and ta < tb


def _words(name: str) -> list[str]:
    """이름의 낱말(소유격 ‘의’ 제거). ‘유럽의 식문화’ → [‘유럽’, ‘식문화’]."""
    out = []
    for w in re.split(r"[\s·_/,()]+", name.strip()):
        w = re.sub(r"(?<=[가-힣]{2})의$", "", w)
        if w:
            out.append(w)
    return out


def _wk(w: str) -> str:
    return compact(w.lower())


_PARTICLE = "(?:은|는|이|가|을|를|의|에|에서|에게|와|과|로|으로|도|만|까지|부터|처럼|보다|이다|입니다)?"


def grounded(name: str, text: str) -> bool:
    """이름의 낱말이 모두 본문에 ‘낱말로’ 있는가(조사는 허용). ‘자바섬’ 안의 ‘자바’처럼 더 긴 낱말의 일부는 근거가 아니다."""
    words = _words(name)
    return bool(words) and all(re.search(rf"(?<![0-9A-Za-z가-힣]){re.escape(w)}{_PARTICLE}(?![0-9A-Za-z가-힣])", text, re.I) for w in words)


def _near(a: str, b: str) -> bool:
    """표기만 조금 다른 같은 이름(‘식문화’ ⊂ ‘음식문화’). 끝(중심 낱말)이 같아야 한다 — ‘라틴아메리카 식문화’의 앞부분 ‘라틴아메리카’는 아님.
    ponytail: 길이 비율 0.6 이상 접미 관계 — ‘유럽 여행’ vs ‘여행’은 아님. 동의어 사전이 필요하면 그때."""
    x, y = _wk(a), _wk(b)
    return bool(x and y) and (x.endswith(y) or y.endswith(x)) and min(len(x), len(y)) >= 0.6 * max(len(x), len(y))


def used_as_modifier(name: str, others: Iterable[str]) -> bool:
    """이 자료의 다른 주제·태그에서 이 이름이 앞쪽 수식어로만 쓰이는가(‘북부 유럽 식생활’의 ‘유럽’). 중심 낱말은 뒤에 온다."""
    k = _wk(name)
    # 앞 낱말의 앞부분도 수식어로 본다(‘식물성 단백질’의 ‘식물’). 중심 낱말이 아니라 파생 수식어의 조각이다.
    return bool(k) and any(_wk(w).startswith(k) for o in others for w in _words(o)[:-1])


def word_fragment(name: str, others: Iterable[str]) -> bool:
    """이 이름이 다른 주제의 앞 낱말의 조각일 뿐인가(‘식물성 단백질’의 ‘식물’). 낱말 전체(‘자바섬 여행’의 ‘자바섬’)는 아님."""
    k = _wk(name)
    return bool(k) and any(_wk(w).startswith(k) and _wk(w) != k for o in others for w in _words(o)[:-1])


def core_topic(d: DocTopics) -> DocTopics:
    """대표 주제에서 한정어(지역·인물·사례)를 떼어 중심 주제만 남긴다. 떼어 낸 한정어는 세부 태그로.
    남는 중심 주제가 본문에 있어야 한다(없으면 원래 이름 유지). 특정 낱말 목록 없이 모델이 본문에서 구분한 한정어만 쓴다."""
    if not d.primary:
        return d
    quals = {_wk(w) for q in d.qualifiers for w in _words(q)} | {_wk(q) for q in d.qualifiers}
    body, p = _wk(d.text), _wk(d.primary)
    if body and p not in body:
        # 모델이 본문에 없는 표기로 답하면(‘음식문화’) 본문에 실제로 쓰인 거의 같은 태그(‘식문화’)를 중심 주제로.
        alt = next((t for t in d.tags if (k := _wk(t)) != p and k not in quals and _near(t, d.primary) and k in body), None)
        if alt:
            d = replace(d, primary=alt, tags=tuple(dict.fromkeys([d.primary, *(t for t in d.tags if t != alt)])))
    if not d.qualifiers:
        return d
    words = _words(d.primary)
    keep = [w for w in words if _wk(w) not in quals]
    if not keep or len(keep) == len(words) or compact(" ".join(keep)) not in compact(d.text):
        return d
    gone = [w for w in words if _wk(w) in quals]
    return replace(d, primary=" ".join(keep), tags=tuple(dict.fromkeys(gone + list(d.tags))))


def shared_head(a: str, a_minor: set[str], a_text: str, b: str, b_minor: set[str], b_text: str, fields: set[str], quals: set[str] = frozenset()) -> str | None:
    """두 대표 주제(또는 통 이름)가 공통 낱말을 갖고, 서로 다른 낱말이 각 자료의 한정어·세부 태그일 때만 공통 낱말을 중심 주제로 본다.
    예: ‘가 지역 X’와 ‘나 지역 X’(가·나가 각 자료의 한정어) → ‘X’. ‘가 지역 Y’는 다른 낱말 Y가 한정어가 아니라 합치지 않는다.
    공통 낱말은 두 본문 모두에 있어야 하고(제목 접미사만 같으면 안 됨), 넓은 분야 이름이면 안 된다(‘개발’·‘공부’ 같은 큰 통 방지)."""
    wa, wb = _words(a), _words(b)
    common = [w for w in wa if _wk(w) in {_wk(x) for x in wb}]
    if not common or len(common) == len(wa) == len(wb):
        return None
    da = [w for w in wa if _wk(w) not in {_wk(x) for x in common}]
    db = [w for w in wb if _wk(w) not in {_wk(x) for x in common}]
    if any(_wk(w) not in a_minor for w in da) or any(_wk(w) not in b_minor for w in db):
        return None
    head = " ".join(common)
    if any(_wk(w) in quals for w in common):
        return None  # 공통 낱말이 지역·인물 같은 한정어면 중심 주제가 아니다(같은 지역의 다른 주제를 묶지 않음)
    if _norm(head) in fields or len(compact(head)) < 2:
        return None
    if compact(head) not in compact(a_text) or compact(head) not in compact(b_text):
        return None
    return head


def assign_rolls(docs: Iterable[DocTopics], rolls: Iterable[TopicRoll]) -> list[RollProposal]:
    """자료마다 대표 주제 하나로 통 하나를 정한다(위 기준). 반환: 통별 제안(기존 통 재사용 또는 새 통)."""
    from inkwell.extraction.domain import is_title_like, topic_tokens

    rolls = sorted(rolls, key=lambda r: (not r.user_named, -len(r.members), r.roll_id))
    docs = [core_topic(d) for d in docs]
    by_doc = {d.document_id: d for d in docs}
    fields = {_norm(d.field) for d in docs if d.field}

    def minor(d: DocTopics) -> set[str]:  # 한정어·세부 태그 낱말(공통 중심 주제 판단용)
        return {_wk(w) for x in (*d.qualifiers, *d.tags) for w in [x, *_words(x)]}

    def roll_minor(r: TopicRoll) -> set[str]:
        return {w for m in r.members if m in by_doc for w in minor(by_doc[m])} | {_wk(w) for t in r.member_tags for w in [t, *_words(t)]}

    def quals_of(ds: Iterable[DocTopics]) -> set[str]:
        return {_wk(w) for d in ds for q in d.qualifiers for w in [q, *_words(q)]}

    def roll_text(r: TopicRoll) -> str:
        return " ".join(by_doc[m].text for m in r.members if m in by_doc)
    out: dict[str, RollProposal] = {}
    new_groups: list[RollProposal] = []
    heads: dict[str, str] = {}  # roll_id → 공통 중심 주제로 넓힐 이름

    def names(r: TopicRoll) -> list[str]:
        return [r.name, *r.keywords]

    def match_in(d: DocTopics, pool: list[TopicRoll]) -> TopicRoll | None:
        p = _norm(d.primary or "")
        # 별칭은 예전에 합류한 대표 주제라, 잘못 합쳐졌던 자료가 자기 별칭에 계속 붙잡히지 않게 통의 다른 자료와 세부 태그가 겹칠 때만 쓴다
        ok = {r.roll_id: d.document_id not in r.members or corroborated(d, r) for r in pool}  # 새 자료(‘자바’→‘Java’ 별칭)는 그대로

        def names(r: TopicRoll) -> list[str]:  # noqa: F811 — 이 자료 기준의 이름 목록
            return [r.name, *r.keywords] if ok[r.roll_id] else [r.name]
        for r in pool:  # 1) 이름·별칭이 같음
            if p in {_norm(x) for x in names(r)}:
                return r
        for r in pool:  # 2) 낱말 포함 관계
            if any(same_topic(d.primary or "", x) for x in names(r)):
                return r
        text = compact(d.text)
        dtags = {_norm(t) for t in d.tags}
        # 4)는 간접 규칙이다. 대표 주제가 본문에 낱말로 있는 자료는 통 자료들과 세부 태그가 하나 더 겹칠 때만 쓴다
        # (실측 12-08: ‘현지 음식’ 태그 하나로 여행기가 ‘음식’ 통에 들어감. Swing 노트는 JPanel 등이 Java 통 자료와 겹친다).
        strong = grounded(d.primary or "", d.text)

        def backed(r: TopicRoll) -> bool:
            return not strong or corroborated(d, r)
        for r in pool:  # 3) 대표 주제가 그 통 자료들의 세부 태그 + 통 이름이 이 자료에도 보임
            pw = _words(d.primary or "")
            ph = {_norm(pw[-1])} if len(pw) > 1 and grounded(pw[-1], d.text) and _wk(pw[-1]) not in quals_of([d]) else set()
            if p in other_tags(d, r) or (ph & other_tags(d, r) and _norm(r.name) in dtags):  # 대표 주제의 끝 낱말도(양방향)
                toks = topic_tokens(r.name)
                if _norm(r.name) in dtags or (toks and all(compact(k) in text for k in toks)):
                    return r
                # 통 이름의 중심 낱말(끝 낱말, ‘라틴아메리카 식문화’의 ‘식문화’)이 이 자료의 세부 태그이고 양쪽 본문에 있으면 같은 통.
                # 서로의 대표 주제가 상대 세부 태그인 셈이라 올린 순서와 무관하게 합쳐진다. 통 이름은 그 중심 낱말로 넓힌다.
                # ponytail: 끝 낱말을 중심으로 보는 건 한국어 어순 기준. ‘Java GUI’ 같은 영어식 이름은 ‘GUI’로 넓어질 수 있음.
                hw = _words(r.name)[-1] if len(_words(r.name)) > 1 else ""
                if (hw and _norm(hw) in dtags and _norm(hw) not in fields and len(compact(hw)) >= 2
                        and grounded(hw, d.text) and grounded(hw, roll_text(r) or d.text) and _wk(hw) not in quals_of([d])):
                    if not r.user_named:
                        heads[r.roll_id] = hw
                    return r
        for r in [x for x in pool if backed(x)]:  # 4) 이 자료의 세부 주제가 기존 통 이름을 더 좁게 쓴 것(세부 ‘Java GUI’ ⊃ 통 ‘Java’)
            # 실측(12-07): 대표 주제를 ‘Swing’으로 답한 자료의 세부 주제에 ‘Java GUI’가 있었는데 ‘Java’ 통과 갈라졌다.
            if any(_broader(x, t) for t in d.tags for x in names(r)):
                return r
        for r in pool:  # 5) 공통 중심 주제: 이미 갈라진 자동 통(‘가 X’, ‘나 X’)도 한정어만 다르면 같은 통(이름은 공통 낱말로 넓힘)
            if r.user_named:
                continue
            for x in names(r):
                h = shared_head(d.primary or "", minor(d), d.text, x, roll_minor(r), roll_text(r), fields,
                                quals_of([d, *(by_doc[m] for m in r.members if m in by_doc)]))
                if h:
                    heads[r.roll_id] = h
                    return r
        return None

    roll_by_id = {r.roll_id: r for r in rolls}

    def other_tags(d: DocTopics, r: TopicRoll) -> set[str]:
        """이 자료를 뺀 통 자료들의 세부 태그. member_tags는 이 자료 자신의 태그도 담고 있어(이미 소속이면) 자기 자신과 맞춰지게 된다."""
        if any(m in by_doc for m in r.members if m != d.document_id):
            return {_norm(t) for m in r.members if m != d.document_id and m in by_doc for t in by_doc[m].tags}
        return set() if d.document_id in r.members else {_norm(t) for t in r.member_tags}

    def corroborated(d: DocTopics, r: TopicRoll) -> bool:
        """통 자료(이 자료 제외)들과 세부 태그가 하나라도 겹치는가. 통 이름·별칭 자체는 세지 않는다."""
        own = {_norm(x) for x in names(r)}
        mine = {_norm(t) for t in d.tags} - own
        theirs = other_tags(d, r)
        pr = out.get(r.roll_id)
        if pr:
            theirs |= {_norm(t) for m in pr.documents if m != d.document_id and m in by_doc for t in by_doc[m].tags}
        others = [m for m in r.members if m != d.document_id] + (pr.documents if pr else [])
        return not others or bool(mine & (theirs - own))

    def match(d: DocTopics) -> TopicRoll | None:
        # 이번 실행에서 이미 고른(넓힌) 통이 같은 주제면 그 통으로(갈라진 두 통이 서로를 엇갈려 고르지 않게, 순서와 무관)
        for pr in out.values():
            nm = pr.rename or pr.name
            if _norm(d.primary or "") == _norm(nm) or same_topic(d.primary or "", nm):
                return roll_by_id[pr.roll_id]
        # 먼저 ‘다른 자료가 들어 있는 통’(또는 사용자가 이름 붙인 통)과 비교한다. 이 자료 혼자 들어 있던 예전 통이
        # 이름이 같다는 이유로 자기 자신을 붙잡아 큰 통과 합쳐지지 못하는 일을 막는다(실측: ‘Swing’ 통에 참고4만).
        shared = [r for r in rolls if r.user_named or any(m != d.document_id for m in r.members)]
        r = match_in(d, shared)
        if r is not None:
            return r
        p = _norm(d.primary or "")  # 없으면 비슷한 이름의 기존 통(비었거나 이 자료뿐) 아이디를 다시 쓴다
        rest = [r for r in rolls if r not in shared]
        return next((r for r in rest if p in {_norm(x) for x in names(r)}), None) or \
            next((r for r in rest if any(same_topic(d.primary or "", x) for x in names(r))), None)

    for d in sorted(docs, key=lambda x: x.document_id):
        if not d.primary or not d.evidence or not _norm(d.primary):
            continue  # 근거 있는 대표 주제가 없으면 미분류
        if any(is_title_like(d.primary, t) for t in d.titles.split("\n") if t.strip()):
            continue  # 제목·파일명을 그대로 통 이름으로 쓰지 않음
        r = match(d)
        if r is not None and not grounded(d.primary, d.text) and not corroborated(d, r):
            # 본문에 없는 이름으로 기존 통에 붙는데(모델이 기존 통 이름에 끌림: ‘자바섬’→‘Java’) 통 자료들과 겹치는 세부 태그도 없으면
            # 본문에 낱말로 있는 이 자료 자신의 주제로 판단한다. 겹치는 태그가 있으면(‘몬스테라’↔‘다육식물’: 분갈이·물주기) 그대로.
            alt = next((t for t in d.tags if _wk(t) not in quals_of([d]) and len(_wk(t)) >= 2 and grounded(t, d.text)), None)
            if alt:
                d = replace(d, primary=alt, tags=tuple(dict.fromkeys([d.primary, *(t for t in d.tags if t != alt)])))
                by_doc[d.document_id] = d
                r = match(d)
        if r is not None:
            pr = out.get(r.roll_id)
            if pr is None:
                pr = out[r.roll_id] = RollProposal(r.roll_id, r.name, list(r.keywords)[:5], "", d.evidence)
            if not r.user_named and _broader(d.primary, pr.rename or r.name):
                pr.rename = d.primary.strip()  # 자동 통을 더 넓은 대표 주제 이름으로
            if not r.user_named and r.roll_id in heads and _broader(heads[r.roll_id], pr.rename or r.name):
                pr.rename = heads[r.roll_id]
            cur = pr.rename or r.name
            if (not r.user_named and _norm(d.primary) != _norm(cur) and _near(d.primary, cur)
                    and grounded(d.primary, d.text) and not grounded(cur, d.text)):
                pr.rename = d.primary.strip()  # 본문에 없는 표기로 만든 자동 통(‘음식문화’)을 본문에 쓰인 이름(‘식문화’)으로
        else:
            pr = next((g for g in new_groups if same_topic(g.name, d.primary)), None)
            if pr is None:  # 같은 실행에서 새로 생기는 통끼리도 공통 중심 주제 규칙
                for g in new_groups:
                    gm = [by_doc[x] for x in g.documents if x in by_doc]
                    h = shared_head(d.primary, minor(d), d.text, g.name, set().union(*(minor(x) for x in gm)), " ".join(x.text for x in gm), fields, quals_of([d, *gm]))
                    if h:
                        pr, pr.name = g, h
                        break
            if pr is None:
                pr = RollProposal(None, d.primary.strip(), [], "", d.evidence)
                new_groups.append(pr)
            elif _broader(d.primary, pr.name):
                pr.name = d.primary.strip()  # 같은 실행에서 더 넓은 이름이 나오면 그 이름으로
        if d.document_id not in pr.documents:
            pr.documents.append(d.document_id)
        if d.primary.strip() not in pr.keywords and len(pr.keywords) < 5:
            pr.keywords.append(d.primary.strip())
    # 기존 자동 통의 자료들이 모두 같은 대표 주제(본문 근거 있음)로 모이면 통 이름도 그 주제로(빠른 분류 때 넓게 붙은 이름 정리)
    # 대표 주제가 한정어만 다르면(‘라틴아메리카 식문화’·‘식문화’) 공통 중심 주제로 본다(shared_head와 같은 조건)
    for pr in out.values():
        r = roll_by_id[pr.roll_id]
        ms = [by_doc[x] for x in pr.documents if x in by_doc]
        if r.user_named or not ms:
            continue
        head: str | None = ms[0].primary.strip()
        for m in ms[1:]:
            if head and _norm(m.primary) != _norm(head):
                head = shared_head(head, minor(ms[0]), ms[0].text, m.primary, minor(m), m.text, fields, quals_of(ms))
        if head and _norm(head) != _norm(pr.rename or pr.name) and _norm(head) not in fields and all(grounded(head, m.text) for m in ms):
            pr.rename = head
    props = list(out.values()) + new_groups
    def ro(word: str) -> str:  # 조사 (으)로: 받침이 있으면(ㄹ 받침 제외) ‘으로’
        ch = word.strip()[-1:] if word.strip() else ""
        if "가" <= ch <= "힣":
            jong = (ord(ch) - 0xAC00) % 28
            return "로" if jong in (0, 8) else "으로"
        return "로"
    for p in props:
        name = p.rename or p.name
        p.reason = (f"{len(p.documents)}개 자료의 대표 주제가 ‘{name}’{ro(name)} 확인돼 함께 묶었어요" if len(p.documents) > 1
                    else f"본문에서 ‘{name}’이(가) 대표 주제로 확인돼 통을 만들었어요")
    return props


@dataclass(frozen=True)
class RelationCandidate:
    source_version_id: str
    target_version_id: str
    relation_type: str  # references(직접 지목) / same_topic(의미 유사 제안)
    origin: str  # explicit / inferred
    source_evidence: Evidence
    target_evidence: Evidence

    def fingerprint(self) -> str:
        return "|".join([self.source_version_id, self.target_version_id, self.relation_type,
                         self.source_evidence.segment_id or "", self.target_evidence.segment_id or ""])


def explicit_references(seg_texts: Iterable[tuple[str, Evidence]], titles: dict[str, tuple[str, Evidence]], own_version: str) -> list[RelationCandidate]:
    """문서가 다른 문서를 제목으로 직접 지목하면 explicit 관계(지목 문구 + 대상 식별 근거)."""
    out = []
    for text, ev in seg_texts:
        c = compact(text)
        for vid, (title, tev) in titles.items():
            t = compact(title)
            if vid != own_version and len(t) >= 4 and t in c:
                out.append(RelationCandidate(own_version, vid, "references", "explicit", ev, tev))
    return out


def inferred_same_topic(claims: Iterable[TopicClaim], version_of: dict[str, str]) -> list[RelationCandidate]:
    """같은 주제 근거를 가진 두 자료를 ‘의미 유사 제안’으로 잇는다(양쪽 발췌 필수)."""
    groups: dict[str, list[TopicClaim]] = {}
    for c in claims:
        groups.setdefault(_norm(c.topic), []).append(c)
    out = []
    seen = set()
    for cs in groups.values():
        cs = sorted(cs, key=lambda c: c.document_id)
        for i in range(len(cs)):
            for j in range(i + 1, len(cs)):
                a, b = cs[i], cs[j]
                if a.document_id == b.document_id:
                    continue
                k = (a.document_id, b.document_id)
                if k in seen:
                    continue
                seen.add(k)
                out.append(RelationCandidate(version_of[a.document_id], version_of[b.document_id], "same_topic", "inferred", a.evidence, b.evidence))
    return out


# ───────── 같은 중심 내용 확인(2026-12-08 사용자 결정) ─────────
# 세부 태그는 후보를 찾는 단서일 뿐이다. 두 자료가 정말 같은 중심 내용(예: 둘 다 식물을 키우고 관리하는 기록)인지는
# 모델이 두 자료의 요약·본문을 함께 읽고 판단한다. 판단 결과는 버전 쌍마다 저장해 다시 분류해도 같은 답을 쓴다.
def tag_pairs(docs: Iterable[DocTopics], group_of: dict[str, str | None], min_shared: int = 2) -> list[tuple[str, str]]:
    """서로 다른 통(또는 미분류)에 있는 두 자료가 세부 태그를 min_shared개 이상 공유하고, 그 태그가 두 본문 모두에 있으면 후보.
    대표 주제 이름·한정어는 세지 않는다(‘유럽’만 같은 여행기와 식문화는 후보가 아님)."""
    ds = [d for d in docs if d.text]

    def keys(d: DocTopics) -> set[str]:
        q = {_wk(w) for x in d.qualifiers for w in [x, *_words(x)]}
        return {_wk(t) for t in d.tags if len(_wk(t)) >= 2 and _wk(t) not in q and _wk(t) != _wk(d.primary or "") and grounded(t, d.text)}
    ks = {d.document_id: keys(d) for d in ds}
    out = []
    for i, a in enumerate(ds):
        for b in ds[i + 1:]:
            ga, gb = group_of.get(a.document_id), group_of.get(b.document_id)
            if ga is not None and ga == gb:
                continue
            shared = {k for k in ks[a.document_id] & ks[b.document_id] if k in _wk(b.text) and k in _wk(a.text)}
            if len(shared) >= min_shared:
                out.append(tuple(sorted((a.document_id, b.document_id))))
    return sorted(out)


def merge_same_center(proposals: list[RollProposal], same: dict[tuple[str, str], str], user_named: set[str]) -> list[RollProposal]:
    """모델이 ‘같은 중심 내용’이라고 확인한 쌍(→ 공통 주제 이름)을 한 통으로. 혼자 있는 쪽만 옮긴다(이미 여러 자료가 모인 통끼리는
    합치지 않음). 둘 다 혼자면 한 통으로 모으고 자동 통 이름을 공통 주제로 바꾼다. 사용자가 이름 붙인 통 이름은 바꾸지 않는다.
    ponytail: 쌍 단위 판단이라 셋 이상이 사슬처럼 이어지는 경우는 순서대로 하나씩 합친다."""
    where = {doc: p for p in proposals for doc in p.documents}
    for (a, b), name in sorted(same.items()):
        pa, pb = where.get(a), where.get(b)
        if pa is None or pb is None or pa is pb:
            continue
        if len(pa.documents) > 1 and len(pb.documents) > 1:
            continue
        keep, move = (pa, pb) if len(pa.documents) > 1 or (len(pb.documents) == 1 and (pa.roll_id or "~") <= (pb.roll_id or "~")) else (pb, pa)
        both_alone = len(keep.documents) == 1
        for doc in move.documents:
            keep.documents.append(doc)
            where[doc] = keep
        move.documents.clear()
        if both_alone and keep.roll_id not in user_named and name:
            if keep.roll_id is None:
                keep.name = name
            else:
                keep.rename = name
            keep.keywords = list(dict.fromkeys([*keep.keywords, move.name]))[:5]
    return [p for p in proposals if p.documents]


def _keys(d: DocTopics) -> set[str]:
    q = {_wk(w) for x in d.qualifiers for w in [x, *_words(x)]}
    return {_wk(t) for t in d.tags if len(_wk(t)) >= 2 and _wk(t) not in q and _wk(t) != _wk(d.primary or "") and grounded(t, d.text)}


def weak_members(docs: Iterable[DocTopics], proposals: list[RollProposal]) -> list[tuple[str, str]]:
    """여러 자료가 모인 통에서 다른 자료들과 본문 근거 세부 태그를 2개 이상 공유하지 않는 자료 → (그 자료, 통의 다른 첫 자료) 쌍.
    태그로 단서가 약한 소속만 모델에게 중심 내용이 같은지 다시 묻는다(잘못 들어간 ‘식물성 단백질 식단’ 같은 경우)."""
    by = {d.document_id: d for d in docs}
    out = []
    for p in proposals:
        ms = sorted(m for m in p.documents if m in by)
        if len(ms) < 2:
            continue
        for m in ms:
            others = [o for o in ms if o != m]
            if not any(len(_keys(by[m]) & _keys(by[o])) >= 2 for o in others):
                out.append(tuple(sorted((m, others[0]))))
    return sorted(set(out))


def split_different(proposals: list[RollProposal], verdicts: dict[tuple[str, str], str | None], by_doc: dict[str, DocTopics]) -> list[RollProposal]:
    """모델이 ‘중심 내용이 다르다’고 한 쌍에서, 통의 다른 자료들과 태그 단서가 약한 쪽을 통에서 빼 자기 대표 주제의 새 통 후보로."""
    where = {doc: p for p in proposals for doc in p.documents}
    out = list(proposals)
    for (a, b), same in sorted(verdicts.items()):
        if same is not None or where.get(a) is None or where.get(a) is not where.get(b):
            continue
        p = where[a]
        rest = lambda m: [o for o in p.documents if o != m]
        weak = [m for m in (a, b) if not any(len(_keys(by_doc[m]) & _keys(by_doc[o])) >= 2 for o in rest(m) if o in by_doc)]
        if len(weak) == 2:  # 두 자료뿐인 통: 대표 주제가 통 이름과 다른 쪽을 뺀다(둘 다 다르면 어느 쪽인지 몰라 그대로)
            weak = [m for m in weak if _norm(by_doc[m].primary or "") != _norm(p.rename or p.name)]
        if len(weak) != 1:
            continue
        m = weak[0]
        p.documents.remove(m)
        d = by_doc[m]
        np_ = next((g for g in out if g is not p and _norm(g.rename or g.name) == _norm(d.primary or "")), None)
        if np_ is None:
            np_ = RollProposal(None, (d.primary or "").strip(), [], f"‘{p.name}’ 통의 다른 자료와 중심 내용이 달라 분리했어요", d.evidence)
            out.append(np_)
        np_.documents.append(m)
        where[m] = np_
    return [p for p in out if p.documents]
