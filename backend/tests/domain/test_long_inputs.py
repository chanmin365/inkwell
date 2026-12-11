"""긴 문서·긴 공고: 마지막 쪽·하단 조건까지 AI에 보내고, 일부만 보냈으면 범위를 남긴다."""
from inkwell.extraction.domain import merge_postings, merge_profiles, plan_chunks, plan_text_windows


def segs(n, size=400):
    return [{"id": f"s{i}", "text": f"{i}번 문단 " + "가" * size} for i in range(n)]


def test_예전_한계를_넘는_문서도_모든_구간이_묶음에_들어간다():
    p = plan_chunks(segs(300))  # 예전: 앞 120개만
    ids = [it["id"] for c in p.chunks for it in c.items]
    assert "s299" in ids and not p.skipped and p.coverage()["ai_segments"] == 300


def test_긴_구간은_잘리지_않고_같은_id로_나뉜다():
    p = plan_chunks([{"id": "big", "text": "앞" * 4000 + "마지막금액 3,500,000원"}])
    joined = "".join(it["text"] for c in p.chunks for it in c.items)
    assert "마지막금액 3,500,000원" in joined


def test_상한을_넘으면_마지막_부분을_반드시_포함하고_빠진_범위를_남긴다():
    p = plan_chunks(segs(2000), max_calls=4)
    ids = {it["id"] for c in p.chunks for it in c.items}
    cov = p.coverage()
    assert "s1999" in ids and "s0" in ids and cov["ai_partial"] and cov["ai_skipped"][0]["from"] > 1


def test_공고_하단_지원조건도_창에_들어가고_합쳐진다():
    text = "회사 소개\n" * 2000 + "지원 조건\n필수: React\n우대: Docker\n"
    wins, cov = plan_text_windows(text)
    assert "필수: React" in wins[-1] and not cov["partial"]
    merged = merge_postings([{"required": [{"name": "React", "evidence": ""}]}, {"required": [{"name": "react", "evidence": ""}], "preferred": [{"name": "Docker", "evidence": ""}]}])
    assert [x["name"] for x in merged["required"]] == ["React"] and merged["preferred"][0]["name"] == "Docker"


def test_아주_긴_공고는_앞과_끝을_보내고_범위를_표시():
    text = "x\n" * 100000 + "하단 조건: 필수 Docker\n"
    wins, cov = plan_text_windows(text)
    assert "하단 조건" in wins[-1] and cov["partial"] and cov["skipped"]


def test_묶음_결과_병합은_own_근거와_뒷부분_요약을_살린다():
    a = {"title": "회고", "summary": "앞 요약", "summary_segment_ids": ["s1"], "topics": [{"name": "축제", "segment_id": "s1"}], "ownership": "review", "skills": [{"name": "Docker", "status": "considered", "mine": None, "segment_id": "s1"}], "roles": []}
    b = {"summary": "총액 3,500,000원", "summary_segment_ids": ["s9"], "topics": [{"name": "축제", "segment_id": "s9"}], "ownership": "own", "ownership_segment_id": "s9", "skills": [{"name": "Docker", "status": "used", "mine": True, "segment_id": "s9"}], "roles": []}
    m = merge_profiles([a, b])
    assert m["ownership"] == "own" and m["ownership_segment_id"] == "s9" and "3,500,000" in m["summary"]
    assert m["skills"][0]["status"] == "used" and len(m["topics"]) == 1
