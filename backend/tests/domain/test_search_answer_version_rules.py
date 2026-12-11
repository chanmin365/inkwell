"""R03·R06·R07·R04·R11 판정 규칙 — T06·T10·T12·T13·X01, 선반 정렬."""
from datetime import date, datetime, timezone
from decimal import Decimal

from inkwell.answers.domain import Fact, parse_question, resolve_fact
from inkwell.classification.domain import DocTopics, TopicRoll, assign_rolls
from inkwell.rolls.domain import MembershipView, ClassifierProposal, ShelfRoll, order_shelf, plan_reclassify
from inkwell.search.domain import Condition, SEOUL, parse_query, plan_relaxations, resolve_period
from inkwell.shared.kernel import Evidence, Locator, compact
from inkwell.versions.domain import Identity, Row, compare_tables, judge_version, normalize_url

NOW = datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc)  # 서울 12/5 12:00


def test_지난달은_이전달_1일_이상_이번달_1일_미만():
    p = resolve_period("지난달", NOW, SEOUL)
    assert p.start == datetime(2026, 11, 1, tzinfo=SEOUL) and p.end == datetime(2026, 12, 1, tzinfo=SEOUL)
    assert not p.contains(datetime(2026, 12, 1, tzinfo=SEOUL)) and p.contains(datetime(2026, 11, 30, 23, 59, tzinfo=SEOUL))


def test_1월의_지난달은_작년_12월():
    p = resolve_period("지난달", datetime(2027, 1, 3, tzinfo=SEOUL), SEOUL)
    assert p.start == datetime(2026, 12, 1, tzinfo=SEOUL)


def test_질의를_기간_채널_색_텍스트_칩으로_나눈다():
    q = parse_query("지난달 카톡에서 본 분홍색 패키지", NOW)
    kinds = sorted(c.kind for c in q.conditions)
    assert kinds == ["channel", "color", "period", "text"]
    assert q.text_terms() == ["패키지"]


def test_T10_기간_확대와_채널_해제를_함께_해야_정답이_나온다():
    docs = {"pkg": {"saved": datetime(2026, 10, 5, tzinfo=SEOUL), "channel": "browser"}}
    q = parse_query("지난달 카톡에서 본 패키지", NOW)

    def run(conds):
        out = []
        for d, m in docs.items():
            ok = True
            for c in conds:
                if c.kind == "period" and not c.value.contains(m["saved"]):
                    ok = False
                if c.kind == "channel" and c.value != m["channel"]:
                    ok = False
            if ok:
                out.append(d)
        return out

    assert run(q.conditions) == []
    rel = plan_relaxations(q.conditions, run)
    assert rel and rel[0].changes == ("기간 2개월로 확대", "채널 제한 해제") and rel[0].count == 1


def ev(doc, para=1):
    return Evidence(f"v-{doc}", Locator("block", para=para), "…", f"s-{doc}")


def F(doc, d, kind=None, official=True, captured="2026-05-01", period="2026-1학기"):
    return Fact("한빛장학금", "마감일", d, str(d), ev(doc), doc, doc, None, period, None, kind, None, None, None, captured, official)


def test_T12_명시적_연장_공지를_채택하고_나중에_저장한_캡처와_무관하다():
    facts = [F("first", date(2026, 5, 10)), F("ext", date(2026, 5, 17), "extension"), F("chat", date(2026, 5, 12), official=False, captured="2026-06-01"),
             F("other", date(2026, 11, 10), period="2026-2학기")]
    r = resolve_fact(parse_question("한빛장학금 마감 언제야?"), facts)
    assert r.status == "resolved" and r.applied.value == date(2026, 5, 17)
    assert len(r.candidates) == 3 and len(r.groups) == 1  # 다른 학기는 따로


def test_T13_우선순위를_정할_수_없으면_conflict():
    r = resolve_fact(parse_question("한빛장학금 마감 언제야?"), [F("a", date(2026, 5, 10)), F("b", date(2026, 5, 20))])
    assert r.status == "conflict" and r.applied is None


def test_T13_예상과_확정_다른_통화는_모순이_아니다():
    def M(doc, v, cur, q):
        return Fact("축제 예산", "금액", Decimal(v), v, ev(doc), doc, doc, cur, None, q)
    r = resolve_fact(parse_question("축제 예산 얼마야?"), [M("a", "100", "KRW", "예상"), M("b", "120", "KRW", "확정"), M("c", "3", "USD", "확정")])
    assert r.status == "resolved" and len(r.groups) == 2


def test_X01_업체가_확인된_문서의_셀만_인용하고_없으면_insufficient():
    a = Fact("무선 마이크 대여", "단가", Decimal(175000), "175,000", ev("quoteA"), "quoteA", "A업체 견적", "KRW", entity="A업체")
    b = Fact("무선 마이크 대여", "단가", Decimal(190000), "190,000", ev("quoteB"), "quoteB", "B업체 견적", "KRW", entity="B업체")
    r = resolve_fact(parse_question("A업체 무선 마이크 단가 얼마야?"), [a, b])
    assert r.status == "resolved" and r.applied.document_id == "quoteA"
    r2 = resolve_fact(parse_question("C업체 무선 마이크 단가 얼마야?"), [a, b])
    assert r2.status == "insufficient"


def row(item, qty, price, total, rng):
    return Row("음향", item, "", "", {"수량": qty, "단가": price, "합계": total}, rng)


def test_T06_v1_v2_비교는_단가_35000_합계_70000이고_행_이동은_변경이_아니다():
    v1 = [row("스피커", "4", "50,000", "200,000", "A7:D7"), row("무선 마이크 대여", "2", "175,000", "350,000", "A8:D8")]
    v2 = [row("스피커", "4", "50,000", "200,000", "A7:D7"), row("조명", "1", "10,000", "10,000", "A8:D8"), row("무선 마이크 대여", "2", "210,000", "420,000", "A9:D9")]
    ch = {c.key.split("|")[1]: c for c in compare_tables(v1, v2)}
    mic = ch[compact("무선 마이크 대여")]
    assert mic.kind == "changed" and "수량" not in mic.deltas
    assert mic.deltas["단가"]["delta"] == "+35,000" and mic.deltas["합계"]["delta"] == "+70,000"
    assert ch[compact("스피커")].kind == "same" and ch[compact("조명")].kind == "added"


def test_T07_다른_업체는_독립이고_거절한_후보는_다시_후보가_되지_않는다():
    a = Identity("h1", vendor="A업체", subject="축제 음향", period="2026-05")
    assert judge_version(Identity("h2", vendor="B업체", subject="축제 음향", period="2026-05"), a).verdict == "independent"
    same_vendor = Identity("h3", vendor="A업체", subject="축제 음향", period="2026-05")
    assert judge_version(same_vendor, a).verdict == "candidate"
    assert judge_version(same_vendor, a, rejected_before=True).verdict == "independent"
    assert judge_version(Identity("h1"), a).verdict == "same"


def test_URL_정규화는_추적_매개변수만_지운다():
    assert normalize_url("https://Ex.com/a?id=3&utm_source=x&fbclid=1") == "https://ex.com/a?id=3"
    assert normalize_url("https://docs.google.com/document/d/ABC/edit?usp=sharing") == "https://docs.google.com/document/d/ABC/edit?usp=sharing"


def test_선반은_최근_Capture_순_최대5개_동률은_roll_id_빈통_제외():
    t = lambda d: datetime(2026, 12, d, tzinfo=timezone.utc)
    rolls = [ShelfRoll(f"r{i}", 1, t(i)) for i in range(1, 7)] + [ShelfRoll("r0", 0, t(9)), ShelfRoll("ra", 1, t(6))]
    assert [r.roll_id for r in order_shelf(rolls)] == ["r6", "ra", "r5", "r4", "r3"]
    assert len(order_shelf(rolls, None)) == 7


def test_T24_재분류는_자동_소속만_바꾸고_확정_제외는_보존한다():
    existing = [("m1", MembershipView("A", "doc", "excluded", "classifier", None, 2)), ("m2", MembershipView("B", "doc", "confirmed", "classifier", None, 2)),
                ("m3", MembershipView("C", "doc", "auto", "classifier", None, 1))]
    plan = plan_reclassify(existing, [ClassifierProposal("A", "doc"), ClassifierProposal("D", "doc")], {"A", "B", "C", "D"})
    assert plan.add == [("D", "doc")] and plan.remove == ["m3"]


def _dt(d, primary, tags=(), text="", titles=""):
    return DocTopics(d, primary, ev(d) if primary else None, tuple(tags), titles or d, text)


def test_공통_분류_대표_주제_하나로_큰_통_세부_주제는_태그():
    docs = [_dt("j1", "Java", ["Swing", "GUI"]), _dt("j2", "Java", ["추상 클래스"]), _dt("j3", "Java", ["상속"]),
            _dt("r1", "React", ["Hooks"]), _dt("r2", "React", ["상태 관리"]),
            _dt("f1", "학교 축제", ["부스 배치"]), _dt("f2", "학교 축제", ["음향 견적"])]
    ps = {p.name: sorted(p.documents) for p in assign_rolls(docs, [])}
    assert ps == {"Java": ["j1", "j2", "j3"], "React": ["r1", "r2"], "학교 축제": ["f1", "f2"]}


def test_공통_분류_첫_자료도_통_근거없거나_제목그대로면_미분류():
    assert [p.name for p in assign_rolls([_dt("d1", "제빵")], [])] == ["제빵"]
    assert assign_rolls([_dt("d1", None)], []) == []
    assert assign_rolls([_dt("d1", "졸업작품 최종보고서", titles="졸업작품 최종보고서.pdf")], []) == []


def test_공통_분류_기존_통_재사용_이름_별칭_포함관계_소속자료_태그():
    rolls = [TopicRoll("rj", "Java", ("자바",), members=("old",), member_tags=("Swing", "JPanel"))]
    assert assign_rolls([_dt("d1", "자바")], rolls)[0].roll_id == "rj"  # 별칭
    assert assign_rolls([_dt("d2", "Java GUI")], rolls)[0].roll_id == "rj"  # 좁은 이름 → 넓은 통
    p = assign_rolls([_dt("d3", "Swing", text="Java Swing으로 창을 만든다")], rolls)[0]  # 소속 자료 태그 + 본문에 통 이름
    assert p.roll_id == "rj"
    assert assign_rolls([_dt("d4", "Swing", text="골프 스윙 자세 교정")], rolls)[0].roll_id is None  # 본문에 Java 없음 → 다른 주제


def test_공통_분류_좁은_자동_통은_넓은_이름으로_넓히고_사용자_이름은_유지():
    narrow = [TopicRoll("rg", "Java GUI", (), members=("a",))]
    p = assign_rolls([_dt("d1", "Java")], narrow)[0]
    assert p.roll_id == "rg" and p.rename == "Java"
    mine = [TopicRoll("rg", "Java GUI", (), user_named=True, members=("a",))]
    assert assign_rolls([_dt("d1", "Java")], mine)[0].rename is None


def test_공통_분류_다른_주제는_합치지_않는다():
    ps = assign_rolls([_dt("a", "React"), _dt("b", "React Native"), _dt("c", "Java"), _dt("d", "JavaScript")], [])
    # ‘React Native’는 ‘React’를 포함하므로 같은 큰 통, Java와 JavaScript는 다른 통
    assert sorted((p.name, tuple(sorted(p.documents))) for p in ps) == [("Java", ("c",)), ("JavaScript", ("d",)), ("React", ("a", "b"))]


def test_일반_명사_이미지는_검색어로_두고_이미지만은_유형_조건():
    q = parse_query("마스킹 이미지", NOW)
    assert [c.kind for c in q.conditions] == ["text", "text"]
    q2 = parse_query("축제 이미지만", NOW)
    assert sorted(c.kind for c in q2.conditions) == ["text", "type"]
    q3 = parse_query("장학금 PDF", NOW)
    assert sorted(c.kind for c in q3.conditions) == ["text", "type"]


def test_공통_분류_세부_주제가_기존_통_이름을_좁힌_것이면_그_통():
    rolls = [TopicRoll("rj", "Java", (), members=("doc5",), member_tags=("추상 클래스", "인터페이스"))]
    p = assign_rolls([_dt("doc4", "Swing", ["AWT", "JFrame", "Java GUI", "JPanel"])], rolls)[0]
    assert p.roll_id == "rj"  # 실측 사례: 참고4(대표 ‘Swing’, 세부 ‘Java GUI’) → 참고5가 든 ‘Java’ 통
    assert assign_rolls([_dt("x", "Swing", ["골프 스윙", "자세"])], rolls)[0].roll_id is None


def test_공통_분류_자기만_든_예전_통이_큰_통과의_합류를_막지_않는다():
    rolls = [TopicRoll("rs", "Swing", (), members=("doc4",)), TopicRoll("rj", "Java", (), members=("doc5",), member_tags=("추상 클래스",))]
    ps = assign_rolls([_dt("doc4", "Swing", ["Java GUI", "JFrame"]), _dt("doc5", "Java", ["추상 클래스"])], rolls)
    assert [(p.roll_id, sorted(p.documents)) for p in ps] == [("rj", ["doc4", "doc5"])]
    # 같은 주제의 다른 자료가 없으면 예전 통 아이디를 그대로 쓴다(새 통을 또 만들지 않음)
    ps2 = assign_rolls([_dt("doc9", "제빵")], [TopicRoll("rb", "제빵", (), members=("doc9",))])
    assert ps2[0].roll_id == "rb"
