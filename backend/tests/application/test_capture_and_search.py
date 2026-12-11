"""수집·추출·검색 유스케이스 — T01(일부)·T02·T05·T10·T11·T16·T26·T23·X03."""
import hashlib
import threading
import uuid

import pytest

from inkwell.catalog.application import CaptureItem
from support.harness import App

TOPICS = {"학교 축제": ["학교 축제", "학교축제"], "졸업프로젝트": ["졸업프로젝트", "졸업 프로젝트", "캡스톤"]}


@pytest.fixture
def app(tmp_path):
    return App(tmp_path, TOPICS)


def test_T02_동일_요청_동시_재시도는_Capture_1개(app):
    data = "축제 예산표 원본".encode()
    rid = str(uuid.uuid4())
    out = []
    ths = [threading.Thread(target=lambda: out.append(app.put_file("예산.txt", data, rid=rid))) for _ in range(8)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert app.counts()["captures"] == 1 and len({o["capture_id"] for o in out}) == 1


def test_T02_같은_바이트를_다른_경로로_재저장하면_Blob1_카드1_Capture2(app):
    data = b"same bytes"
    a = app.put_file("a.txt", data, channel="drop")
    b = app.put_file("b-copy.txt", data, channel="kakao")
    c = app.counts()
    assert (c["blobs"], c["documents"], c["captures"]) == (1, 1, 2) and a["document_id"] == b["document_id"]


def test_같은_키로_다른_내용을_보내면_409(app):
    rid = str(uuid.uuid4())
    app.put_file("a.txt", b"one", rid=rid)
    r = app.c.capture.execute(rid, [CaptureItem("f", "file", filename="a.txt", chunks=[b"two"])])[0]
    assert r.status == "failed" and r.http_status == 409


def test_T01_혼합_입력은_항목별로_보관하고_원본_해시가_같다(app, tmp_path):
    big = app.c.deps.blobs
    big.max_bytes = 50
    items = [CaptureItem("memo", "text", text="회의 메모: 무대 동선 확인"), CaptureItem("link", "url", url="https://example.com/a?utm_source=x"),
             CaptureItem("bin", "file", filename="data.bin", chunks=[b"\x00\x01\x02binary"]), CaptureItem("huge", "file", filename="big.txt", chunks=[b"x" * 100])]
    res = {r.key: r for r in app.c.capture.execute("rid-mixed", items)}
    assert res["memo"].status == res["link"].status == res["bin"].status == "saved"
    assert res["huge"].status == "failed" and res["huge"].http_status == 413
    data, _, _ = app.c.open_original.execute(res["bin"].version_id)
    assert hashlib.sha256(data).hexdigest() == hashlib.sha256(b"\x00\x01\x02binary").hexdigest()
    app.settle()
    assert app.val("SELECT text_status FROM versions WHERE id=?", res["bin"].version_id) == "unsupported"
    assert app.val("SELECT text_status FROM versions WHERE id=?", res["link"].version_id) == "needs_input"  # 오프라인: 링크만 보존
    # 실패 항목만 재시도해도 성공 항목의 Capture 수는 불변(T30)
    big.max_bytes = 10_000
    again = {r.key: r for r in app.c.capture.execute("rid-mixed", items[:3] + [CaptureItem("huge", "file", filename="big.txt", chunks=[b"x" * 100])])}
    assert again["memo"].status == "existing" and again["huge"].status == "saved"
    assert app.counts()["captures"] == 4


def test_T26_코드는_행번호로_찾고_실행하지_않는다(app, tmp_path):
    code = 'import os\n\n# 고유문구-파란우산\nopen("OUTPUT_FILE.txt","w").write("x")\n'
    r = app.put_file("tool.py", code.encode())
    app.settle()
    res = app.c.search.execute("고유문구-파란우산")
    ev = res["hits"][0]["evidence"][0]
    assert ev["locator"] == {"kind": "lines", "line_start": 3, "line_end": 3}
    assert not list(tmp_path.rglob("OUTPUT_FILE.txt"))


def test_T26_자유메모_수정뒤_옛_버전_본문과_주석이_열린다(app):
    r = app.put_text("첫 메모 본문")
    app.settle()
    seg = app.q("SELECT id FROM segments WHERE version_id=?", r["version_id"])[0]["id"]
    ann = app.c.annotate.create(r["version_id"], "옛 버전에 단 주석", seg)
    doc = app.c.get_document.execute(r["document_id"])
    out = app.c.free_memo.execute(r["document_id"], "고친 메모 본문", doc["revision"])
    app.settle()
    old = app.c.list_segments.execute(r["version_id"])
    assert old["segments"][0]["text"] == "첫 메모 본문" and old["annotations"][0]["id"] == ann["id"]
    assert out["version_id"] != r["version_id"]


def test_T05_띄어쓰기_변형_정확_금액_메모_별칭_교정(app):
    r = app.put_text("무선 마이크 대여 2대 350,000원 견적")
    app.settle()
    assert app.c.search.execute("무선마이크")["total"] == 1
    assert app.c.search.execute("350000")["total"] == 1
    seg = app.q("SELECT id FROM segments WHERE version_id=?", r["version_id"])[0]["id"]
    app.c.annotate.create(r["version_id"], "엄마가 추천한 업체")
    assert app.c.search.execute("엄마가 추천")["total"] == 1
    app.c.override.execute(r["version_id"], seg, "무선 마이크 대여 2대 350,000원 견적 (정정: 핀마이크)", None)
    assert app.c.search.execute("핀마이크")["hits"][0]["evidence"][0]["label"].endswith("교정값")  # 즉시 검색
    app.c.deps.db  # 재추출 뒤에도 유지
    with app.c.deps.db.uow() as tx:
        tx.x("INSERT INTO jobs(id, version_id, stage, fingerprint, status, created_at, updated_at) VALUES ('j-re', ?, 'extract', 're', 'queued', 'x', 'x')", r["version_id"])
    app.settle()
    assert app.c.search.execute("핀마이크")["total"] == 1


def test_T11_별칭은_고른_자료에만_붙고_삭제하면_사유가_사라진다_휴지통은_안나온다(app):
    a = app.put_text("향수 패키지 시안 메모")
    app.put_text("다른 메모 내용")
    app.settle()
    al = app.c.aliases.add(a["document_id"], "분홍색 상자")
    h = app.c.search.execute("분홍색 상자")
    assert h["total"] == 1 and "개인 검색어" in h["hits"][0]["why"]
    app.c.aliases.delete(al["id"])
    assert app.c.search.execute("분홍색 상자")["total"] == 0
    app.c.aliases.add(a["document_id"], "분홍색 상자")
    app.c.trash.execute(a["document_id"])
    res = app.c.search.execute("분홍색 상자")
    assert res["total"] == 0 and all(a["document_id"] not in r["document_ids"] for r in res["relaxations"])


def test_T10_기간과_채널_완화를_실제로_실행하고_예상_수가_맞다(app):
    app.clock.set(app.clock.now().replace(month=10, day=5))  # 두 달 전 브라우저에서 저장
    app.put_text("향을 조합하는 체험 공간 패키지", channel="browser")
    app.clock.set(app.clock.now().replace(month=12, day=5))
    app.settle()
    res = app.c.search.execute("지난달 카톡에서 본 패키지")
    assert res["total"] == 0
    best = res["relaxations"][0]
    assert best["changes"] == ["기간 2개월로 확대", "채널 제한 해제"] and best["count"] == 1
    again = app.c.search.execute("패키지", conditions=best["conditions"])
    assert again["total"] == best["count"]
    assert [c["kind"] for c in res["applied_filters"]] == ["period", "channel", "text"]  # 선택 전 원질의 유지


def test_T16_캡처_검색_전후_영구_수_불변_만료_정리_승격은_한번(app):
    app.put_text("무선 마이크 대여 | 2대 | 350,000원")
    app.settle()
    before = app.counts()
    q = app.c.query_inputs.create("table", text="무선 마이크 대여\t2대\t350,000원")
    res = app.c.query_inputs.search(q["query_input_id"])
    assert len(res["sections"]["source_candidate"]) == 1
    assert app.counts() == before
    p1 = app.c.query_inputs.promote(q["query_input_id"], "pk-1")
    p2 = app.c.query_inputs.promote(q["query_input_id"], "pk-1")
    assert p1["document_id"] == p2["document_id"] and app.counts()["captures"] == before["captures"] + 1
    q2 = app.c.query_inputs.create("text", text="임시 문장")
    app.clock.advance(hours=1, seconds=1)
    from inkwell.shared.kernel import Expired
    with pytest.raises(Expired):
        app.c.query_inputs.search(q2["query_input_id"])
    assert app.c.query_inputs.sweep() >= 0
    with app.c.deps.tempdb.read() as tx:
        assert tx.val("SELECT COUNT(*) FROM query_inputs WHERE id=?", q2["query_input_id"]) == 0


@pytest.mark.skip(reason="2026-12-10 고정 카테고리 정책: 세부 주제로 필름통을 만들거나 합치지 않음(세부 주제는 태그). 새 정책은 test_v16_categories")
def test_T23_개정_첫_자료도_중심주제면_통을_만들고_둘째는_같은_통_파일명만으로는_안묶인다(app):
    a = app.put_file("회의록_0312.txt", "캡스톤 과제 회의: 졸업프로젝트 API 설계".encode())
    app.settle()
    roll = app.roll_named("졸업프로젝트")
    assert roll and app.members(roll["id"]) == [a["document_id"]] and roll["example"]  # 빈 자료실 첫 파일 → 자동 통
    b = app.put_file("메모 아무거나.txt", "졸업 프로젝트 데모 영상 촬영 계획".encode())
    c = app.put_file("졸업프로젝트_사진.txt", "졸업식 가족 사진 정리".encode())
    app.settle()
    assert app.members(roll["id"]) == sorted([a["document_id"], b["document_id"]])
    assert app.val("SELECT COUNT(*) FROM rolls WHERE kind='topic' AND deleted_at IS NULL") == 1  # 이름만 다른 통이 생기지 않음
    unsorted = [f["document_id"] for f in app.c.list_frames.execute("roll_unsorted")["frames"]]
    assert c["document_id"] in unsorted  # 파일명만으로는 묶지 않음


def test_X03_이동_직후_실패하면_DB에_반쪽_기록이_없고_재전송은_하나(app):
    app.c.deps.blobs.fail_after_move = True
    with pytest.raises(RuntimeError):
        app.c.capture.execute("rid-x3", [CaptureItem("f", "file", filename="a.txt", chunks=[b"crash"])])
    assert app.counts()["versions"] == 0 and app.counts()["captures"] == 0
    app.c.deps.blobs.fail_after_move = False
    r = app.c.capture.execute("rid-x3", [CaptureItem("f", "file", filename="a.txt", chunks=[b"crash"])])[0]
    assert r.status == "saved" and app.counts()["blobs"] == 1 and app.counts()["captures"] == 1
