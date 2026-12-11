"""R13·R14 판정 규칙 — 여정 ①·③, T31–T33, X06–X08의 판정부."""
import pytest

from inkwell.requests.domain import (
    Candidate, CurrentMembership, RequestIntent, RollRef, RunChange, SegmentText, TopicRollMembership,
    cancel_outcome, match_topic, next_status, plan_collect, plan_undo, resolve_target, scope_question_needed,
)
from inkwell.shared.kernel import Conflict, Locator


def seg(i, text):
    return SegmentText(f"s{i}", "v1", text, Locator("block", para=i))


def test_여정1_주제는_소속_또는_본문으로_판정하고_excluded는_쓰지_않는다():
    ok, ev, why = match_topic("학교 축제", [], [TopicRollMembership("학교 축제", (), "auto")], [seg(1, "2026 학교 축제 무대 운영 회고")])
    assert ok and ev.locator.para == 1
    ok, _, _ = match_topic("학교 축제", [], [TopicRollMembership("학교 축제", (), "excluded")], [seg(1, "날씨 앱 회고")])
    assert not ok
    ok, ev, _ = match_topic("학교 축제", [], [], [seg(1, "학교축제 기획 특강")])  # 띄어쓰기 변형
    assert ok


def c(doc, own="own", **kw):
    return Candidate(doc, f"v-{doc}", doc, ownership=own, **kw)


def test_여정1_내_작업만이면_reference는_참여_근거_없음으로_제외():
    plan = plan_collect([c("retro"), c("weather", topic_ok=False), c("lecture", "reference")], True, {})
    assert [x.document_id for x in plan.add] == ["retro"]
    assert sorted((x.document_id, r) for x, r in plan.excluded) == [("lecture", "no_ownership"), ("weather", "no_topic")]


def test_X08_전부로_모으면_reference도_담는다():
    plan = plan_collect([c("lecture", "reference"), c("retro")], False, {})
    assert {x.document_id for x in plan.add} == {"lecture", "retro"}


def test_X07_추가_이미담김_제외의_합은_N이다():
    cands = [c(f"d{i}") for i in range(37)]
    cands[0] = c("d0", in_trash=True)
    plan = plan_collect(cands, True, {"d1": "auto", "d2": "confirmed"})
    assert (len(plan.add), len(plan.already), len(plan.excluded)) == (34, 2, 1) and plan.n == 37


def test_X06_참여확인_철회는_같은_버전이어도_제외():
    plan = plan_collect([c("retro"), c("poster", participation_revoked=True)], True, {})
    assert [x.document_id for x in plan.add] == ["retro"] and plan.excluded[0][1] == "participation_revoked"


def test_이_통에서_뺀_자료는_다시_넣지_않는다():
    plan = plan_collect([c("b")], True, {"b": "excluded"})
    assert plan.excluded[0][1] == "excluded_here"


def test_범위_질문은_두_범위_결과가_다를_때만():
    assert scope_question_needed({"a"}, {"a", "b"}, "unspecified")
    assert not scope_question_needed({"a"}, {"a"}, "unspecified")
    assert not scope_question_needed({"a"}, {"a", "b"}, "own")


def test_여정3_되돌리기는_이_실행이_만든_auto이고_revision_불변인_것만():
    changes = [RunChange("mB", "r10", "B", 1), RunChange("mC", "r10", "C", 1), RunChange("mD", "r10", "D", 1)]
    cur = {
        "mB": CurrentMembership("mB", "auto", "request", "run1", 1),
        "mC": CurrentMembership("mC", "confirmed", "request", "run1", 2),  # 사용자가 확정
        "mD": CurrentMembership("mD", "auto", "request", "run1", 1),
    }
    p = plan_undo("run1", changes, cur)
    assert sorted(p.remove) == ["mB", "mD"] and p.skipped == 1
    del cur["mB"], cur["mD"]  # 두 번째 되돌리기
    p2 = plan_undo("run1", changes, cur)
    assert p2.remove == [] and p2.skipped == 1


def test_목적통_A_이름없으면_첫_추가때_새_통():
    d = resolve_target(RequestIntent("collect", topic="학교 축제", ownership="own"), [])
    assert d.create_name == "학교 축제 내 작업물"


def test_목적통_A_같은_정규명_purpose_통_하나면_재사용():
    d = resolve_target(RequestIntent("collect", target_roll_name="지원용 작업물"), [RollRef("r10", "지원용  작업물", "purpose")])
    assert d.roll_id == "r10"


def test_목적통_B_삭제된_통은_같은_이름이어도_자동으로_쓰지_않는다():
    rolls = [RollRef("r77", "지원 · 디자인", "purpose", deleted=True), RollRef("r90", "지원 · 디자인", "purpose")]
    d = resolve_target(RequestIntent("collect"), rolls, bound_roll_id="r77")
    assert d.roll_id is None and d.choice["kind"] == "target_deleted"
    assert any(o.get("roll_id") == "r90" for o in d.choice["options"])


def test_목적통_C_이름_중복과_C프라임_topic_통():
    rolls = [RollRef("a", "지원", "purpose"), RollRef("b", "지원", "purpose"), RollRef("t", "학교 축제", "topic")]
    assert resolve_target(RequestIntent("collect", target_roll_name="지원"), rolls).choice["kind"] == "target_ambiguous"
    assert resolve_target(RequestIntent("collect", target_roll_name="학교 축제"), rolls).choice["kind"] == "target_is_topic"


def test_목적통_D_이름만_바뀌면_같은_ID():
    d = resolve_target(RequestIntent("collect"), [RollRef("r77", "디자인 지원용", "purpose")], bound_roll_id="r77")
    assert d.roll_id == "r77"


def test_상태표_취소요청된_running은_succeeded로_갈_수_없다():
    with pytest.raises(Conflict):
        next_status("running", "succeeded", cancel_requested=True)
    assert next_status("running", "cancelled", cancel_requested=True) == "cancelled"
    assert cancel_outcome("queued") == ("cancelled", False)
    assert cancel_outcome("running") == ("running", True)
    with pytest.raises(Conflict):
        cancel_outcome("succeeded")
