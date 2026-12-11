"""2026-12-08: 파일 직접 이동·추가로 담기·되돌리기·폴더 연결, 주제 색(사용자 정리가 AI보다 우선)."""
import pytest

from support.harness import App

TOPICS = {"요리": ["밀가루", "반죽"], "학교 프로젝트": ["과제", "발표"], "포트폴리오": ["포트폴리오"]}


@pytest.fixture
def app(tmp_path):
    return App(tmp_path, topics=TOPICS)


def _setup(app):
    a = app.put_file("빵.txt", "밀가루 반죽 메모. 오븐 온도.".encode(), key="a"); app.settle()
    b = app.put_file("케이크.txt", "밀가루 반죽과 크림.".encode(), key="b"); app.settle()
    # AI가 잘못 넣은 자료: ‘반죽’이라는 말 때문에 요리 통에 들어감(실제로는 과제 발표 자료)
    w = app.put_file("Swift 프로젝트 계획.txt", "과제 발표 계획. 반죽처럼 코드를 다듬는다.".encode(), key="w"); app.settle()
    return a, b, w


def test_AI가_잘못_넣은_파일을_옮기면_재분류해도_새_위치에_남고_되돌리기가_된다(app):
    a, b, w = _setup(app)
    cook = app.roll_named("요리")
    assert w["document_id"] in app.members(cook["id"])
    port = app.c.create_roll.execute("포트폴리오 모음")
    r = app.c.place.execute(w["document_id"], {"kind": "roll", "id": port["roll_id"]}, {"kind": "roll", "id": cook["id"]}, "move")
    assert r["to"]["name"] == "포트폴리오 모음" and app.members(port["roll_id"]) == [w["document_id"]]
    assert w["document_id"] not in app.members(cook["id"])
    app.clock.advance(seconds=60); app.c.reclassify_all.execute(); app.clock.advance(seconds=1); app.settle()
    assert app.members(port["roll_id"]) == [w["document_id"]] and w["document_id"] not in app.members(cook["id"])
    frames = app.c.list_frames.execute(port["roll_id"], w["document_id"])
    assert frames["frames"][frames["position"]]["document_id"] == w["document_id"]
    app.c.undo_place.execute(w["document_id"], r["undo"])
    assert w["document_id"] in app.members(cook["id"]) and app.members(port["roll_id"]) == []


def test_추가로_담은_뒤_한_곳에서만_옮기면_다른_통_소속과_메모가_그대로다(app):
    a, b, w = _setup(app)
    cook = app.roll_named("요리")
    port = app.c.create_roll.execute("포트폴리오")
    school = app.c.create_roll.execute("학교")
    memo = app.c.annotate.create(w["version_id"], "발표 리허설 메모")
    app.c.place.execute(w["document_id"], {"kind": "roll", "id": port["roll_id"]}, None, "add")
    assert w["document_id"] in app.members(cook["id"]) and w["document_id"] in app.members(port["roll_id"])
    app.c.place.execute(w["document_id"], {"kind": "roll", "id": school["roll_id"]}, {"kind": "roll", "id": cook["id"]}, "move")
    assert w["document_id"] in app.members(port["roll_id"]) and w["document_id"] in app.members(school["roll_id"])
    assert w["document_id"] not in app.members(cook["id"])
    f = app.c.list_frames.execute(port["roll_id"])["frames"][0]
    assert f["version_id"] == w["version_id"] and [x["body"] for x in f["annotations"]] == ["발표 리허설 메모"]
    assert app.val("SELECT COUNT(*) FROM versions WHERE document_id=?", w["document_id"]) == 1


def test_폴더로_옮기면_폴더_안에서_찾아_열리고_같은_파일은_한_번만_보인다(app):
    a, b, w = _setup(app)
    cook = app.roll_named("요리")
    fid = app.c.create_folder.execute("f1", "발표 자료")["document_id"]
    app.c.place.execute(w["document_id"], {"kind": "folder", "id": fid}, {"kind": "roll", "id": cook["id"]}, "move")
    app.c.place.execute(w["document_id"], {"kind": "folder", "id": fid}, None, "add")  # 다시 넣어도
    files = app.c.browse_folder.execute(fid)["files"]
    assert [x["source_document_id"] for x in files] == [w["document_id"]]
    data, mime, name = app.c.open_folder_file.execute(fid, files[0]["path"])
    assert data.decode().startswith("과제 발표 계획") and name == "Swift 프로젝트 계획.txt"
    unsorted = [x["document_id"] for x in app.c.list_frames.execute("roll_unsorted")["frames"]]
    assert w["document_id"] not in unsorted  # 폴더에 담은 자료는 미분류로 다시 나타나지 않음
    app.clock.advance(seconds=60); app.c.reclassify_all.execute(); app.clock.advance(seconds=1); app.settle()
    assert w["document_id"] not in app.members(cook["id"])


def test_주제_색_8개를_먼저_다_쓰고_9번째도_배정되며_기존_색과_같은_주제_지정이_유지된다(app):
    ids = [app.c.create_roll.execute(f"주제{i}")["roll_id"] for i in range(9)]
    d = app.put_text("아무 자료", key="x"); app.settle()
    for rid in ids:
        app.c.place.execute(d["document_id"], {"kind": "roll", "id": rid}, None, "add")
    lst = app.c.list_rolls.execute("all")
    first = {v["roll_id"]: v["color"] for v in lst["items"] + lst["collections"] if v["roll_id"] in ids}  # 직접 만든 통 = 내 모음
    assert all(first[r] is not None for r in ids)  # 2026-12-10: 고정 카테고리가 먼저 색을 쓰므로 모음 색은 그다음부터
    app.c.same_topic.execute(ids[1], ids[0])
    app.c.rename_roll.execute(ids[1], "이름 바꿈", app.q("SELECT revision FROM rolls WHERE id=?", ids[1])[0]["revision"])
    lst = app.c.list_rolls.execute("all")
    after = {v["roll_id"]: v["color"] for v in lst["items"] + lst["collections"] if v["roll_id"] in ids}
    assert after[ids[1]] == after[ids[0]] == first[ids[0]]
    assert all(after[r] == first[r] for r in ids if r != ids[1])  # 다른 주제 색은 그대로
    assert app.members(ids[1]) == [d["document_id"]]  # 파일 구성은 그대로


def test_한정어만_다른_AI_통은_처음부터_같은_색():
    from inkwell.rolls.domain import choose_color
    assert choose_color({}, []) == 0 and choose_color({"a": 0, "b": 1}, []) == 2
    full = {str(i): i for i in range(8)}
    assert choose_color(full, [0, 1, 2, 3, 4, 5, 7]) == 6  # 선반에 없는 색
    assert choose_color({**full, "x": 0}, [0, 1, 2, 3, 4, 5, 6, 7]) == 1  # 선반 차이 없으면 전체에서 덜 쓰인 색
