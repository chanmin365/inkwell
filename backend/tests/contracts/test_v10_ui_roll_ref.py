"""UI-04: 사용자가 ‘…통’으로 지은 이름에 ‘통’을 또 붙이지 않는다."""
from inkwell.shared.kernel import roll_ref


def test_통_중복_없이_이름_그대로():
    assert roll_ref("QA 발표 검수 통") == "‘QA 발표 검수 통’"
    assert roll_ref("발표") == "‘발표’ 통"
    assert roll_ref(" 장학금 ") == "‘장학금’ 통"
