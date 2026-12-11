"""실제 형식 파일 → 실제 파서·OCR(tesseract kor+eng) → 검색·원문 위치 (T03·T06·T12·T14·T15·T17·T26·T08·X01).

AI 단계만 ScriptedAi(개발용 페이크)이고, 파서·OCR·시각 특징·DB·원본 저장은 실제 어댑터다.
"""
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from inkwell.adapters.parsers.formats import ocr_image
from support.harness import App

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract 없음")
FIX = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    import importlib.util

    spec = importlib.util.spec_from_file_location("build", FIX / "build.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    out = tmp_path_factory.mktemp("fx")
    files = m.build(out)
    app = App(tmp_path_factory.mktemp("lib"), {"학교 축제": ["학교 축제"], "장학금": ["장학금"], "향수 체험": ["향수 체험", "향을 조합"]}, ocr=ocr_image)
    ids = {}
    order = [n for n in files if n not in ("견적_A업체_v2.xlsx",)]
    for name in order:
        ch = "kakao" if name == "향패키지_캡처.png" else "drop"
        ids[name] = app.put_file(name, (out / name).read_bytes(), channel=ch)
    v1 = ids["견적_A업체_v1.xlsx"]
    ids["견적_A업체_v2.xlsx"] = app.put_file("견적_A업체_v2.xlsx", (out / "견적_A업체_v2.xlsx").read_bytes(), document_id=v1["document_id"])
    app.settle()
    return app, ids, json.loads((out / "answers.json").read_text()), out


def test_T03_형식별_정답문구가_해당_위치로_간다(lib):
    app, ids, ans, _ = lib
    for name, exp in ans["T03"].items():
        res = app.c.search.execute(exp["query"], with_semantic=False)
        hit = next((h for h in res["hits"] if h["document_id"] == ids[name]["document_id"]), None)
        assert hit, (name, [h["title"] for h in res["hits"]])
        loc = hit["evidence"][0]["locator"]
        if "locator" in exp:
            assert {k: loc[k] for k in exp["locator"]} == exp["locator"], (name, loc)
        else:
            assert loc["kind"] == exp["locator_kind"], (name, loc)
            for k in ("para", "page", "slide"):
                if k in exp:
                    assert loc[k] == exp[k], (name, loc)
            if "t_start" in exp:
                assert loc["t_start"] == exp["t_start"]


def test_T03_PDF_사각형은_원본_크기_기준_정규화(lib):
    app, ids, _, _ = lib
    h = app.c.search.execute("소화기 위치", with_semantic=False)["hits"][0]["evidence"][0]
    x0, y0, x1, y1 = h["locator"]["rect"]
    assert 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1 and y0 < 0.3


def test_다중시트_수식은_계산값_미확인과_구별(lib):
    app, ids, _, _ = lib
    segs = app.c.list_segments.execute(ids["다중시트_예산.xlsx"]["version_id"])["segments"]
    row = next(s for s in segs if "현수막" in s["text"])
    cell = [c for c in row["cells"]["cells"] if c["col"] == "D"][0]
    assert cell["formula"] and cell["display"] == "계산값 미확인"


def test_손상_파일은_원본_보관과_상태_표시(lib):
    app, ids, _, out = lib
    v = ids["손상.pdf"]["version_id"]
    assert app.val("SELECT text_status FROM versions WHERE id=?", v) == "unsupported"
    data, _, _ = app.c.open_original.execute(v)
    assert hashlib.sha256(data).hexdigest() == hashlib.sha256((out / "손상.pdf").read_bytes()).hexdigest()


def test_T06_A업체_v1_v2_비교와_v1_원문(lib):
    app, ids, ans, _ = lib
    v1, v2 = ids["견적_A업체_v1.xlsx"]["version_id"], ids["견적_A업체_v2.xlsx"]["version_id"]
    cmp = app.c.compare.execute(v1, v2)
    mic = next(r for r in cmp["rows"] if "무선마이크" in r["key"])
    assert mic["deltas"]["단가"]["delta"] == ans["T06"]["단가"] and mic["deltas"]["금액" if "금액" in mic["deltas"] else "합계"]["delta"] == ans["T06"]["합계"]
    assert "수량" not in mic["deltas"] and all(r["kind"] != "removed" for r in cmp["rows"])
    a = app.c.annotate.create(v1, "v1에 단 메모")
    assert app.c.list_segments.execute(a["version_id"])["version"]["version_id"] == v1


def test_T02_복사본은_같은_바이트라_같은_문서(lib):
    app, ids, _, _ = lib
    assert ids["A업체 견적 복사본.xlsx"]["document_id"] == ids["견적_A업체_v1.xlsx"]["document_id"]


def test_T12_연장_공지_5월17일_채택_다른_학기_별도(lib):
    app, ids, _, _ = lib
    r = app.c.answers.execute("한빛장학금 마감 언제야?")
    assert r["status"] == "resolved" and r["applied"]["value"] == "2026-05-17", r["reason"]
    assert any(g["applied"] and g["applied"]["value"] == "2026-11-10" for g in r["groups"])


def test_X01_A업체_단가는_A업체_셀을_인용(lib):
    app, ids, _, _ = lib
    r = app.c.answers.execute("A업체 무선 마이크 단가 얼마야?")
    assert r["status"] in ("resolved", "conflict")
    assert all(c["document_id"] == ids["견적_A업체_v1.xlsx"]["document_id"] for c in r["candidates"])
    assert r["candidates"][0]["entity_evidence"]


def test_T14_v1_행_캡처로_검색하면_v1_A8_D8과_B업체_같은행(lib):
    app, ids, _, _ = lib
    q = app.c.query_inputs.create("table", text="무선 마이크 대여\t2\t175,000\t350,000")
    res = app.c.query_inputs.search(q["query_input_id"])
    src = {h["document_id"]: h for h in res["sections"]["source_candidate"]}
    a = src[ids["견적_A업체_v1.xlsx"]["document_id"]]
    assert a["version_id"] == ids["견적_A업체_v1.xlsx"]["version_id"] and a["old_version"]
    assert a["evidence"][0]["locator"]["range"] == "A8:D8" and a["evidence"][0]["locator"]["sheet"] == "음향"
    q2 = app.c.query_inputs.create("table", text="무선 마이크 대여\t2")
    res2 = app.c.query_inputs.search(q2["query_input_id"])
    assert ids["견적_B업체.xlsx"]["document_id"] in {h["document_id"] for h in res2["sections"]["source_candidate"]}


def test_T15_로고만으로_시각_후보_명함에서_업체가_입증되면_연결(lib):
    app, ids, _, out = lib
    q = app.c.query_inputs.create("image", (out / "로고.png").read_bytes(), filename="로고-검색.png", mime="image/png")
    res = app.c.query_inputs.search(q["query_input_id"])
    vis = {h["document_id"]: h for h in res["sections"]["visual"]}
    card = ids["명함_하늘음향.png"]["document_id"]
    assert card in vis and vis[card]["identity"] and "하늘음향" in vis[card]["identity"]["entity"]


def test_T26_README와_py_고유문구_행_코드_미실행(lib, tmp_path):
    app, ids, _, _ = lib
    h = app.c.search.execute("초록사과-2210", with_semantic=False)["hits"][0]
    assert h["evidence"][0]["locator"] == {"kind": "lines", "line_start": 3, "line_end": 3}
    h2 = app.c.search.execute("파란우산-7391", with_semantic=False)["hits"][0]
    assert h2["evidence"][0]["locator"]["kind"] == "block" and h2["evidence"][0]["locator"]["heading"] == ["큐시트 도구", "고유문구"]
    assert not list(Path(app.c.deps.settings.data_dir).rglob("SHOULD_NOT_EXIST.txt"))


def test_T10_분홍_캡처는_색으로도_찾는다(lib):
    app, ids, _, _ = lib
    res = app.c.search.execute("분홍색 패키지", with_semantic=False)
    assert ids["향패키지_캡처.png"]["document_id"] in [h["document_id"] for h in res["hits"]]


def test_T08_회의록이_배치도를_직접_지목하면_explicit_관계(lib):
    app, ids, _, _ = lib
    g = app.c.graph.execute()
    meet, booth = ids["회의록_부스.md"]["document_id"], ids["부스배치도.pptx"]["document_id"]
    rel = next(e for e in g["edges"] if e["type"] == "relation" and {e["source"], e["target"]} == {f"doc:{meet}", f"doc:{booth}"} and e["origin"] == "explicit")
    r = app.c.relations.review(rel["id"], "confirm")
    assert r["origin"] == "explicit" and r["review_state"] == "confirmed"
    inferred = next((e for e in g["edges"] if e["type"] == "relation" and e["origin"] == "inferred"), None)
    if inferred:
        r2 = app.c.relations.review(inferred["id"], "confirm")
        assert r2["origin"] == "inferred"  # 확정해도 제안 출처 보존
        app.c.relations.review(inferred["id"], "hide")
        from inkwell.extraction.application import reclassify
        reclassify(app.c.deps)
        assert app.c.relations.get(inferred["id"])["review_state"] == "hidden"
        assert app.c.relations.review(inferred["id"], "restore")["review_state"] == "suggested"


def test_T17_빈_대상으로_백업_복원하면_해시_메모_옛버전_위치가_같다(lib, tmp_path):
    from inkwell.adapters.db import Database
    from inkwell.ops.application import create_backup, restore_backup, verify_backup

    app, ids, _, _ = lib
    v1 = ids["견적_A업체_v1.xlsx"]["version_id"]
    app.c.annotate.create(v1, "백업 전 메모")
    data_dir = Path(app.c.deps.settings.data_dir)
    b = create_backup(str(data_dir / "inkwell.db"), str(data_dir / "originals"), str(tmp_path / "bk"))
    assert not verify_backup(str(tmp_path / "bk"))
    man = (tmp_path / "bk" / "manifest.json").read_text(encoding="utf-8")
    assert "temp.db" not in man
    target = tmp_path / "restored"
    r = restore_backup(str(tmp_path / "bk"), str(target))
    assert r["ok"]
    db = Database(str(target / "inkwell.db"))
    with db.read() as tx:
        assert tx.val("SELECT COUNT(*) FROM annotations WHERE body='백업 전 메모'") == 1
        assert tx.val("SELECT COUNT(*) FROM versions WHERE id=?", v1) == 1
        for row in tx.q("SELECT sha256, storage_key FROM blobs"):
            assert hashlib.sha256((target / "originals" / row["storage_key"]).read_bytes()).hexdigest() == row["sha256"]
    # 해시가 틀린 백업은 현재 자료실을 유지
    victim = next((tmp_path / "bk" / "originals").rglob("*"), None)
    while victim and victim.is_dir():
        victim = next(victim.iterdir())
    victim.write_bytes(b"tampered")
    bad = restore_backup(str(tmp_path / "bk"), str(tmp_path / "restored2"))
    assert not bad["ok"] and bad["reason"] == "hash_mismatch"
