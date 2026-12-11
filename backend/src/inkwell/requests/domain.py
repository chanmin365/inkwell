"""AI 요청(R13)과 저장한 요청(R14)의 판정 규칙 — 순수 함수.

- RequestIntent: 해석 결과(또는 저장 버튼의 고정 조건)
- match_topic: 주제 근거(통 소속 또는 본문 구간)
- plan_collect / plan_undo: 모으기·되돌리기 계획
- resolve_target: 목적 통 결정(설계서 §9.7 A·A′·B·C·C′·D)
- next_status: RequestRun 상태 전이표(§9.4)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from inkwell.shared.kernel import Conflict, Evidence, Invalid, compact, normalize_name, roll_ref

INTENTS = ("find", "collect", "match")
OWNERSHIP = ("own", "all", "unspecified")


@dataclass(frozen=True)
class RequestIntent:
    """요청의 확정 조건. 실행 시작 때 스냅샷으로 고정된다."""

    intent: str
    query: str = ""
    topic: str | None = None
    ownership: str = "unspecified"  # own(내 작업만) / all(참고 포함·전부) / unspecified
    role_focus: str | None = None
    data_scope: dict[str, Any] = field(default_factory=dict)
    target_roll_id: str | None = None
    target_roll_name: str | None = None
    filters: list[dict[str, Any]] | None = None  # 검색 화면이 보여 준 조건 칩 그대로(목록·요약·모으기가 같은 결과를 쓰도록)

    def validate(self) -> "RequestIntent":
        if self.intent not in INTENTS:
            raise Invalid("지원하지 않는 요청이에요. 찾기·모으기·공고 맞춤만 할 수 있어요")
        if self.ownership not in OWNERSHIP:
            raise Invalid("참여 조건 값이 올바르지 않아요")
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent, "query": self.query, "topic": self.topic, "ownership": self.ownership,
            "role_focus": self.role_focus, "data_scope": self.data_scope,
            "target_roll_id": self.target_roll_id, "target_roll_name": self.target_roll_name,
            **({"filters": self.filters} if self.filters is not None else {}),
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "RequestIntent":
        return RequestIntent(
            intent=d.get("intent", "find"), query=d.get("query") or "", topic=d.get("topic"),
            ownership=d.get("ownership") or "unspecified", role_focus=d.get("role_focus"),
            data_scope=dict(d.get("data_scope") or {}), target_roll_id=d.get("target_roll_id"),
            target_roll_name=d.get("target_roll_name"),
            filters=list(d["filters"]) if isinstance(d.get("filters"), list) else None,
        )


# ───────────────────────── 주제 일치 ─────────────────────────
@dataclass(frozen=True)
class TopicRollMembership:
    roll_name: str
    roll_keywords: tuple[str, ...]
    state: str


@dataclass(frozen=True)
class SegmentText:
    segment_id: str
    version_id: str
    text: str
    locator: Any  # Locator


def topic_terms(topic: str, aliases: Iterable[str] = ()) -> list[str]:
    """주제 정규명과 별칭. ‘학교 축제’ → [‘학교축제’, 별칭…]."""
    terms = [compact(topic)] + [compact(a) for a in aliases]
    return [t for t in dict.fromkeys(terms) if t]


def match_topic(topic: str, aliases: Iterable[str], memberships: Iterable[TopicRollMembership], segments: Iterable[SegmentText]) -> tuple[bool, Evidence | None, str]:
    """주제 통 소속(excluded 제외) 또는 본문 구간이 정규명·별칭과 일치하면 True.

    반환: (일치, 근거, 사유 문구). 소속으로 맞으면 그 통 이름을, 구간으로 맞으면 위치를 근거로 남긴다.
    """
    terms = topic_terms(topic, aliases)
    names = {normalize_name(t) for t in [topic, *aliases]}
    via_roll = None
    for m in memberships:
        if m.state == "excluded":
            continue
        if normalize_name(m.roll_name) in names or any(normalize_name(k) in names for k in m.roll_keywords):
            via_roll = m.roll_name
            break
    for s in segments:
        c = compact(s.text)
        if any(t in c for t in terms):
            return True, Evidence(s.version_id, s.locator, s.text[:120], s.segment_id), (f"{roll_ref(via_roll)} 소속 · 본문 일치" if via_roll else "본문 일치")
    if via_roll:
        return True, None, f"{roll_ref(via_roll)} 소속"
    return False, None, "주제 근거 없음"


# ───────────────────────── 모으기 계획 ─────────────────────────
@dataclass(frozen=True)
class Candidate:
    """평가가 끝난 후보 한 건. reasons_out이 비어 있으면 담을 수 있다."""

    document_id: str
    version_id: str
    title: str
    topic_ok: bool = True
    topic_evidence: Evidence | None = None
    ownership: str = "review"  # own / review / reference
    ownership_evidence: Evidence | None = None
    analyzed: bool = True
    in_trash: bool = False
    version_changed: bool = False
    participation_revoked: bool = False


@dataclass
class CollectPlan:
    add: list[Candidate] = field(default_factory=list)
    already: list[Candidate] = field(default_factory=list)
    excluded: list[tuple[Candidate, str]] = field(default_factory=list)  # (후보, 사유 코드)
    unprocessed: list[Candidate] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.add) + len(self.already) + len(self.excluded)


EXCLUDE_LABELS = {
    "trash": "휴지통",
    "excluded_here": "이 통에서 뺀 자료",
    "version_changed": "버전 변경",
    "participation_revoked": "참여 확인 철회",
    "no_ownership": "참여 근거 없음",
    "no_topic": "주제 근거 없음",
}


def plan_collect(candidates: Iterable[Candidate], require_own: bool, target_states: dict[str, str]) -> CollectPlan:
    """모으기 계획. 기존 소속을 빼지 않고, 이 통에서 excluded인 자료는 다시 넣지 않는다.

    target_states: 대상 통의 document_id → state.
    결과 ‘추가 X · 이미 담김 Y · 제외 Z’에서 X+Y+Z = N(분석 대기는 따로 센다).
    """
    plan = CollectPlan()
    for c in candidates:
        if c.in_trash:
            plan.excluded.append((c, "trash"))
        elif target_states.get(c.document_id) == "excluded":
            plan.excluded.append((c, "excluded_here"))
        elif c.version_changed:
            plan.excluded.append((c, "version_changed"))
        elif not c.analyzed:
            plan.unprocessed.append(c)
        elif not c.topic_ok:
            plan.excluded.append((c, "no_topic"))
        elif require_own and c.participation_revoked:
            plan.excluded.append((c, "participation_revoked"))
        elif require_own and c.ownership != "own":
            plan.excluded.append((c, "no_ownership"))
        elif target_states.get(c.document_id) in ("auto", "confirmed"):
            plan.already.append(c)
        else:
            plan.add.append(c)
    return plan


def scope_question_needed(own_ids: set[str], all_ids: set[str], ownership: str) -> bool:
    """‘전부/내 작업만’을 물을지: 참여 조건이 없고 두 범위의 결과가 다를 때만(R13)."""
    return ownership == "unspecified" and own_ids != all_ids


# ───────────────────────── 되돌리기 계획 ─────────────────────────
@dataclass(frozen=True)
class RunChange:
    membership_id: str
    roll_id: str
    document_id: str
    created_revision: int


@dataclass(frozen=True)
class CurrentMembership:
    membership_id: str
    state: str
    origin: str
    origin_run_id: str | None
    revision: int


@dataclass
class UndoPlan:
    remove: list[str]
    skipped: int


def plan_undo(run_id: str, changes: Iterable[RunChange], current: dict[str, CurrentMembership]) -> UndoPlan:
    """경위=이 실행, 상태=auto, revision이 생성 때와 같은 소속만 지운다(§3.3 규칙 2).

    이미 지워진 소속은 다시 세지 않으므로 두 번 불러도 결과가 같다.
    """
    remove: list[str] = []
    skipped = 0
    for ch in changes:
        cur = current.get(ch.membership_id)
        if cur is None:
            continue
        if cur.origin == "request" and cur.origin_run_id == run_id and cur.state == "auto" and cur.revision == ch.created_revision:
            remove.append(ch.membership_id)
        else:
            skipped += 1
    return UndoPlan(remove, skipped)


# ───────────────────────── 목적 통 결정 (§9.7) ─────────────────────────
@dataclass(frozen=True)
class RollRef:
    roll_id: str
    name: str
    kind: str
    deleted: bool = False
    count: int = 0
    created_at: str = ""


@dataclass
class TargetDecision:
    """결정 결과. roll_id가 있으면 그 통, create_name이 있으면 첫 추가 때 새 통, choice면 needs_input."""

    roll_id: str | None = None
    create_name: str | None = None
    choice: dict[str, Any] | None = None


def short_purpose_name(intent: RequestIntent) -> str:
    """이름을 생략한 목적에서 짧은 통 이름을 만든다. 예: 학교 축제 + 내 작업 → ‘학교 축제 내 작업물’."""
    base = (intent.topic or intent.query or "모은 자료").strip()
    if intent.role_focus:
        base = f"{base} {intent.role_focus}".strip()
    suffix = "내 작업물" if intent.ownership == "own" else "자료"
    if base.endswith(suffix):
        return base[:40]
    return f"{base} {suffix}"[:40]


def resolve_target(intent: RequestIntent, rolls: Iterable[RollRef], bound_roll_id: str | None = None) -> TargetDecision:
    """목적 통은 항상 ID로 찾고, 이름은 후보 제시에만 쓴다. 대상은 purpose 통뿐이다."""
    rolls = list(rolls)
    by_id = {r.roll_id: r for r in rolls}
    rid = intent.target_roll_id or bound_roll_id
    if rid:
        r = by_id.get(rid)
        if r and not r.deleted and r.kind == "purpose":
            return TargetDecision(roll_id=rid)  # D: 이름만 바뀌어도 같은 ID
        same = [x for x in rolls if not x.deleted and x.kind == "purpose" and r is not None and normalize_name(x.name) == normalize_name(r.name)]
        return TargetDecision(choice={  # B: 삭제된 통
            "kind": "target_deleted",
            "message": f"{roll_ref(r.name) if r else '저장한 통'}이 없어졌어요",
            "options": [{"id": f"use:{x.roll_id}", "label": f"{roll_ref(x.name)}에 담기", "roll_id": x.roll_id} for x in same]
            + [{"id": "create", "label": "새 통 만들기"}, {"id": "results_only", "label": "결과만 보기"}, {"id": "cancel", "label": "취소"}],
        })
    name = intent.target_roll_name or short_purpose_name(intent)
    norm = normalize_name(name)
    purpose = [r for r in rolls if not r.deleted and r.kind == "purpose" and normalize_name(r.name) == norm]
    topic = [r for r in rolls if not r.deleted and r.kind == "topic" and normalize_name(r.name) == norm]
    if len(purpose) == 1:
        return TargetDecision(roll_id=purpose[0].roll_id)
    if len(purpose) >= 2:  # C: 이름 중복
        return TargetDecision(choice={
            "kind": "target_ambiguous",
            "message": f"‘{name}’ 이름의 통이 {len(purpose)}개예요. 어느 통에 담을까요?",
            "options": [{"id": f"use:{r.roll_id}", "label": f"{r.name} · {r.count}개 · {r.created_at[:10]}", "roll_id": r.roll_id} for r in purpose]
            + [{"id": "create", "label": "새 통 만들기"}, {"id": "cancel", "label": "취소"}],
        })
    if topic and intent.target_roll_name:  # C′: topic 통과만 같은 이름
        return TargetDecision(choice={
            "kind": "target_is_topic",
            "message": f"‘{name}’은 주제 통이라 모으기 대상이 아니에요",
            "options": [{"id": "create", "label": f"같은 이름의 목적 통 새로 만들기"}, {"id": "rename", "label": "다른 이름"}, {"id": "cancel", "label": "취소"}],
        })
    return TargetDecision(create_name=name)  # A: 첫 추가 때 새 통


# ───────────────────────── 실행 상태 전이 (§9.4 공식 상태표) ─────────────────────────
_TRANSITIONS = {
    "queued": {"running", "cancelled"},
    "running": {"needs_input", "succeeded", "failed", "cancelled"},
    "needs_input": {"running", "cancelled"},
    "succeeded": set(),
    "failed": set(),
    "cancelled": set(),
}


def next_status(current: str, target: str, cancel_requested: bool = False) -> str:
    """상태 전이 검사. running+cancel_requested는 cancelled로만 갈 수 있다."""
    if cancel_requested and current == "running" and target not in ("cancelled",):
        raise Conflict("취소 요청된 실행은 취소로만 끝날 수 있어요")
    if target not in _TRANSITIONS.get(current, set()):
        raise Conflict(f"{current} 상태에서 {target}(으)로 바꿀 수 없어요")
    return target


def cancel_outcome(status: str) -> tuple[str, bool]:
    """취소 API의 결과: (새 상태, cancel_requested). succeeded면 Conflict(‘이미 끝났어요 · 되돌리기’)."""
    if status in ("queued", "needs_input"):
        return "cancelled", False
    if status == "running":
        return "running", True
    if status == "cancelled":
        return "cancelled", False
    raise Conflict("이미 끝났어요 · 되돌리기를 쓸 수 있어요", status=status)
