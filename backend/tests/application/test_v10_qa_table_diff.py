"""QA-02(2026-12-08 브라우저 QA): CSV 초안·수정본 비교에서 파일명(=표시용 시트 이름)이 달라 모든 행이 삭제·추가로 나오던 결함.
표의 동일성은 표시 이름과 분리해 짝짓고(CSV·단일 시트는 하나끼리), 여러 시트 엑셀은 같은 이름 시트만 맞춘다. 합성 자료."""
from support.harness import tok
import io
import uuid

import pytest

from inkwell.catalog.application import CaptureItem
from inkwell.versions.domain import pair_tables
from support.harness import App

DRAFT = "품목,수량,단가,합계\nQE무선마이크,2,350000,700000\n스피커,1,200000,200000\n비고,0,0,0\n"
REVISED = "품목,수량,단가,합계\nQE무선마이크,2,420000,840000\n스피커,1,200000,200000\n비고,0,0,0\n"


@pytest.fixture
def app(tmp_path):
    return App(tmp_path)


def revise(app, first_name, first, second_name, second):
    a = app.put_file(first_name, first)
    app.settle()
    r = app.c.capture.execute(str(uuid.uuid4()), [CaptureItem("f", "file", "drop", filename=second_name, chunks=[second], revision_of=a["document_id"])])[0]
    app.settle()
    cid = app.q("SELECT c.id FROM version_candidates c JOIN versions v ON v.id=c.new_version_id WHERE v.document_id=?", r.document_id)[0]["id"]
    return a, r, cid, app.c.version_candidates.get(cid)["compare"]


def test_표_짝짓기_규칙():
    assert pair_tables(["견적_초안"], ["견적_수정본"]) == {"견적_수정본": "견적_초안"}  # 표가 하나뿐이면 이름이 달라도
    assert pair_tables(["견적", "메모"], ["견적", "일정"]) == {"견적": "견적"}  # 여러 시트: 같은 이름만


def test_CSV_수정본은_바뀐_두_셀만_양쪽_위치와_함께(app):
    a, r, cid, cmp = revise(app, "QA 오로라 음향 견적_초안.csv", DRAFT.encode(), "QA 오로라 음향 견적_수정본.csv", REVISED.encode())
    ch = cmp["changes"]
    assert len(ch) == 2, [c["text"] for c in ch]
    texts = " / ".join(c["text"] for c in ch)
    assert "350000 → 420000" in texts and "700000 → 840000" in texts and "QE무선마이크" in texts
    assert not any(w in texts for w in ("스피커", "비고", "품목"))
    assert all(c["kind"] == "changed" and c["left"]["segment_id"] and c["right"]["segment_id"] for c in ch)
    assert [(c["left"]["cell"], c["right"]["cell"]) for c in ch] == [("C2", "C2"), ("D2", "D2")]  # 셀 단위 원문 위치
    rows = [x for x in cmp.get("rows") or []]  # 항목 단위 비교(AI 요청의 수정본 비교)도 같은 규칙
    assert [x["kind"] for x in rows] == ["changed"]
    # 최신본 지정 + 이전 버전만 휴지통 → 복원
    app.c.version_candidates.decide(cid, "accept_trash_old", expected_old_version_id=a["version_id"], token=tok(app, cid))
    holder = next(t for t in app.c.list_documents.execute("trash")["items"] if t.get("version_of") == a["document_id"])
    app.c.restore.execute(holder["document_id"])
    doc = app.c.get_document.execute(a["document_id"])
    assert doc["current_version_id"] == r.version_id and {v["version_id"] for v in doc["versions"]} == {a["version_id"], r.version_id}


def test_CSV_실제_행_삽입과_삭제는_그대로_보인다(app):
    added = DRAFT.replace("스피커,1", "케이블,4,5000,20000\n스피커,1").replace("비고,0,0,0\n", "")
    _, _, _, cmp = revise(app, "음향_초안.csv", DRAFT.encode(), "음향_최종.csv", added.encode())
    kinds = sorted((c["kind"], c["text"]) for c in cmp["changes"])
    assert [k for k, _ in kinds] == ["added", "removed"], kinds
    assert "케이블" in kinds[0][1] and "비고" in kinds[1][1]


def test_여러_시트_엑셀은_시트별로_따로(app):
    openpyxl = pytest.importorskip("openpyxl")

    def book(price, memo_sheet):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "견적"
        for row in (["품목", "수량", "단가", "합계"], ["무선마이크", 2, price, 2 * price], ["스피커", 1, 200000, 200000]):
            ws.append(row)
        m = wb.create_sheet(memo_sheet)
        for row in (["항목", "내용", "담당"], ["리허설", "5월 16일", "음향팀"]):
            m.append(row)
        b = io.BytesIO()
        wb.save(b)
        return b.getvalue()
    _, _, _, cmp = revise(app, "음향견적_v1.xlsx", book(350000, "메모"), "음향견적_v2.xlsx", book(420000, "일정"))
    texts = [c["text"] for c in cmp["changes"]]
    assert any("시트 ‘견적’" in t and "350000 → 420000" in t for t in texts), texts
    assert any("‘메모’ 행 삭제" in t for t in texts) and any("‘일정’ 행 추가" in t for t in texts)  # 다른 시트끼리 섞지 않음
