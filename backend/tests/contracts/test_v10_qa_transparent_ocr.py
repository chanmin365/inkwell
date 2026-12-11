"""QA-04: 투명 PNG(검은 글자 + 투명 바탕)도 흰 바탕 대조본과 같은 글자·같은 좌표로 읽는다."""
import io
import shutil

import pytest

from fixtures.build import FONT
from inkwell.adapters.parsers.formats import ocr_image, to_rgb
from inkwell.posting.sources import ocr_tall

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract 없음")
LINES = ["Frontend Engineer", "Required: React, TypeScript", "Preferred: REST API"]


def png(bg):
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGBA", (612, 792), bg)
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(FONT, 28, index=1)
    for i, ln in enumerate(LINES):
        d.text((40, 60 + i * 60), ln, font=f, fill=(0, 0, 0, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_to_rgb는_투명바탕을_흰색으로_합성():
    from PIL import Image

    im = to_rgb(Image.open(io.BytesIO(png((0, 0, 0, 0)))))
    assert im.mode == "RGB" and im.getpixel((5, 5)) == (255, 255, 255)


def test_투명과_흰바탕_대조본의_OCR_줄과_좌표가_같다():
    clear, white = ocr_image(png((0, 0, 0, 0))), ocr_image(png((255, 255, 255, 255)))
    assert clear and white
    assert [t for t, _ in clear[0]] == [t for t, _ in white[0]]
    assert "TypeScript" in " ".join(t for t, _ in clear[0])
    for (_, a), (_, b) in zip(clear[0], white[0]):
        assert all(abs(x - y) < 0.01 for x, y in zip(a, b))  # 강조 좌표도 원본 기준 같은 줄
    lines, ran = ocr_tall(png((0, 0, 0, 0)), ocr_image)
    assert ran and "REST API" in " ".join(x[0] for x in lines)
