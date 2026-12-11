"""RT-02(2026-12-09 재검수): 품목코드 열이 있는 XLSX에서 OLD-21 삭제 + NEW-85 추가가
같은 자리라는 이유로 '단가 변경'과 코드 델타(-64)로 보이던 결함. 합성 자료."""
import io

import pytest

from inkwell.versions.domain import num_delta
from application.test_v10_qa_table_diff import app, revise  # noqa: F401  (같은 하네스)

openpyxl = pytest.importorskip("openpyxl")
HEAD = ["품목코드", "품목", "수량", "단가"]


def book(sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in [HEAD, *rows]:
            ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


DRAFT = {
    "장비": [["CAM-01", "카메라 바디", 1, 900000], ["OLD-21", "렌즈 구형", 1, 50000], ["LIT-03", "조명", 2, 120000]],
    "소모품": [["BAT-07", "배터리", 4, 30000], ["OLD-21", "필터 구형", 2, 15000], ["SD-11", "메모리", 3, 25000]],
    "인력": [["PER-01", "촬영 감독", 1, 500000]],
}
REVISED = {
    "장비": [["CAM-01", "카메라 바디", 1, 950000], ["NEW-85", "대여 삼각대", 1, 65000], ["LIT-03", "조명", 2, 120000]],
    "소모품": [["BAT-07", "배터리", 4, 30000], ["SD-11", "메모리", 3, 25000], ["NEW-85", "필터 신형", 2, 18000]],
    "인력": [["PER-01", "촬영 감독", 1, 500000]],
}


def test_숫자_델타는_순수_숫자_열에만():
    assert num_delta("품목코드", "OLD-21", "NEW-85") == ""
    assert num_delta("단가", "50000", "65000") != ""
    assert num_delta("품목", "A-1", "A-3") == ""  # 문자열 안 숫자


def test_품목코드로_행을_맞춘다(app):
    _, _, _, cmp = revise(app, "QA 품목코드 견적_초안.xlsx", book(DRAFT), "QA 품목코드 견적_수정본.xlsx", book(REVISED))
    ch = cmp["changes"]
    texts = [c["text"] for c in ch]
    for sheet in ("장비", "소모품"):
        mine = [c for c in ch if f"‘{sheet}’" in c["text"]]
        rem = [c for c in mine if c["kind"] == "removed"]
        add = [c for c in mine if c["kind"] == "added"]
        assert len(rem) == 1 and "OLD-21" in rem[0]["text"], texts
        assert len(add) == 1 and "NEW-85" in add[0]["text"], texts
    assert not any("-64" in t or "OLD-21 → NEW-85" in t for t in texts), texts
    assert not any("‘인력’" in t for t in texts)
    # 같은 코드의 단가 변경은 셀 변경, 양쪽 원문 셀을 연다
    cam = [c for c in ch if c["kind"] == "changed" and "900000 → 950000" in c["text"]]
    assert len(cam) == 1 and cam[0]["left"]["cell"] == "D2" and cam[0]["right"]["cell"] == "D2", texts
    assert not any(c.get("ambiguous") for c in ch)


def test_코드가_겹치면_모호하다고_알린다(app):
    dup = {"장비": [["X-1", "A", 1, 100], ["X-1", "B", 1, 200]]}
    dup2 = {"장비": [["X-1", "A", 1, 100], ["X-1", "C", 1, 300]]}
    _, _, _, cmp = revise(app, "겹침_v1.xlsx", book(dup), "겹침_v2.xlsx", book(dup2))
    amb = [c for c in cmp["changes"] if c.get("ambiguous")]
    assert amb and "겹쳐요" in amb[0]["ambiguous"], cmp["changes"]
