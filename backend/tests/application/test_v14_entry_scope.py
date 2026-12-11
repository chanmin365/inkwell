"""2026-12-09 CG-QA-03 후속: 폴더 후보 분석의 경계 조건(모의 모델·합성 자료).
1) 같은 바이트의 파일이 여러 폴더에 있으면, 공고가 고른 폴더 항목의 이름만 모델 입력에 쓴다.
2) 후보를 고른 뒤 모델 호출 직전에 공고가 닫히거나 만료되거나 폴더가 범위에서 빠지면 보내지 않는다."""
from datetime import timedelta

import pytest

from application.test_v13_qa_fixes import env  # noqa: F401 (ChatGPT 모드 + 모의 구독 + Ollama 가드)
from inkwell.folders.application import FolderFile

SAME = "이력서\n내가 React와 TypeScript로 쇼핑몰 화면을 개발했다. 같은내용-8812".encode()


def folders(app):
    # 미선택 폴더 B를 먼저 만들어 blob_id로만 이름을 찾던 예전 경로가 B 이름을 고르게 한다
    b = app.c.create_folder.execute("fb", "비선택폴더B")["document_id"]
    app.c.add_folder_files.execute(b, [FolderFile("B경로비밀/이력서_비선택이름.md", "", [SAME])])
    a = app.c.create_folder.execute("fa", "선택폴더A")["document_id"]
    app.c.add_folder_files.execute(a, [FolderFile("A경로/이력서_선택이름.md", "", [SAME])])
    app.settle()
    return a, b


def entry_rows(app, mid):
    r = app.c.postings.get(mid)
    return [p for p in r["picks"] + r["review_candidates"] if p.get("entry")]


def test_같은_내용_파일이_여러_폴더에_있어도_고른_폴더의_이름만_보낸다(env):  # noqa: F811
    app, fake, guard = env
    a, b = folders(app)
    k = len(fake.sent_text())
    m = app.c.postings.analyze("pa", "필수: React", scope=[a], provider="chatgpt")
    app.settle()
    sent = fake.sent_text()[k:]
    assert "이력서_선택이름" in sent and "같은내용-8812" in sent
    assert "이력서_비선택이름" not in sent and "B경로비밀" not in sent and "비선택폴더B" not in sent
    rows = entry_rows(app, m["match_id"])
    assert rows and all(p["entry"]["location"].startswith("선택폴더A") for p in rows)  # 점수·근거 표시는 A 항목으로


@pytest.mark.parametrize("change", ["close", "expire", "deselect"])
def test_후보를_고른_뒤_호출_직전에_범위가_바뀌면_보내지_않는다(env, change):  # noqa: F811
    app, fake, guard = env
    a, b = folders(app)
    m = app.c.postings.analyze("pc", "필수: React", scope=[a], provider="chatgpt")
    app.c.postings.process_ai(m["match_id"])  # 공고 요건(공고 텍스트) 처리까지
    items = app.c.intake.pending_entries()
    assert items  # 후보를 고름
    k = len(fake.api_calls())
    real_parse = app.c.deps.parsers.parse

    def parse_then_change(*a_, **kw):  # 고른 직후·모델 호출 직전(파싱 다음)에 고정 순서로 범위 변경
        out = real_parse(*a_, **kw)
        if change == "close":
            app.c.postings.close(m["match_id"])
        elif change == "expire":
            with app.c.deps.tempdb.uow() as tx:
                tx.x("UPDATE posting_sessions SET expires_at=? WHERE id=?", (app.c.deps.now_dt() - timedelta(seconds=1)).isoformat(), m["match_id"])
        else:
            with app.c.deps.tempdb.uow() as tx:
                tx.x("UPDATE posting_sessions SET scope='[]' WHERE id=?", m["match_id"])
        return out
    app.c.deps.parsers.parse = parse_then_change
    out = app.c.intake.process_entry(items[0])
    app.c.deps.parsers.parse = real_parse
    assert len(fake.api_calls()) == k  # 모의 모델 호출 0건
    assert out == "dropped"  # 보내지 않음(보낸 뒤 실패한 failed와 구분)
    assert app.val("SELECT status FROM entry_analyses") == "dropped" and app.c.intake.pending_entries() == []  # 반복하지 않음
    app.settle()
    assert len(fake.api_calls()) == k


def test_범위에서_뺐다가_다시_고르면_다시_읽는다(env):  # noqa: F811
    app, fake, guard = env
    a, b = folders(app)
    m = app.c.postings.analyze("pr", "필수: React", scope=[a], provider="chatgpt")
    app.c.postings.process_ai(m["match_id"])
    item = app.c.intake.pending_entries()[0]
    with app.c.deps.tempdb.uow() as tx:
        tx.x("UPDATE posting_sessions SET scope='[]' WHERE id=?", m["match_id"])
    assert app.c.intake.process_entry(item) == "dropped"
    app.c.intake.set_scope(m["match_id"], [a])
    app.settle()
    assert entry_rows(app, m["match_id"])


def test_여러_공고가_같은_파일을_참조해도_공고별_선택_범위를_지킨다(env):  # noqa: F811
    app, fake, guard = env
    a, b = folders(app)
    k = len(fake.sent_text())
    p1 = app.c.postings.analyze("p1", "필수: React", scope=[a], provider="chatgpt")
    p2 = app.c.postings.analyze("p2", "필수: React", scope=[b], provider="chatgpt")
    app.settle()
    sent = fake.sent_text()[k:]
    assert sent.count("같은내용-8812") == 1  # 내용 단위 캐시: 한 번만 보냄
    assert not ("이력서_선택이름" in sent and "이력서_비선택이름" in sent)  # 두 폴더 이름이 섞이지 않음
    for mid, root in ((p1["match_id"], "선택폴더A"), (p2["match_id"], "비선택폴더B")):
        rows = entry_rows(app, mid)
        assert rows and all(p["entry"]["location"].startswith(root) for p in rows)
