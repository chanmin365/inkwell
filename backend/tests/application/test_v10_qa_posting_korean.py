"""QA-05 (테스트 하네스의 기술 사전에 REST API가 없어 우대 기술은 Docker로 대신): 한 줄에 나열된 기술은 각각 요건(같은 원문 위치), 역할 원문 위치 연결, OCR 흐린 기술은 확인 대상, 사용자 수정 뒤 재계산."""
import pytest

from inkwell.posting.intake import refine_listed
from support.harness import App

PORT = "QA 오로라 포트폴리오\n\n나는 프론트엔드를 맡아 React와 TypeScript로 화면을 만들고 Docker 연동을 구현했다."
POSTING = "별무리프론트 엔드 개발자 채용\n채용 역할:\n프론트 엔드 개발자\n필수 기술:\nReact, TypeScript\n우대 사항:\nDocker 연동 경험"
# 실제 모델이 낸 오답 형태: 나열 줄에서 React만, 역할 이름은 정규명과 다름
MODEL = {"roles": [{"name": "프론트 엔드 개발자", "evidence": "프론트 엔드 개발자"}],
         "required": [{"name": "React", "evidence": "React, TypeScript"}],
         "preferred": [{"name": "Docker", "evidence": "Docker 연동 경험"}]}


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path, {})
    a.ai.postings = lambda text: MODEL
    return a


def score(app, mid, doc):
    p = {x["document_id"]: x for x in app.c.postings.get(mid)["picks"]}[doc]
    return p["total"], p


def test_나열_분리_역할_위치_텍스트입력_점수(app):
    doc = app.put_file("port.md", PORT.encode())["document_id"]
    app.settle()
    m = app.c.postings.analyze("k1", POSTING)
    app.w.drain(10)
    res = app.c.postings.get(m["match_id"])
    req = {x["name"]: x for x in res["req"]}
    assert set(req) == {"React", "TypeScript"} and req["TypeScript"]["derived"] == "listed"
    assert req["TypeScript"]["source"]["segment_id"] == req["React"]["source"]["segment_id"]  # 같은 원문 줄
    assert [x["name"] for x in res["pref"]] == ["Docker"] and res["pref"][0]["source"]
    assert res["role"][0]["name"] == "프론트엔드" and res["role"][0]["source"]["text"] == "프론트 엔드 개발자"
    total, p = score(app, m["match_id"], doc)
    assert total == "100", p  # 기술 80 + 역할 20


def test_흐린_기술은_확인대상이고_고치면_위치_유지한채_재계산(app):
    raw = {"required": [{"name": "React", "source": {"segment_id": "u1.5"}}],
           "preferred": [{"name": "D0cker 연동 경험", "source": {"segment_id": "u1.7"}}]}
    segs = [{"id": "u1.5", "text": "React, TypeScript", "loc": {}}, {"id": "u1.7", "text": "D0cker 연동 경험", "loc": {}, "unsure": ["D0cker"]}]
    out = refine_listed(raw, segs)
    assert [x["name"] for x in out["required"]] == ["React", "TypeScript"]
    assert out["preferred"][0]["unsure"] == ["D0cker"] and "unsure" not in out["required"][0]
    # 사용자 교정 → 같은 원문 위치, ‘사용자 수정’ 표시, 점수 다시 계산
    doc = app.put_file("port.md", PORT.encode())["document_id"]
    app.settle()
    app.ai.postings = lambda text: {**MODEL, "preferred": [{"name": "D0cker 연동 경험", "evidence": "D0cker 연동 경험"}]}
    m = app.c.postings.analyze("k2", POSTING.replace("Docker", "D0cker"))
    app.w.drain(10)
    before, _ = score(app, m["match_id"], doc)
    res = app.c.postings.get(m["match_id"])
    fixed = [{"name": "Docker", "evidence": x["evidence"], "source": x["source"], "user": True} for x in res["pref"]]
    app.c.postings.edit_requirements(m["match_id"], {"required": res["req"], "preferred": fixed, "roles": res["role"]})
    after, _ = score(app, m["match_id"], doc)
    res2 = app.c.postings.get(m["match_id"])
    assert int(after) > int(before) and after == "100"
    assert res2["pref"][0]["user"] and res2["pref"][0]["source"] == res["pref"][0]["source"]
    assert res2["req"][1].get("derived") == "listed"  # 자동 도출은 그대로 구분
    assert res2["req"] and res2["role"]  # 고친 항목 외 요건은 그대로


def test_영문_기술명_뒤_한글_설명은_떼고_비교():
    from inkwell.posting.domain import normalize_skill

    assert normalize_skill("REST API 연동 경험") == "REST API" and normalize_skill("C# 개발 가능자") == "C#"
    assert normalize_skill("협업 능력") == "협업 능력"  # 영문 기술명이 없으면 그대로
