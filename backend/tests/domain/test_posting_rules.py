"""R12 공고 맞춤 판정 규칙 — T22·T28 판정부, 여정 ②의 점수."""
from fractions import Fraction

import pytest

from inkwell.posting.domain import (
    Participation, RoleClaim, SkillClaim, VersionProfile, build_requirements, counted_claims,
    is_recommended, judge_ownership, missing_skills, role_focus_ok, score_posting, validate_threshold,
)
from inkwell.shared.kernel import Invalid, NeedsInput


def test_R12_계산예_React_Docker_역할일치는_68점이다():
    req = build_requirements(["React", "TypeScript"], ["Docker"], ["프론트엔드"])
    s = score_posting(req, ["React", "Docker"], ["프론트엔드"])
    assert s.skill == 48 and s.role == 20 and s.total == 68
    assert is_recommended("own", s, 50) and not is_recommended("own", s, 68)


@pytest.mark.parametrize("threshold,scores,expected", [
    (50, [90, 80, 70, 60, 50, 40], 4),  # T22: 기준 50이면 네 파일만
    (50, [50, 40, 10], 0),               # 최고점이 50이면 0건
    (0, [0, 0], 0),                      # 0에서 0점 제외
    (100, [100, 99], 0),                 # 100에서 전부 제외
])
def test_T22_기준점과_같은_점수는_추천하지_않는다(threshold, scores, expected):
    assert sum(is_recommended("own", Fraction(s), threshold) for s in scores) == expected


@pytest.mark.parametrize("bad", [101, -1, 1.5, "50", None, True])
def test_T22_기준점은_0에서_100_정수만_받는다(bad):
    with pytest.raises(Invalid):
        validate_threshold(bad)


def test_review_자료는_점수가_높아도_추천하지_않는다():
    assert not is_recommended("review", Fraction(100), 50)
    assert not is_recommended("reference", Fraction(100), 50)


def test_T28_JS와_JavaScript가_필수_우대에_겹치면_필수_한_건이다():
    req = build_requirements(["JS", "React"], ["JavaScript", "Docker"], [])
    assert [r.label for r in req.required] == ["JavaScript", "React"]
    assert [r.label for r in req.preferred] == ["Docker"]


def test_대안_요건은_하나만_충족해도_한_번_가산한다():
    req = build_requirements(["React 또는 Vue"], [], [])
    assert len(req.required) == 1
    assert score_posting(req, ["Vue"], []).skill == 80
    assert score_posting(req, ["React", "Vue"], []).skill == 80


def test_T28_역할_미기재_공고는_기술_전부_일치해도_80점():
    req = build_requirements(["React"], [], [])
    s = score_posting(req, ["React"], ["프론트엔드"])
    assert s.total == 80 and s.no_role_axis


def test_T28_기술_미기재_공고는_역할만_일치하면_20점():
    req = build_requirements([], [], ["프론트엔드"])
    s = score_posting(req, [], ["프론트엔드"])
    assert s.total == 20 and s.no_skill_axis and not is_recommended("own", s, 50)


def test_T28_둘_다_없으면_NeedsInput():
    with pytest.raises(NeedsInput):
        score_posting(build_requirements([], [], []), ["React"], ["프론트엔드"])


def test_여정2_공고A와_공고B_점수():
    a = build_requirements(["React", "Figma"], ["TypeScript"], ["프론트엔드", "UI 디자인"])
    assert score_posting(a, ["React"], ["프론트엔드"]).total == 52
    assert score_posting(a, ["Figma"], ["UI 디자인"]).total == 52
    b = build_requirements(["Figma"], [], ["UI·UX 디자인"])
    assert score_posting(b, ["Figma"], ["포스터 디자인"]).total == 100
    assert score_posting(b, ["React"], ["프론트엔드"]).total == 0


def test_역할초점은_공고에_없는_역할이면_결과를_비운다():
    assert not role_focus_ok("프론트엔드", ["프론트엔드"], ["UI·UX 디자인"]).keep
    assert role_focus_ok("디자인", ["UI 디자인"], ["프로덕트 디자이너"]).keep


def _profile(own="own", seg="s2"):
    return VersionProfile(
        "v1", own, seg, "나는 프론트엔드를 맡았다",
        skills=(SkillClaim("React", "used", True, "s3"), SkillClaim("Docker", "considered", True, "s4"), SkillClaim("Vue", "used", False, "s5")),
        roles=(RoleClaim("프론트엔드", True, "s2"),),
    )


def test_도입검토와_남이_담당한_기술은_개인_경험으로_세지_않는다():
    v = judge_ownership(_profile(), None)
    skills, roles = counted_claims(_profile(), v, None)
    assert [s.name for s in skills] == ["React"] and [r.name for r in roles] == ["프론트엔드"]


def test_원문_근거_없는_own은_확인후보로_낮춘다():
    assert judge_ownership(_profile(seg=None), None).verdict == "review"


def test_사용자_참여확인은_근거가_있어야_own이고_철회하면_원래대로():
    p = _profile("review", None)
    assert judge_ownership(p, Participation("v1", True, note="")).verdict == "review"
    ok = Participation("v1", True, note="React 화면은 내가 만들었다")
    v = judge_ownership(p, ok)
    assert v.verdict == "own" and v.by_user
    skills, _ = counted_claims(p, v, ok)
    assert [s.name for s in skills] == ["React"]  # 메모에 걸린 기술만(만점으로 바뀌지 않음)
    revoked = Participation("v1", True, note="React", revoked=True)
    assert judge_ownership(p, revoked).verdict == "review"


def test_미확인_기술은_own_파일_전체에서_찾는다():
    req = build_requirements(["React", "TypeScript"], ["Docker"], [])
    miss = missing_skills(req, [["React"], ["Docker"]])
    assert [(m.label, m.kind) for m in miss] == [("TypeScript", "required")]


def test_문장형_요건은_안에_든_내_기술명으로_충족한다():
    """실제 공고(2026-12-09): 우대 사항이 문장이라 기술명이 정확히 같지 않아 모든 자료가 0점이던 문제."""
    req = build_requirements([], ["Claude Code, Codex, Cursor 등 AI 기반 개발도구를 활용한 프로덕트 개발 경험", "LLM, AI Agent 등 다양한 AI 기술의 프로덕트 적용 경험"], [])
    s = score_posting(req, ["Cursor", "Python"], [])
    assert s.skill == 40 and len(s.matched_preferred) == 1
    assert score_posting(req, ["Cursor", "LLM"], []).skill == 80
    # 낱말 경계: Java는 JavaScript 문장에, Go는 Google 문장에 걸리지 않는다
    req2 = build_requirements(["JavaScript 실무 경험", "Google Analytics 활용 경험"], [], [])
    assert score_posting(req2, ["Java", "Go"], []).skill == 0
    # ‘or’ 대안 구분은 낱말일 때만: ‘React or Vue’는 둘, ‘Cursor’는 자르지 않는다
    assert build_requirements(["React or Vue"], [], []).required[0].options == {"react", "vue"}
    assert "cursor" in build_requirements(["Cursor"], [], []).required[0].options
    # 이미지 OCR이 AI를 Al로 읽어도 AI 관련 요건으로 본다
    assert score_posting(build_requirements([], ["LLM, Al Agent 등 다양한 Al 기술"], []), ["AI Agent"], []).skill == 80
    # 기술명 요건은 정확히: React는 ‘React Native’ 요건을 채우지 않는다
    assert score_posting(build_requirements(["React Native"], [], []), ["React"], []).skill == 0
