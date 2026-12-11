"""2026-12-10 수정본 비교 흐름: 한글 파일명 오타 + 수정본 표기 + 본문 약 44% → 후보, 이미 올린 두 자료를 재업로드 없이 잇기.
합성 DOCX(python-docx)를 실제 파서로 읽어 기존 후보·비교·확정 로직을 그대로 지난다."""
from support.harness import tok
import io
import unicodedata

import docx
import pytest

from inkwell.shared.kernel import Conflict, Invalid, NotInScope
from inkwell.versions.domain import revision_clues, version_mark
from support.harness import App

COMMON = ["인도네시아 자카르타와 수라바야의 20대 소비자는 매운 간식을 즐기며 한국 드라마의 영향으로 분식에 대한 관심이 높다.",
          "현지 할랄 인증을 받은 고추장 원료를 사용하고 돼지고기 성분이 없는 어묵을 별도로 조달해야 한다.",
          "초기 진출은 쇼핑몰 푸드코트 입점과 배달앱 판매를 함께 운영하는 방식으로 위험을 줄인다.",
          "가격은 1인분 3만5천 루피아로 책정하고 세트 메뉴로 객단가를 높인다."]
ADDS = ["환율 변동에 대비해 원료 수입 계약을 분기 단위로 나누고 현지 대체 원료 공급처 두 곳을 확보한다.",
        "출시 첫 달에는 대학가 시식 행사와 인플루언서 협업으로 인지도를 높인다.",
        "매장 인력은 현지 채용 직원 8명과 한국 본사 파견 조리 교육 담당 1명으로 구성한다.",
        "2년 차에는 반둥과 메단으로 확장하고 가맹 사업 전환 여부를 검토한다.",
        "위생 점검은 월 1회 외부 기관에 맡기고 결과를 매장에 게시한다."]
OLD_NAME = "QA합성_떢볶이_인도네시아_진출전략.docx"
NEW_NAME = "QA합성_떡볶이_인도네시아_진출전략_수정본.docx"


def build(paras, table):
    d = docx.Document()
    for kind, t in paras:
        d.add_heading(t, level=1) if kind == "h" else d.add_paragraph(t)
    tb = d.add_table(rows=len(table), cols=len(table[0]))
    for i, row in enumerate(table):
        for j, c in enumerate(row):
            tb.cell(i, j).text = c
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def old_docx():
    return build([("h", "1. 시장 개요"), ("p", COMMON[0]), ("h", "2. 원료 조달"), ("p", COMMON[1]), ("h", "3. 진출 방식"), ("p", COMMON[2]),
                  ("h", "4. 가격 전략"), ("p", COMMON[3]), ("p", "부록: 떢볶이 소스 배합표와 경쟁 브랜드 목록을 첨부한다.")],
                 [["항목", "금액"], ["초기 투자", "8억 루피아"], ["월 임대료", "4천만 루피아"]])


def new_docx():
    return build([("h", "핵심 요약"), ("p", "할랄 인증 원료와 푸드코트·배달앱 병행 진출로 18개월 안에 매장 12곳을 연다. 첫해 매출 목표는 42억 루피아다."),
                  ("h", "1. 진출 방식"), ("p", COMMON[2]), ("h", "2. 시장 개요"), ("p", COMMON[0]), ("h", "3. 원료 조달과 위험 관리"), ("p", COMMON[1])]
                 + [("p", x) for x in ADDS] + [("h", "4. 가격과 판촉"), ("p", COMMON[3]), ("p", "부록: 떡볶이 소스 배합표와 경쟁 브랜드 목록, 매장별 손익 추정표를 첨부한다.")],
                 [["항목", "금액"], ["초기 투자", "9억 루피아"], ["월 임대료", "4천만 루피아"], ["마케팅", "1억 루피아"]])


def other_report():  # 이름만 비슷한 다른 보고서(본문 다름)
    return build([("h", "베트남 하노이 쌀국수 시장"), ("p", "하노이 직장인의 아침 식사 습관과 쌀국수 프랜차이즈 경쟁 현황을 조사했다."),
                  ("p", "호찌민 1군의 임대료는 제곱미터당 월 120달러 수준이다.")], [["도시", "점포"], ["하노이", "40"]])


# ───────────── 파일명 규칙(도메인) ─────────────
def test_NFD_한글_파일명도_버전_표기를_찾는다():
    nfd = unicodedata.normalize("NFD", NEW_NAME)
    assert version_mark(nfd) == version_mark(NEW_NAME) and version_mark(nfd)[1] == "수정본"


@pytest.mark.parametrize("new,old,sim,expect", [
    (NEW_NAME, OLD_NAME, 0.44, True),                                     # 한 글자 오타 + 수정본 + 44%
    (NEW_NAME, OLD_NAME, 0.20, False),                                    # 이름만 비슷
    ("QA합성_떡볶이_인도네시아_진출전략.docx", OLD_NAME, 0.44, False),     # 버전 표기 없음
    ("QA합성_떡볶이_베트남_진출전략_수정본.docx", OLD_NAME, 0.44, False),  # 두 글자 이상 다름
    ("report_v2.docx", "repart.docx", 0.44, False),                       # 한글 아님(이 규칙 밖)
    ("완전히다른문서_수정본.docx", OLD_NAME, 0.72, True),                  # 기존 70% 규칙 유지
])
def test_오타_규칙은_세_단서가_모두_있을_때만(monkeypatch, new, old, sim, expect):
    import inkwell.versions.domain as vd
    monkeypatch.setattr(vd, "text_similarity", lambda a, b: sim)
    assert revision_clues(new, old, "a", "b").candidate is expect


# ───────────── 일반 업로드(실제 DOCX) ─────────────
@pytest.fixture
def app(tmp_path):
    return App(tmp_path)


def test_오타_파일명_수정본을_일반_업로드하면_처리함에_후보가_뜬다(app):
    o = app.put_file(OLD_NAME, old_docx())
    app.settle()
    n = app.put_file(unicodedata.normalize("NFD", NEW_NAME), new_docx())  # 맥에서 끌어 넣은 이름(NFD)
    app.settle()
    c = next(x for x in app.c.version_candidates.list() if x["new"]["document_id"] == n["document_id"] and x["old"]["document_id"] == o["document_id"])
    assert any("한 글자 차이" in x for x in c["clues"]) and any("수정본" in x for x in c["clues"])
    pct = next(int(x.split("%")[0].split()[-1]) for x in c["clues"] if "겹침" in x)
    assert 40 <= pct <= 50


def test_이름만_비슷한_다른_보고서는_후보가_아니다(app):
    app.put_file(OLD_NAME, old_docx())
    app.settle()
    x = app.put_file(NEW_NAME, other_report())
    app.settle()
    assert not [c for c in app.c.version_candidates.list() if c["new"]["document_id"] == x["document_id"]]


# ───────────── 이미 올린 자료 잇기 ─────────────
def separate_pair(app):
    o = app.put_file("보고서원본A.docx", old_docx())
    n = app.put_file("전혀다른이름B.docx", new_docx())  # 이름이 달라 자동 후보가 안 생기는 상태(44% < 70%)
    app.settle()
    assert not app.c.version_candidates.list()
    return o["document_id"], n["document_id"]


def counts(app):
    return {t: app.val(f"SELECT COUNT(*) FROM {t}") for t in ("documents", "versions", "version_candidates")}


def test_이미_올린_두_자료를_재업로드_없이_비교하고_확정하면_원본은_이전_버전(app):
    o, n = separate_pair(app)
    blobs = app.val("SELECT COUNT(*) FROM blobs")
    r = app.c.version_candidates.link(o, n)
    assert app.val("SELECT COUNT(*) FROM blobs") == blobs  # 재업로드 없음
    v = app.c.version_candidates.get(r["id"])
    assert v["old"]["document_id"] == o and v["new"]["document_id"] == n
    texts = " ".join(f"{c['kind']}:{c['text']}" for c in v["compare"]["changes"])
    assert "added" in texts and "핵심 요약" in texts  # 핵심 요약 추가
    assert "원료 조달과 위험 관리" in texts  # 목차(장 제목) 변경
    versions = app.val("SELECT COUNT(*) FROM versions")
    res = app.c.version_candidates.decide(r["id"], "accept_keep", v["old"]["version_id"], token=tok(app, r["id"]))
    assert res["document_id"] == o and res["current_version_id"] == v["new"]["version_id"] and res["previous_version_id"] == v["old"]["version_id"]
    assert app.val("SELECT COUNT(*) FROM versions WHERE document_id=?", o) == 2 and app.val("SELECT COUNT(*) FROM documents WHERE id=?", n) == 0
    assert app.val("SELECT predecessor_id FROM versions WHERE id=?", v["new"]["version_id"]) == v["old"]["version_id"]
    assert app.val("SELECT COUNT(*) FROM versions") == versions  # 옮겨 붙임(새로 생기거나 사라지지 않음)
    with pytest.raises((Conflict, NotInScope)):  # 같은 관계 반복 등록 방지
        app.c.version_candidates.link(o, n)


def test_같은_자료·반복_선택·취소는_변화가_없다(app):
    o, n = separate_pair(app)
    with pytest.raises(Invalid):
        app.c.version_candidates.link(o, o)
    r1 = app.c.version_candidates.link(o, n)
    snap = counts(app)
    r2 = app.c.version_candidates.link(o, n)  # 같은 파일 다시 선택
    assert r2["id"] == r1["id"] and r2["existing"] and counts(app) == snap
    # 확인을 취소(결정하지 않음) → 두 자료 현재 상태 그대로
    assert app.val("SELECT COUNT(*) FROM versions WHERE document_id=?", o) == 1 and app.val("SELECT COUNT(*) FROM documents WHERE id=?", n) == 1
    app.c.version_candidates.decide(r1["id"], "accept_keep", token=tok(app, r1["id"]))
    app.c.version_candidates.decide(r1["id"], "accept_keep", token=tok(app, r1["id"]))  # 확정 재전송
    assert app.val("SELECT COUNT(*) FROM versions WHERE document_id=?", o) == 2


def test_여러_버전이_있는_자료는_수정본으로_고를_수_없다(app):
    o, n = separate_pair(app)
    r = app.c.version_candidates.link(o, n)
    app.c.version_candidates.decide(r["id"], "accept_keep", token=tok(app, r["id"]))
    x = app.put_file("세번째.docx", other_report())["document_id"]
    app.settle()
    with pytest.raises(Invalid):
        app.c.version_candidates.link(x, o)  # o는 이제 버전 2개
