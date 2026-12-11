"""QA-03: 조건을 완화한 검색에서 목록·요약 카드·‘검색 결과 모으기’가 같은 조건과 결과 ID를 쓴다."""
from support.harness import App

A = "QA 오로라 장학금 1차 공지\n\n오로라 장학금 신청은 12월 10일까지입니다."
B = "QA 오로라 장학금 연장 공지\n\n오로라 장학금 신청 마감을 12월 17일로 연장합니다."
Q = "지난달 카톡에서 받은 오로라 장학금"


def test_완화한_조건의_목록과_요약카드_모으기가_같은_두건(tmp_path):
    app = App(tmp_path, {})
    ids = {app.put_file("a.txt", A.encode(), channel="drop")["document_id"], app.put_file("b.txt", B.encode(), channel="drop")["document_id"]}
    app.settle()
    first = app.c.search.execute(Q)
    assert first["total"] == 0
    sug = first["relaxations"][0]  # 화면의 ‘기간 조건 해제 + 채널 제한 해제 → 2개’
    assert sug["changes"] == ["기간 조건 해제", "채널 제한 해제"] and sug["count"] == 2
    relaxed = sug["conditions"]
    listed = app.c.search.execute(Q, relaxed, limit=None)
    assert {h["document_id"] for h in listed["hits"]} == ids  # 화면 목록
    card = app.run(Q, conditions={"intent": "find", "query": Q, "filters": relaxed})
    assert card["status"] == "succeeded" and card["result"]["total"] == 2  # 요약 카드(모델 해석 없이 같은 칩)
    assert {s["document_id"] for s in card["result"]["result_snapshot"]} == ids
    got = app.run(source_run_id=card["run_id"], collect_mode="all", target_roll_name="QA 장학금 모음")
    assert got["status"] == "succeeded" and {a["document_id"] for a in got["result"]["added"]} == ids
    # 원래 조건으로 되돌리면 다시 0건으로 일치
    back = app.run(Q, conditions={"intent": "find", "query": Q, "filters": first["applied_filters"]})
    assert back["result"]["total"] == 0
