"""2026-12-07: 필름통을 휴지통에 끌어다 놓기 = 통과 안의 자료 모두 휴지통, 되돌리기로 그대로 복원. 미분류 통도 허용."""
import pytest

from support.harness import App


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path)
    a.ai.profiles = lambda doc, known: {"title": doc["title"], "summary": "요약", "ownership": "review",
                                        **({"primary_topic": {"name": "학교 축제", "segment_id": doc["segments"][0]["id"]}} if "축제" in str(doc) else {})}
    return a


def test_통을_휴지통에_넣고_되돌리기(app):
    a = app.put_file("축제1.txt", "학교 축제 부스 메모".encode())["document_id"]
    b = app.put_file("축제2.txt", "학교 축제 음향 메모".encode())["document_id"]
    other = app.put_file("기타.txt", "다른 이야기".encode())["document_id"]
    app.settle()
    roll = app.roll_named("학교 축제")
    assert sorted(app.members(roll["id"])) == sorted([a, b])
    r = app.c.trash_roll.execute(roll["id"])
    assert sorted(r["document_ids"]) == sorted([a, b])
    active = [d["document_id"] for d in app.c.list_documents.execute("active")["items"]]
    assert a not in active and b not in active and other in active
    shelf = {x["roll_id"]: x["count"] for x in app.c.list_rolls.execute("all")["items"]}
    assert shelf[roll["id"]] == 0  # 2026-12-10: 고정 카테고리는 지우지 않고 비운다(자리 유지)
    app.settle()  # 휴지통 상태로 재분류가 돌아도 선반에 다시 나타나지 않는다(소속 기록은 되돌리기용으로 보존)
    assert {x["roll_id"]: x["count"] for x in app.c.list_rolls.execute("all")["items"]}[roll["id"]] == 0
    app.c.untrash_roll.execute(roll["id"], r["document_ids"])
    assert sorted(app.members(roll["id"])) == sorted([a, b])
    assert roll["id"] in [x["roll_id"] for x in app.c.list_rolls.execute("all")["items"]]


def test_미분류_통도_자료만_휴지통으로(app):
    x = app.put_file("기타.txt", "다른 이야기".encode())["document_id"]
    app.settle()
    r = app.c.trash_roll.execute("roll_unsorted")
    assert r["system"] and x in r["document_ids"]
    assert x not in [d["document_id"] for d in app.c.list_documents.execute("active")["items"]]
    app.c.untrash_roll.execute("roll_unsorted", r["document_ids"])
    assert x in [d["document_id"] for d in app.c.list_documents.execute("active")["items"]]
