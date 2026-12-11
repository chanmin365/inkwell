"""2026-12-08 공통 분류: 중심 주제와 한정어(지역·사례) 구분, 이미 갈라진 자동 통 정리. 주제 낱말을 코드에 두지 않으므로 임의 낱말(가상 주제)로 시험."""
from itertools import permutations

from inkwell.classification.domain import DocTopics, TopicRoll, assign_rolls, core_topic, grounded, used_as_modifier
from inkwell.shared.kernel import Evidence, Locator

EV = Evidence("v", Locator("block", para=1), "q", "s")


def doc(i, primary, quals=(), tags=(), text="", field=""):
    return DocTopics(i, primary, EV, tuple(tags), f"파일{i}", text, tuple(quals), field)


A = doc("a", "북쪽 도자기 공예", ["북쪽"], ["유약"], "북쪽 지역의 도자기 공예는 유약을 두껍게 바른다")
B = doc("b", "남쪽 도자기 공예", ["남쪽"], ["가마"], "남쪽 지역 도자기 공예의 가마 온도")
C = doc("c", "북쪽 여행 경비", ["북쪽"], ["숙박비"], "북쪽 여행 경비 정리: 숙박비와 교통비. 도자기 공예 체험 1회 포함")


def names(props):
    return sorted((p.rename or p.name, tuple(sorted(p.documents))) for p in props)


def test_한정어를_떼고_중심_주제만_통_이름으로():
    assert core_topic(A).primary == "도자기 공예" and "북쪽" in core_topic(A).tags


def test_순서를_바꿔도_같은_통_다른_주제는_빠진다():
    outs = {tuple(names(assign_rolls(list(p), []))) for p in permutations([A, B, C])}
    assert len(outs) == 1
    got = dict((n, d) for n, d in outs.pop())
    assert got["도자기 공예"] == ("a", "b") and got["여행 경비"] == ("c",)


def test_모델이_한정어를_못_뗀_예전_자동_통도_공통_중심_주제로_정리():
    a = doc("a", "북쪽 도자기 공예", [], ["북쪽", "유약"], A.text)  # 한정어 표시가 없던 예전 분석
    b = doc("b", "남쪽 도자기 공예", [], ["남쪽", "가마"], B.text)
    rolls = [TopicRoll("r1", "북쪽 도자기 공예", (), False, ("a",)), TopicRoll("r2", "남쪽 도자기 공예", (), False, ("b",))]
    props = assign_rolls([a, b], rolls)
    assert len(props) == 1 and sorted(props[0].documents) == ["a", "b"] and (props[0].rename or props[0].name) == "도자기 공예"


def test_사용자가_이름_붙인_통은_넓히지_않고_본문에_없는_공통어로는_합치지_않는다():
    a = doc("a", "북쪽 도자기 공예", [], ["북쪽"], "본문에는 다른 이야기")
    b = doc("b", "남쪽 도자기 공예", [], ["남쪽"], "역시 다른 이야기")
    props = assign_rolls([a, b], [])
    assert len(props) == 2  # 제목 접미사만 같다고 합치지 않음


def test_넓은_분야_이름으로는_묶지_않는다():
    a = doc("a", "자료 공부", [], ["자료"], "자료 공부 기록", field="공부")
    b = doc("b", "수학 공부", [], ["수학"], "수학 공부 기록", field="공부")
    assert len(assign_rolls([a, b], [])) == 2


def test_본문에_없는_표기는_본문에_쓰인_거의_같은_태그로():
    # 가상 주제: 모델이 ‘흙빚기공예’라고 답했지만 본문에는 ‘빚기공예’만 있다 → ‘빚기공예’. 지역 같은 짧은 낱말로 줄지는 않는다.
    a = doc("a", "흙빚기공예", [], ["빚기공예", "북쪽"], "북쪽의 빚기공예는 손으로 형태를 잡는다")
    assert core_topic(a).primary == "빚기공예" and "흙빚기공예" in core_topic(a).tags
    c = doc("c", "북쪽 여행", [], ["북쪽", "여행"], "북쪽으로 다녀온 여행 경비")
    assert core_topic(c).primary == "북쪽 여행"  # 태그 ‘북쪽’·‘여행’(길이 비율 0.5)으로 줄지 않음


def test_본문_근거는_낱말_단위_조사_허용():
    assert grounded("나비섬 여행", "나비섬에 다녀온 여행 기록")          # 조사 허용
    assert not grounded("나비", "나비섬에 다녀온 여행 기록")              # 더 긴 낱말(나비섬)의 일부는 근거 아님
    assert grounded("Kotlin", "kotlin의 null 안전성") and not grounded("Kot", "Kotlin 문법")
    assert not grounded("음식", "두부와 병아리콩으로 짠 식단")


def test_본문에_없는_표기로_만든_자동_통은_본문_이름으로_바꾼다():
    a = doc("a", "흙빚기공예", [], ["빚기공예"], "북쪽의 빚기공예는 손으로 형태를 잡는다")
    b = doc("b", "흙빚기공예", [], ["빚기공예"], "남쪽 빚기공예 가마 온도")
    props = assign_rolls([a, b], [TopicRoll("r1", "흙빚기공예", ("흙빚기공예",), False, ("a", "b"), ("빚기공예",))])
    assert [(p.rename or p.name, sorted(p.documents)) for p in props] == [("빚기공예", ["a", "b"])]  # 이름 바꾸기 또는 새 통(예전 통은 비어 숨김)
    props = assign_rolls([a, b], [TopicRoll("r1", "흙빚기공예", (), True, ("a", "b"), ("빚기공예",))])  # 사용자가 이름 붙인 통은 그대로
    assert not props[0].rename


def test_태그_하나만_겹치면_본문_주제가_있는_자료를_넓은_통에_넣지_않는다():
    # 가상 주제: ‘솔섬 여행기’의 세부 태그 ‘현지 빵’이 ‘빵’ 통 이름을 좁게 쓴 꼴이어도, 통 자료들과 겹치는 태그가 없으면 따로
    trip = doc("t", "솔섬", [], ["현지 빵", "등대", "섬 일주"], "솔섬 둘째 날 등대까지 걸었다. 현지 빵도 먹었다")
    rolls = [TopicRoll("rb", "빵", (), False, ("x",), ("반죽", "발효"))]
    assert assign_rolls([trip], rolls)[0].roll_id is None
    note = doc("n", "곡물빵", [], ["현지 빵", "반죽"], "곡물빵 반죽 메모")  # 통 자료와 ‘반죽’이 겹침 → 같은 통
    assert assign_rolls([note], rolls)[0].roll_id == "rb"


def test_자동_통의_자료가_모두_같은_대표_주제면_그_이름으로():
    a = doc("a", "빚기공예", [], ["흙"], "빚기공예 첫 수업")
    b = doc("b", "빚기공예", [], ["흙"], "빚기공예 가마 메모")
    props = assign_rolls([a, b], [TopicRoll("r1", "흙", (), False, ("a", "b"), ("흙",))])
    assert [(p.rename or p.name, sorted(p.documents)) for p in props] == [("빚기공예", ["a", "b"])]


def test_자동_통_자료들의_대표_주제가_한정어만_다르면_공통_이름으로():
    a = doc("a", "북쪽 빚기공예", [], ["북쪽", "흙"], "북쪽의 빚기공예 첫 수업")
    b = doc("b", "빚기공예", [], ["흙"], "빚기공예 가마 메모")
    props = assign_rolls([a, b], [TopicRoll("r1", "흙", (), False, ("a", "b"), ("흙",))])
    assert [(p.rename or p.name, sorted(p.documents)) for p in props] == [("빚기공예", ["a", "b"])]


def test_앞부분_한정어로_줄이지_않는다():
    d = doc("d", "남녘지방 빚기공예", [], ["남녘지방", "빚기공예"], "남녘지방의 흙으로 하는 빚기공예")
    assert core_topic(d).primary != "남녘지방"


def test_본문에_없는_기존_통_이름에_끌려도_겹치는_태그가_없으면_자기_주제로():
    # 가상: ‘솔섬 기행’ 자료의 대표 주제가 기존 통 이름 ‘Sol’로 왔지만 본문엔 ‘솔섬’뿐, 통 자료와 겹치는 태그 없음
    trip = doc("t", "Sol", [], ["솔섬", "등대"], "솔섬 둘째 날 등대까지 걸었다")
    lang = doc("x", "Sol", [], ["컴파일러", "타입"], "Sol 언어의 컴파일러와 타입 검사")
    props = assign_rolls([trip, lang], [TopicRoll("r", "Sol", (), False, ("x",), ("컴파일러",))])
    got = {p.rename or p.name: sorted(p.documents) for p in props}
    assert got["Sol"] == ["x"] and got["솔섬"] == ["t"]
    # 겹치는 태그가 있으면(같은 관리 방법) 본문에 통 이름이 없어도 그대로 같은 통
    leaf = doc("l", "잎식물", [], ["분갈이", "물주기"], "몬스 화분 분갈이와 물주기 기록")
    pot = doc("p", "잎식물", [], ["분갈이"], "잎식물 분갈이")
    props = assign_rolls([leaf, pot], [TopicRoll("r2", "잎식물", (), False, ("p",), ("분갈이",))])
    assert sorted(props[0].documents) == ["l", "p"]


def test_앞쪽_수식어로_쓰인_낱말():
    assert used_as_modifier("남녘", ["남녘 빚기공예", "가마"]) and not used_as_modifier("빚기공예", ["남녘 빚기공예"])
    assert not used_as_modifier("남녘", ["남녘"])


def test_예전에_잘못_합쳐진_별칭이_자료를_붙잡지_않는다():
    trip = doc("t", "솔섬", [], ["등대", "현지 빵"], "솔섬 둘째 날 등대까지 걸었다")
    bake = doc("b", "빵", [], ["반죽", "발효"], "빵 반죽과 발효")
    rolls = [TopicRoll("r", "빵", ("빵", "솔섬"), False, ("t", "b"), ("등대", "반죽"))]  # 예전 기준에서 ‘솔섬’이 별칭으로 남음
    got = {p.rename or p.name: sorted(p.documents) for p in assign_rolls([trip, bake], rolls)}
    assert got == {"빵": ["b"], "솔섬": ["t"]}


def test_앞_낱말의_앞부분도_수식어로_본다():
    assert used_as_modifier("솔잎", ["솔잎성 음료"]) and not used_as_modifier("음료", ["솔잎성 음료"])


def test_서로의_대표_주제가_상대_세부_태그면_순서와_무관하게_한_통():
    a = doc("a", "남녘 빚기공예", tags=("흙공예", "남녘", "빚기공예"), text="남녘 빚기공예 기록. 빚기공예와 흙공예를 다룬다.")
    b = doc("b", "흙공예", tags=("빚기공예", "전통"), text="흙공예 전통 정리. 빚기공예 기법도 함께 본다.")
    for first, second in ((a, b), (b, a)):
        r = TopicRoll("r1", first.primary, (), False, (first.document_id,), tuple(first.tags))
        out = [p for p in assign_rolls([first, second], [r]) if p.documents]
        assert len(out) == 1 and sorted(out[0].documents) == ["a", "b"], (first.document_id, out)


def test_낱말_조각만_대표_주제에서_밀어낸다():
    from inkwell.classification.domain import word_fragment
    assert word_fragment("솔잎", ["솔잎성 음료"]) and not word_fragment("솔섬", ["솔섬 여행", "솔섬"])
