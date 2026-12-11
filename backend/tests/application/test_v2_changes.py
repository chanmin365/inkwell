"""2026-12-06 개정: 첫 자료 자동 통, 한국어 요약 보정, 빠른 요약 우선, 폴더 경로 보존."""
import json
import uuid

import pytest

from inkwell.catalog.application import CaptureItem
from support.harness import App

SWING = ("Java Swing Basics\n\nSwing is a GUI widget toolkit for Java. It is part of Oracle's Java Foundation Classes.\n\n"
         "JFrame is a top-level container. JButton and JLabel are lightweight components.\n\nAWT was the original toolkit; JavaFX is newer.")
SWING2 = "자바 GUI 실습 노트\n\nJFrame에 JPanel을 붙이고 JButton 이벤트를 처리했다.\n\nSwing 레이아웃 관리자 BorderLayout 정리."


def model(topic_by_doc):
    """실제 gpt-oss처럼: 영어 요약을 내고, 주제는 일반 범주 이름(중심 주제 표시)."""
    def profile(doc, known):
        segs = doc["segments"]
        name = topic_by_doc(doc, known)
        return {"title": doc["title"], "summary": "The document is a comprehensive guide to building GUIs in Java using Swing. It covers JFrame and pr",
                "topics": [{"name": name, "segment_id": segs[0]["id"], "main": True}] if name else [], "ownership": "reference"}
    return profile


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path)
    a.ai.summaries = lambda title, segs: {"summary": "This guide explains Java Swing components such as JFrame and JButton.", "segment_ids": [segs[0]["id"]]}
    a.ai.fixes = lambda draft, segs: {"summary": "Java Swing으로 GUI를 만드는 기초를 설명하는 자료다. JFrame·JButton 같은 컴포넌트와 AWT·JavaFX와의 관계를 다룬다.",
                                      "segment_ids": [segs[min(1, len(segs) - 1)]["id"]]}
    return a


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_빈_자료실_첫_PDF가_통을_만들고_같은_주제_둘째는_같은_통_좁은_이름은_넓힌다(app):
    seen_known = []

    def first(doc, known):
        seen_known.append(list(known))
        return "Java GUI" if "JFrame" in str(doc) else None  # 모델이 처음엔 좁게 답한 경우
    app.ai.profiles = model(first)
    a = app.put_file("참고4_자바GUI 기초.txt", SWING.encode())
    app.settle()
    roll = app.roll_named("Java GUI")
    assert roll and app.members(roll["id"]) == [a["document_id"]]
    app.ai.profiles = model(lambda doc, known: seen_known.append(list(known)) or "Java")  # 같은 주제를 넓게 답함
    b = app.put_file("실습노트.txt", SWING2.encode())
    app.settle()
    assert ["Java GUI"] in seen_known  # 모델에게 기존 통 이름을 알려 같은 이름을 쓰게 함
    assert app.members(roll["id"]) == sorted([a["document_id"], b["document_id"]])
    assert app.val("SELECT name FROM rolls WHERE id=?", roll["id"]) == "Java"  # 자동 통 이름을 넓힘
    assert "Java GUI" in json.loads(app.val("SELECT keywords FROM rolls WHERE id=?", roll["id"]))  # 예전 이름은 별칭
    assert app.val("SELECT COUNT(*) FROM rolls WHERE kind='topic' AND deleted_at IS NULL") == 1


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_자료_제목을_그대로_통_이름으로_쓰지_않고_미분류로_둔다(app):
    app.ai.profiles = model(lambda doc, known: "참고4_자바GUI 기초")
    a = app.put_file("참고4_자바GUI 기초.txt", SWING.encode())
    app.settle()
    assert app.val("SELECT COUNT(*) FROM rolls WHERE kind='topic'") == 0
    card = app.c.get_document.execute(a["document_id"])
    assert card["classify_state"] == "unsorted"


def test_영어_요약은_한국어로_보정되고_완결문장_근거는_같은_버전(app):
    app.ai.profiles = model(lambda doc, known: "Java GUI")
    a = app.put_file("swing.txt", SWING.encode())
    app.settle()
    d = app.c.get_document.execute(a["document_id"])
    assert d["summary"].startswith("Java Swing으로") and d["summary"].endswith("다룬다.") and "pr" not in d["summary"].split()[-1]
    ev = d["profile"]["summary_evidence"][0]
    assert ev["version_id"] == a["version_id"] and ev["quote"]
    assert d["summary_state"] == "full"


def test_보정해도_한국어가_아니면_완료_처리하지_않는다(app):
    app.ai.fixes = lambda draft, segs: {"summary": "Still English only.", "segment_ids": []}
    app.ai.profiles = model(lambda doc, known: None)
    a = app.put_file("swing.txt", SWING.encode())
    app.settle()
    st = app.q("SELECT status FROM jobs WHERE version_id=? AND stage='summary'", a["version_id"])[0]["status"]
    assert st == "retryable_error" and app.c.get_document.execute(a["document_id"])["summary"] is None


def test_이미_만든_영어_요약도_다시_만들_수_있다(app):
    a = app.put_file("swing.txt", SWING.encode())
    app.settle()
    with app.c.deps.db.uow() as tx:  # 예전 판에서 저장된 영어 요약
        tx.x("UPDATE version_profiles SET summary='The document is a guide to Swing. It covers pr', summary_scope='full' WHERE version_id=?", a["version_id"])
    app.c.reanalyze.execute(a["document_id"], "summary")
    app.settle()
    assert app.c.get_document.execute(a["document_id"])["summary"].startswith("Java Swing으로")


def test_요약이_임베딩과_분류보다_먼저_실행된다(app):
    order = []
    orig_s, orig_e = app.ai.summarize, app.ai.embed
    app.ai.summarize = lambda *a: (order.append("summary"), orig_s(*a))[1]
    app.ai.embed = lambda *a: (order.append("embed"), orig_e(*a))[1]
    app.put_file("a.txt", SWING.encode())
    app.put_file("b.txt", SWING2.encode())
    app.settle()
    assert order[:2] == ["summary", "summary"] and order.index("embed") > 1  # 두 자료의 요약이 임베딩보다 먼저


def test_긴_문서는_빠른_요약_일부구간이_먼저_나오고_전체_분석뒤_갱신(app):
    body = "\n\n".join(f"{i}쪽 Swing 내용 " + "가" * 900 for i in range(40)) + "\n\n마지막 쪽: 총액 3,500,000원."
    a = app.put_file("long.txt", body.encode())
    app.c.ai_control.refresh()
    # 추출 + 요약 단계까지만
    for _ in range(3):
        j = app.c.queue.lease()
        app.c.stages.run(j)
        if j["stage"] == "summary":
            break
    d = app.c.get_document.execute(a["document_id"])
    assert d["summary_state"] == "partial" and d["summary_scope"] == "partial"
    app.settle()
    d = app.c.get_document.execute(a["document_id"])
    assert d["summary_state"] == "full"


def test_열람중인_자료의_요약을_먼저(app):
    a = app.put_file("a.txt", SWING.encode())
    b = app.put_file("b.txt", SWING2.encode())
    app.c.ai_control.refresh()
    app.c.stages.run(app.c.queue.lease())
    app.c.stages.run(app.c.queue.lease())  # 두 자료 추출
    app.c.get_document.execute(b["document_id"], boost=True)
    order = []
    for _ in range(2):
        j = app.c.queue.lease(); order.append((j["stage"], j["version_id"])); app.c.stages.run(j)
    # 2026-12-08: 빠른 요약과 대표 주제는 호출 한 번(summary). 보고 있는 자료가 먼저
    assert order == [("summary", b["version_id"]), ("summary", a["version_id"])]


def test_재분류는_사용자가_확정하거나_뺀_소속을_존중한다(app):
    app.ai.profiles = model(lambda doc, known: "Java GUI")
    a = app.put_file("swing.txt", SWING.encode())
    app.settle()
    roll = app.roll_named("Java GUI")
    app.c.set_membership.execute(roll["id"], a["document_id"], "excluded")
    app.c.reanalyze.execute(a["document_id"], "classify")
    app.settle()
    assert app.q("SELECT state FROM memberships WHERE document_id=?", a["document_id"])[0]["state"] == "excluded"


def test_폴더_업로드는_상대경로를_출처로_보존하고_같은_이름도_각각_결과(app):
    rid = str(uuid.uuid4())
    items = [CaptureItem(f"k{i}", "file", "drop", filename="README.txt", chunks=[f"폴더 {i} 설명".encode()], source_path=p)
             for i, p in enumerate(["proj/a/README.txt", "proj/b/README.txt"])]
    res = app.c.capture.execute(rid, items)
    assert [r.status for r in res] == ["saved", "saved"] and res[0].document_id != res[1].document_id
    caps = app.q("SELECT source_path, original_name FROM captures ORDER BY source_path")
    assert [c["source_path"] for c in caps] == ["proj/a/README.txt", "proj/b/README.txt"] and {c["original_name"] for c in caps} == {"README.txt"}


def test_일시_실패한_AI_작업은_30초_뒤_자동으로_다시_하고_3번에서_멈춘다(app):
    app.ai.fixes = lambda draft, segs: {"summary": "Still English only.", "segment_ids": []}
    app.ai.profiles = model(lambda doc, known: None)
    a = app.put_file("swing.txt", SWING.encode())
    app.settle()
    job = lambda: app.q("SELECT status, attempts FROM jobs WHERE version_id=? AND stage='summary'", a["version_id"])[0]
    assert job()["status"] == "retryable_error"
    app.settle()  # 30초 전에는 다시 하지 않는다
    assert job()["attempts"] == 1
    for _ in range(3):
        app.clock.advance(seconds=31)
        app.settle()
    assert job() == {"status": "retryable_error", "attempts": 3}  # 무한 반복하지 않음
    # 모델이 회복되면 사용자가 '요약 다시 만들기'로 완료
    app.ai.fixes = lambda draft, segs: {"summary": "Java Swing으로 GUI를 만드는 기초를 설명하는 자료다. JFrame 같은 컴포넌트를 다룬다.", "segment_ids": [segs[0]["id"]]}
    app.c.reanalyze.execute(a["document_id"], "summary")
    app.settle()
    assert app.c.get_document.execute(a["document_id"])["summary"].startswith("Java Swing으로")


def test_일시_실패_뒤_모델이_회복되면_자동_재시도로_요약이_채워진다(app):
    app.ai.fixes = lambda draft, segs: {"summary": "Still English only.", "segment_ids": []}
    app.ai.profiles = model(lambda doc, known: None)
    a = app.put_file("swing.txt", SWING.encode())
    app.settle()
    app.ai.fixes = lambda draft, segs: {"summary": "Java Swing으로 GUI를 만드는 기초를 설명하는 자료다. JFrame 같은 컴포넌트를 다룬다.", "segment_ids": [segs[0]["id"]]}
    app.clock.advance(seconds=31)
    app.settle()
    assert app.c.get_document.execute(a["document_id"])["summary"].startswith("Java Swing으로")


LONG = "\n\n".join(f"{i}쪽 Java Swing JFrame 내용 " + "가" * 900 for i in range(40)) + "\n\n마지막 쪽: 총액 3,500,000원."


def test_긴_문서_분석은_묶음마다_큐로_돌아가_새_자료의_빠른_요약이_끼어든다(app):
    app.ai.profiles = model(lambda doc, known: "Java GUI")
    a = app.put_file("long.txt", LONG.encode())
    app.c.ai_control.refresh()
    order = []
    b = None
    for _ in range(40):
        j = app.c.queue.lease()
        if not j:
            break
        order.append((j["stage"], j["version_id"]))
        app.c.stages.run(j)
        if j["stage"] == "profile" and b is None:  # 첫 묶음이 끝난 직후 새 자료가 들어온다
            b = app.put_file("short.txt", SWING.encode())
    i_first_profile = next(i for i, x in enumerate(order) if x[0] == "profile")
    i_b_summary = next(i for i, x in enumerate(order) if x == ("summary", b["version_id"]))
    i_last_profile_a = max(i for i, x in enumerate(order) if x == ("profile", a["version_id"]))
    assert i_first_profile < i_b_summary < i_last_profile_a  # 긴 분석이 끝나기 전에 새 자료 요약이 먼저
    n_chunks = sum(1 for x in order if x == ("profile", a["version_id"]))
    assert n_chunks >= 4
    d = app.c.get_document.execute(a["document_id"])
    assert d["summary_state"] == "full" and app.roll_named("Java GUI")


def test_같은_묶음이_3번_실패하면_그_묶음만_건너뛰고_일부구간으로_표시(app):
    calls = {"n": 0}

    def flaky(doc, known):
        if "20쪽" in str(doc["segments"]):
            raise ValueError("모델이 JSON이 아닌 응답을 냈어요(주입)")
        return model(lambda d, k: "Java GUI")(doc, known)
    app.ai.profiles = flaky
    a = app.put_file("long.txt", LONG.encode())
    app.settle()
    for _ in range(3):
        app.clock.advance(seconds=31)
        app.settle()
    d = app.c.get_document.execute(a["document_id"])
    st = app.q("SELECT status FROM jobs WHERE version_id=? AND stage='profile'", a["version_id"])[0]["status"]
    cov = json.loads(app.val("SELECT coverage FROM versions WHERE id=?", a["version_id"]))
    assert st == "partial" and cov["ai_partial"] and cov["ai_skipped"]
    assert d["summary_scope"] == "partial"  # 전체 요약으로 꾸미지 않음


def test_열람_중인_자료의_긴_분석도_새_자료의_추출과_요약을_앞지르지_않는다(app):
    app.ai.profiles = model(lambda doc, known: "Java GUI")
    a = app.put_file("long.txt", LONG.encode())
    app.c.ai_control.refresh()
    for _ in range(5):  # 추출, 대표 주제, 분류, 요약, 첫 분석 묶음
        app.c.stages.run(app.c.queue.lease())
    app.c.get_document.execute(a["document_id"], boost=True)  # 사용자가 긴 자료를 보고 있음
    b = app.put_file("short.txt", SWING.encode())
    got = []
    for _ in range(3):
        j = app.c.queue.lease(); got.append((j["stage"], j["version_id"])); app.c.stages.run(j)
    assert got == [("extract", b["version_id"]), ("summary", b["version_id"]), ("classify", b["version_id"])]  # 빠른 요약+대표 주제 한 번 → 분류


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_같은_주제_자료_둘이어도_곁가지_주제로는_통을_늘리지_않는다(app):
    def prof(doc, known):
        segs = doc["segments"]
        return {"title": doc["title"], "summary": "Java Swing GUI를 다루는 자료다.",
                "topics": [{"name": next((k for k in known if "GUI" in k), "Java GUI"), "segment_id": segs[0]["id"], "main": True},
                           {"name": "JPanel", "segment_id": segs[0]["id"], "main": False},
                           {"name": "Swing", "segment_id": segs[0]["id"], "main": False}], "ownership": "reference"}
    app.ai.profiles = prof
    a = app.put_file("a.txt", SWING.encode()); app.settle()
    b = app.put_file("b.txt", (SWING + "\n\nJPanel 예제").encode()); app.settle()
    names = [r["name"] for r in app.q("SELECT name FROM rolls WHERE kind='topic' AND deleted_at IS NULL")]
    assert names == ["Java GUI"]
    assert app.members(app.roll_named("Java GUI")["id"]) == sorted([a["document_id"], b["document_id"]])


def test_다시_분류를_누르면_다른_업로드_없이도_분류가_실제로_다시_돈다(app):
    app.ai.profiles = model(lambda doc, known: None)  # 예전 분석: 주제 없음 → 미분류
    a = app.put_file("swing.txt", SWING.encode())
    app.settle()
    assert app.c.get_document.execute(a["document_id"])["classify_state"] == "unsorted"
    app.ai.profiles = model(lambda doc, known: "Java GUI")  # 개선된 분석
    app.c.reanalyze.execute(a["document_id"], "classify")
    app.settle()
    d = app.c.get_document.execute(a["document_id"])
    assert d["classify_state"] == "sorted" and app.roll_named("Java GUI")


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_예전에_세부_주제로_생긴_자동_통은_다음_분류에서_비고_사용자_통과_확정은_보존(app):
    def prof(doc, known):
        segs = doc["segments"]
        return {"title": doc["title"], "summary": "Java Swing GUI를 다루는 자료다.",
                "primary_topic": {"name": "Java", "segment_id": segs[0]["id"]},
                "detail_topics": [{"name": "JPanel", "segment_id": segs[0]["id"]}, {"name": "AWT", "segment_id": segs[0]["id"]}], "ownership": "reference"}
    app.ai.profiles = prof
    with app.c.deps.db.uow() as tx:  # 이전 판이 세부 주제로 만든 자동 통(사용자 이름 아님)과 사용자가 이름 붙인 통
        tx.insert("rolls", {"id": "roll_old_jpanel", "name": "JPanel", "norm_name": "jpanel", "kind": "topic", "reason": "예전", "keywords": ["JPanel"], "created_at": app.clock.now().isoformat()})
        tx.insert("rolls", {"id": "roll_user_awt", "name": "AWT", "norm_name": "awt", "kind": "topic", "user_named": 1, "reason": "사용자 이름",
                            "keywords": ["AWT"], "created_at": app.clock.now().isoformat()})
    a = app.put_file("a.txt", (SWING + " JPanel").encode())
    app.c.ai_control.refresh()
    app.c.stages.run(app.c.queue.lease())  # 추출
    with app.c.deps.db.uow() as tx:  # 예전 분류 결과: 세부 통에 자동 소속, 사용자 통에 확정
        tx.insert("memberships", {"id": "m_old", "roll_id": "roll_old_jpanel", "document_id": a["document_id"], "state": "auto", "origin": "classifier",
                                  "created_at": app.clock.now().isoformat(), "updated_at": app.clock.now().isoformat()})
        tx.insert("memberships", {"id": "m_user", "roll_id": "roll_user_awt", "document_id": a["document_id"], "state": "confirmed", "origin": "user",
                                  "created_at": app.clock.now().isoformat(), "updated_at": app.clock.now().isoformat()})
    app.settle()
    assert app.members("roll_old_jpanel") == []  # 비면 선반에서 숨김
    assert app.members("roll_user_awt") == [a["document_id"]]  # 사용자가 확정한 소속은 그대로
    assert app.members(app.roll_named("Java")["id"]) == [a["document_id"]]
    shelf = [r["name"] for r in app.c.list_rolls.execute()["items"]] if hasattr(app.c, "list_rolls") else None
    if shelf is not None:
        assert "JPanel" not in shelf



def test_휴지통_자료에는_AI_시간을_쓰지_않고_복원하면_다시_분석한다(app):
    a = app.put_file("swing.txt", SWING.encode())
    app.c.ai_control.refresh()
    app.c.stages.run(app.c.queue.lease())  # 추출만
    app.c.trash.execute(a["document_id"])
    calls = len(app.ai.calls)
    app.settle()
    app.c.ai_control.refresh()  # 모델 상태 갱신이 휴지통 작업을 다시 깨우지 않아야 함
    assert app.val("SELECT COUNT(*) FROM jobs WHERE status='queued'") == 0
    assert app.c.ai_control.get()["waiting_jobs"] == 0
    app.settle()
    assert len(app.ai.calls) == calls  # AI 호출 없음
    app.c.restore.execute(a["document_id"])
    app.settle()
    assert app.c.get_document.execute(a["document_id"])["summary"]


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_전체_다시_분류는_예전_세부_통을_큰_통으로_정리하고_새_자료보다_뒤에_돈다(app):
    app.ai.profiles = model(lambda doc, known: "Java GUI" if "JFrame" in str(doc) else None)  # 예전 기준(좁은 주제)
    a = app.put_file("a.txt", SWING.encode()); app.settle()
    b = app.put_file("b.txt", SWING2.encode()); app.settle()
    old = app.roll_named("Java GUI")
    assert old and app.members(old["id"]) == sorted([a["document_id"], b["document_id"]])

    def new_rule(doc, known):
        segs = doc["segments"]
        if "JFrame" not in str(doc):
            return {"title": doc["title"], "summary": "새 자료다.", "ownership": "review"}
        return {"title": doc["title"], "summary": "Java Swing 자료다.", "primary_topic": {"name": "Java", "segment_id": segs[0]["id"]},
                "detail_topics": [{"name": "Swing", "segment_id": segs[0]["id"]}], "ownership": "reference"}
    app.ai.profiles = new_rule
    assert app.c.reclassify_all.execute()["queued"] == 2
    c = app.put_file("c.txt", "새 자료 본문".encode())  # 재분류 중에 새로 올린 자료의 요약이 먼저
    app.c.ai_control.refresh()
    order = []
    for _ in range(30):
        j = app.c.queue.lease()
        if not j:
            break
        order.append((j["stage"], j["version_id"]))
        app.c.stages.run(j)
    first_reclass = next(i for i, x in enumerate(order) if x[0] == "profile" and x[1] in (a["version_id"], b["version_id"]))
    assert order.index(("summary", c["version_id"])) < first_reclass
    roll = app.roll_named("Java")
    assert roll and roll["id"] == old["id"] and app.members(roll["id"]) == sorted([a["document_id"], b["document_id"]])
    assert "Swing" in [t["name"] for t in app.c.get_document.execute(a["document_id"])["profile"]["topics"]]
    assert app.c.search.execute("Swing")["total"] >= 2  # 세부 태그도 검색어로


def test_빠른_분류_요약_단계에서_정한_대표_주제로_전체_분석_전에_통에_들어간다(app):
    def quick(title, segs, known):
        return {"summary": "Java Swing으로 GUI를 만드는 기초를 설명하는 자료다. JFrame과 JButton을 다룬다.", "segment_ids": [segs[0]["id"]],
                "primary_topic": {"name": known[0] if known else "Java", "segment_id": segs[0]["id"]},
                "detail_topics": [{"name": "Swing", "segment_id": segs[0]["id"]}]}
    app.ai.summaries = quick
    app.ai.profiles = model(lambda doc, known: "Swing")  # 전체 분석은 좁게 답해도
    a = app.put_file("a.txt", SWING.encode())
    app.c.ai_control.refresh()
    stages = []
    while True:
        j = app.c.queue.lease()
        if not j or j["stage"] == "profile":
            break
        stages.append(j["stage"]); app.c.stages.run(j)
    assert stages[:3] == ["extract", "summary", "classify"]  # 빠른 요약+대표 주제(호출 한 번) → 곧바로 분류
    roll = app.roll_named("Java")
    assert roll and app.members(roll["id"]) == [a["document_id"]]  # 전체 분석 전에 이미 분류
    app.c.stages.run(j); app.settle()
    assert app.members(roll["id"]) == [a["document_id"]]  # 전체 분석 뒤에도 같은 통(대표 주제 유지)
    topics = app.c.get_document.execute(a["document_id"])["profile"]["topics"]
    assert topics[0]["name"] == "Java" and topics[0]["main"] and "Swing" in [t["name"] for t in topics[1:]]


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_대표_주제_표기가_달라도_같은_호출에서_기존_통_이름에_맞춘다(app):
    seen = []

    def quick(title, segs, known):
        seen.append(list(known))
        name = "자바" if "abstract" in str(segs) else "Java"  # 모델이 한 번은 한글 표기로 답함
        return {"summary": "Java 객체지향 문법을 연습한 자료다. 클래스 구조를 다룬다.", "segment_ids": [segs[0]["id"]],
                "topic_path": ["프로그래밍", name, "추상 클래스"], "primary_topic": {"name": name, "segment_id": segs[0]["id"]},
                "same_roll": next((k for k in known if k.lower() == "java"), None)}  # 기존 통 중 같은 큰 주제
    app.ai.summaries = quick
    app.ai.profiles = model(lambda doc, known: None)
    a = app.put_file("a.txt", SWING.encode()); app.settle()
    b = app.put_file("b.txt", "abstract class Shape { abstract double area(); }\n\n추상 클래스 실습".encode()); app.settle()
    roll = app.roll_named("Java")
    assert roll and app.members(roll["id"]) == sorted([a["document_id"], b["document_id"]])
    assert ["Java"] in seen and app.roll_named("자바") is None


def test_전체_다시_분류는_예전_세부_통_이름에_끌려가지_않는다(app):
    FEST1, FEST2 = "학교 축제 음향 대여 검수 회의록. 무선 마이크를 검수했다.", "학교 축제 견적. 별빛무대 음향 장비 대여 420,000원."
    app.ai.profiles = model(lambda doc, known: "음향 대여")  # 예전 기준: 세부 활동 이름으로 통
    a = app.put_file("f1.txt", FEST1.encode()); app.settle()
    b = app.put_file("f2.txt", FEST2.encode()); app.settle()
    assert app.roll_named("음향 대여")

    def lazy_model(doc, known):  # 실측처럼: 알려 준 기존 통 이름이 있으면 그대로 따라 씀
        segs = doc["segments"]
        return {"title": doc["title"], "summary": "축제 자료다.", "primary_topic": {"name": known[0] if known else "학교 축제", "segment_id": segs[0]["id"]},
                "detail_topics": [{"name": "음향 대여", "segment_id": segs[0]["id"]}], "ownership": "review"}
    app.ai.profiles = lazy_model
    app.ai.decides = lambda title, summary, cands, known: known[0] if known else cands[0]
    app.clock.advance(seconds=60)  # 예전 분석보다 뒤에 시작
    app.c.reclassify_all.execute()
    app.clock.advance(seconds=1); app.settle()
    roll = app.roll_named("학교 축제")
    assert roll and app.members(roll["id"]) == sorted([a["document_id"], b["document_id"]])
    assert app.members(app.roll_named("음향 대여")["id"]) == []  # 비어서 선반에서 숨김


def test_전체_다시_분류에서_모델이_제목이나_더_좁은_이름을_내도_통을_오가지_않는다(app):
    A, B = "공예 수업 기록. 도자공예 물레 연습을 했다.", "공예 작품 목록. 매듭 공예와 가죽 공예를 정리했다."
    app.ai.profiles = model(lambda doc, known: "공예")
    a = app.put_file("수업기록.txt", A.encode()); app.settle()
    b = app.put_file("공예_작품_목록.txt", B.encode()); app.settle()
    roll = app.roll_named("공예")
    assert roll and app.members(roll["id"]) == sorted([a["document_id"], b["document_id"]])

    def drift(doc, known):  # 실측처럼 다시 물으면 한 건은 좁은 이름, 한 건은 제목을 대표 주제로 냄
        segs = doc["segments"]
        name = "도자공예" if "물레" in str(doc) else "공예 작품 목록"
        return {"title": doc["title"], "summary": "공예 자료다.", "primary_topic": {"name": name, "segment_id": segs[0]["id"]}, "ownership": "review"}
    app.ai.profiles = drift
    app.ai.decides = lambda title, summary, cands, known: cands[0]
    app.clock.advance(seconds=60)
    app.c.reclassify_all.execute()
    app.clock.advance(seconds=1); app.settle()
    assert app.members(roll["id"]) == sorted([a["document_id"], b["document_id"]])
    assert app.roll_named("도자공예") is None


def test_예전_분석이_제목을_대표_주제로_남겼어도_전체_다시_분류로_빠져나온다(app):
    app.ai.profiles = model(lambda doc, known: "공예 작품 목록")
    a = app.put_file("공예_작품_목록.txt", "공예 작품 목록. 매듭 공예를 정리했다.".encode()); app.settle()
    b = app.put_file("수업기록.txt", "공예 수업 기록. 물레 연습.".encode()); app.settle()
    app.ai.profiles = model(lambda doc, known: "공예")
    app.ai.decides = lambda title, summary, cands, known: cands[0]
    app.clock.advance(seconds=60)
    app.c.reclassify_all.execute()
    app.clock.advance(seconds=1); app.settle()
    roll = app.roll_named("공예")
    assert roll and app.members(roll["id"]) == sorted([a["document_id"], b["document_id"]])


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_태그는_후보_단서이고_모델이_두_본문의_중심_내용이_같다고_할_때만_한_통(app):
    """몬스테라·다육이처럼 대표 주제가 서로 본문에 없어도, 세부 태그가 겹쳐 후보가 되고 모델이 같은 중심 내용이라 하면 공통 주제 통.
    ‘식물’이 겹쳐도 중심 내용이 다른 자료(식단)는 모델이 다르다고 하면 따로."""
    texts = {"솔": "솔이 화분 기록. 분갈이를 하고 햇빛이 드는 창가로 옮겼다. 흙 배수를 확인했다.",
             "잎": "잎이 키우기 메모. 분갈이 뒤 햇빛을 줄였다. 배수 구멍을 뚫었다.",
             "콩": "콩 단백질 식단. 햇빛 아래 산책 뒤 두부 샐러드. 식물 기반 단백질 목표."}
    tags = {"솔": ["분갈이", "햇빛", "배수"], "잎": ["분갈이", "햇빛", "배수"], "콩": ["햇빛", "두부"]}

    def prof(doc, known):
        segs = doc["segments"]; k = next(k for k in texts if k in segs[0]["text"])
        return {"title": doc["title"], "summary": f"{k} 자료다.", "primary_topic": {"name": {"솔": "솔이", "잎": "잎이", "콩": "단백질"}[k], "segment_id": segs[0]["id"]},
                "detail_topics": [{"name": t, "segment_id": segs[0]["id"]} for t in tags[k]], "tags": tags[k], "ownership": "review"}
    asked = []

    def centers(a, b):
        asked.append((a["title"], b["title"]))
        return {"same": "콩" not in a["text"] + b["text"], "name": "식물 관리"}
    app.ai.profiles, app.ai.centers = prof, centers
    ids = {k: app.put_file(f"{k}.txt", t.encode())["document_id"] for k, t in texts.items()}
    app.settle()
    roll = app.roll_named("식물 관리")
    assert roll and app.members(roll["id"]) == sorted([ids["솔"], ids["잎"]])
    assert all("콩" not in a + b for a, b in asked)  # 태그 하나(햇빛)만 겹친 식단은 후보도 아님
    n = len(asked)
    app.clock.advance(seconds=60); app.c.reclassify_all.execute(); app.clock.advance(seconds=1); app.settle()
    assert app.members(app.roll_named("식물 관리")["id"]) == sorted([ids["솔"], ids["잎"]])
    assert len(asked) == n  # 같은 버전 쌍은 다시 묻지 않음(재분류해도 같은 결과)


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_모델이_중심_내용이_다르다고_하면_태그가_겹쳐도_합치지_않는다(app):
    texts = {"가": "가 메모. 분갈이와 햇빛, 배수 이야기.", "나": "나 메모. 분갈이와 햇빛, 배수 이야기."}

    def prof(doc, known):
        segs = doc["segments"]; k = "가" if "가 메모" in segs[0]["text"] else "나"
        return {"title": doc["title"], "summary": "메모다.", "primary_topic": {"name": f"{k}주제", "segment_id": segs[0]["id"]},
                "tags": ["분갈이", "햇빛", "배수"], "ownership": "review"}
    app.ai.profiles, app.ai.centers = prof, lambda a, b: {"same": False, "name": None}
    for k, t in texts.items():
        app.put_file(f"{k}.txt", t.encode())
    app.settle()
    assert app.val("SELECT COUNT(*) FROM topic_pairs WHERE same=0") == 1
    assert app.roll_named("식물 관리") is None


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_통에_잘못_든_자료는_모델이_중심_내용이_다르다고_하면_빠진다(app):
    texts = {"솔": "솔이 화분 기록. 분갈이를 하고 햇빛이 드는 창가로 옮겼다. 흙 배수를 확인했다.",
             "잎": "잎이 키우기 메모. 분갈이 뒤 햇빛을 줄였다. 배수 구멍을 뚫었다.",
             "콩": "콩 단백질 식단. 식물 기반 단백질 목표와 두부 샐러드."}

    def prof(doc, known):
        segs = doc["segments"]; k = next(k for k in texts if k in segs[0]["text"])
        tags = ["단백질", "두부"] if k == "콩" else ["분갈이", "햇빛", "배수"]
        return {"title": doc["title"], "summary": f"{k} 자료다.", "primary_topic": {"name": "화분", "segment_id": segs[0]["id"]},  # 잘못: 셋 다 같은 통
                "tags": tags, "ownership": "review"}
    app.ai.profiles = prof
    app.ai.centers = lambda a, b: {"same": ("콩" in a["text"] + b["text"]) is False, "name": "식물 관리"}
    ids = {k: app.put_file(f"{k}.txt", t.encode())["document_id"] for k, t in texts.items()}
    app.settle()
    roll = app.roll_named("화분")
    assert roll and app.members(roll["id"]) == sorted([ids["솔"], ids["잎"]])  # 식단은 빠짐
