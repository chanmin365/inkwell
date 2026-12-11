"""공고 ‘부분 확인’(2026-12-09 재검수): 짧거나 영어인 본문만으로는 부분 확인이 아니고,
읽지 못한 글자 영역 같은 근거가 있을 때만 사유와 함께 부분 확인. 합성 자료."""
import io

from PIL import Image, ImageDraw

from inkwell.posting.sources import Gathered, _finish, uncovered_bands


def test_영어_짧은_본문도_업로드면_본문_확보():
    g = Gathered(segments=[{"id": "s1", "text": "Frontend Engineer · React", "loc": {}}])
    assert _finish(g).status == "ok" and not g.partial


def test_링크에서_조건_문구가_없으면_사유와_함께_부분_확인():
    g = _finish(Gathered(segments=[{"id": "s1", "text": "로그인 · 메뉴 · 고객센터", "loc": {}}]), is_link=True)
    assert g.status == "partial" and g.partial[0]["kind"] == "no_conditions"


def test_OCR이_덮지_않은_글자_띠를_찾는다():
    im = Image.new("RGB", (800, 400), "white")
    d = ImageDraw.Draw(im)
    for y in (40, 120, 330):
        d.rectangle((40, y, 600, y + 24), fill="black")
    b = io.BytesIO()
    im.save(b, "PNG")
    covered = [(0.04, 0.09, 0.78, 0.17), (0.04, 0.29, 0.78, 0.37)]  # 위 두 줄만 OCR 상자
    bands = uncovered_bands(b.getvalue(), covered)
    assert len(bands) == 1 and 0.8 < bands[0][0] < 0.86, bands
    assert uncovered_bands(b.getvalue(), covered + [(0.04, 0.81, 0.78, 0.9)]) == []
