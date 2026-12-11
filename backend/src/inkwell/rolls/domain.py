"""필름통(R11)과 소속의 규칙 — 상태(state)와 경위(origin)를 따로 다룬다(원칙 8).

state : auto(자동) / confirmed(사용자 확정) / excluded(이 통에서 뺌)
origin: classifier(분류기) / user(사용자) / request(요청 실행)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from inkwell.shared.kernel import Invalid

STATES = ("auto", "confirmed", "excluded")
ORIGINS = ("classifier", "user", "request")
KINDS = ("topic", "purpose", "system")


@dataclass(frozen=True)
class MembershipView:
    roll_id: str
    document_id: str
    state: str
    origin: str
    origin_run_id: str | None
    revision: int


def user_set_state(current: MembershipView | None, new_state: str) -> tuple[str, str]:
    """사용자가 소속을 confirmed/excluded로 지정. 반환: (state, origin).

    origin은 처음 만든 주체를 유지한다(제안 출처 보존). 새로 만들면 user.
    """
    if new_state not in ("confirmed", "excluded"):
        raise Invalid("소속 상태는 confirmed 또는 excluded만 지정할 수 있어요")
    if current is None:
        return new_state, "user"
    return new_state, current.origin


@dataclass(frozen=True)
class ClassifierProposal:
    roll_id: str
    document_id: str


@dataclass(frozen=True)
class ReclassifyPlan:
    add: list[tuple[str, str]]  # (roll_id, document_id) 새 auto 소속
    remove: list[str]  # 더 이상 제안되지 않는 classifier·auto 소속의 membership id


def plan_reclassify(existing: Iterable[tuple[str, MembershipView]], proposals: Iterable[ClassifierProposal], topic_roll_ids: set[str],
                    pinned: set[str] = frozenset()) -> ReclassifyPlan:
    """재분류 결과 적용 계획. 자동 소속(classifier·auto)만 갱신한다(R11).

    - confirmed·excluded 소속은 건드리지 않는다(재분류 도중 확정해도 보존, T24).
    - 요청 실행이 만든 소속(origin=request)과 purpose 통은 분류기가 쓰지 않는다.
    """
    # pinned: 사용자가 직접 통·폴더에 담은 자료. AI는 그 자료의 자동 소속을 새로 붙이거나 떼지 않는다(사용자 정리 우선).
    prop = {(p.roll_id, p.document_id) for p in proposals if p.roll_id in topic_roll_ids and p.document_id not in pinned}
    by_key = {(m.roll_id, m.document_id): (mid, m) for mid, m in existing}
    add = [k for k in sorted(prop) if k not in by_key]
    remove = [
        mid
        for (rid, did), (mid, m) in sorted(by_key.items())
        if rid in topic_roll_ids and m.origin == "classifier" and m.state == "auto" and (rid, did) not in prop and did not in pinned
    ]
    return ReclassifyPlan(add, remove)


@dataclass(frozen=True)
class ShelfRoll:
    roll_id: str
    visible_count: int
    last_captured_at: datetime | None


def order_shelf(rolls: Iterable[ShelfRoll], limit: int | None = 5) -> list[ShelfRoll]:
    """홈 선반: 보이는 소속 자료의 최근 Capture 시각 내림차순, 동률은 roll_id 오름차순, 빈 통 제외."""
    xs = [r for r in rolls if r.visible_count > 0]
    xs.sort(key=lambda r: r.roll_id)
    xs.sort(key=lambda r: (r.last_captured_at is None, -(r.last_captured_at.timestamp() if r.last_captured_at else 0)))
    return xs if limit is None else xs[:limit]


def visible_member(state: str) -> bool:
    """통에 컷으로 보이는 소속(excluded 제외)."""
    return state in ("auto", "confirmed")


# ───────── 주제 색(2026-12-08) ─────────
PALETTE_SIZE = 8


def choose_color(used_by_topic: dict[str, int], shelf_colors: list[int]) -> int:
    """새 주제의 색 번호. ① 어떤 주제도 쓰지 않은 색(앞 번호부터) ② 다 쓰였으면 지금 선반에서 덜 겹치는 색
    ③ 그것도 같으면 전체 주제에서 가장 적게 쓰인 색 ④ 그래도 같으면 앞 번호."""
    used = list(used_by_topic.values())
    free = [c for c in range(PALETTE_SIZE) if c not in used]
    if free:
        return free[0]
    return min(range(PALETTE_SIZE), key=lambda c: (shelf_colors.count(c), used.count(c), c))
