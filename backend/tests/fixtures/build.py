"""합성 검수 자료를 실제 파일 형식으로 만든다(SRS §5). 이름·금액은 시험용이다.

    python tests/fixtures/build.py <출력폴더>

만드는 것: 견적 묶음(XLSX v1·v2·복사본·B업체), 공지 묶음(TXT·이미지 캡처), 지도·기억 묶음(PPTX·이미지·회의록),
포맷·장애 표본(다중 시트 XLSX, HWPX, 텍스트 PDF, 스캔 PDF, 로고 PNG, 명함 PNG, CP949 CSV, 손상 PDF, 자막 VTT, 코드·README),
포트폴리오 자료(회고·팀 문서·강의 교안·공고). 정답표는 answers.json.
"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"


def xlsx(rows_by_sheet: dict[str, list[list]], formulas: dict[tuple[str, str], str] | None = None) -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in rows_by_sheet.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
        for (sh, cell), f in (formulas or {}).items():
            if sh == name:
                ws[cell] = f
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def quote(vendor: str, unit: int, insert_row: bool = False, mic_qty: int = 2) -> bytes:
    rows = [[f"{vendor} 견적서"], ["견적번호: Q-2026-0412", None, None, None], ["대상: 학교 축제 무대 음향"], [], [], ["품목", "수량", "단가", "금액"], ["스피커", 4, "50,000", "200,000"]]
    if insert_row:
        rows.append(["조명", 1, "10,000", "10,000"])
    rows.append(["무선 마이크 대여", mic_qty, f"{unit:,}", f"{unit * mic_qty:,}"])
    rows.append(["합계", None, None, None])
    return xlsx({"음향": rows, "인력": [["역할", "인원", "단가"], ["음향 감독", 1, "300,000"]]})


def docx(paras: list[tuple[str, str]]) -> bytes:
    import docx as d

    doc = d.Document()
    for style, text in paras:
        if style.startswith("h"):
            doc.add_heading(text, level=int(style[1]))
        else:
            doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def pptx(slides: list[list[str]]) -> bytes:
    from pptx import Presentation
    from pptx.util import Inches

    p = Presentation()
    for texts in slides:
        s = p.slides.add_slide(p.slide_layouts[5])
        s.shapes.title.text = texts[0]
        for i, t in enumerate(texts[1:]):
            tb = s.shapes.add_textbox(Inches(1), Inches(2 + i), Inches(6), Inches(1))
            tb.text_frame.text = t
    buf = io.BytesIO()
    p.save(buf)
    return buf.getvalue()


def text_pdf(pages: list[list[str]]) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("HYGothic-Medium"))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for lines in pages:
        c.setFont("HYGothic-Medium", 13)
        y = 780
        for ln in lines:
            if ln == "":
                y -= 18
                continue
            c.drawString(60, y, ln)
            y -= 22
        c.showPage()
    c.save()
    return buf.getvalue()


def render_text_png(lines: list[str], size=(1000, 600), bg=(255, 255, 255), fg=(20, 20, 20), font_size=44) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(FONT, font_size, index=1)
    y = 40
    for ln in lines:
        d.text((40, y), ln, font=f, fill=fg)
        y += int(font_size * 1.6)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def scan_pdf(lines: list[str]) -> bytes:
    """글자 레이어 없는 스캔 PDF(이미지 한 장)."""
    from PIL import Image

    png = render_text_png(lines, (1240, 1754), font_size=48)
    im = Image.open(io.BytesIO(png)).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "PDF", resolution=150)
    return buf.getvalue()


def logo_png(with_name: str | None = None) -> bytes:
    """글자 없는 로고(초록 원 + 주황 삼각형). with_name이면 명함(로고 + 업체명·연락처)."""
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (900, 520), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.ellipse((60, 60, 360, 360), fill=(34, 139, 84))
    d.polygon([(210, 110), (320, 300), (100, 300)], fill=(240, 140, 30))
    if with_name:
        f = ImageFont.truetype(FONT, 46, index=1)
        d.text((420, 120), with_name, font=f, fill=(20, 20, 20))
        d.text((420, 200), "대표 김하늘", font=f, fill=(20, 20, 20))
        d.text((420, 280), "010-1234-5678", font=f, fill=(20, 20, 20))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def logo_only() -> bytes:
    from PIL import Image

    im = Image.open(io.BytesIO(logo_png())).crop((0, 0, 420, 420))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def pink_package() -> bytes:
    return render_text_png(["향 패키지", "향을 조합하는 체험 공간"], (900, 500), bg=(250, 190, 215), fg=(60, 20, 40))


def hwpx(paras: list[str]) -> bytes:
    """OWPML 구조의 최소 HWPX(합성). 한글 프로그램으로 만든 실제 파일 검증은 별도(미검증 항목)."""
    ns = 'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"'
    body = "".join(f'<hp:p><hp:run><hp:t>{p}</hp:t></hp:run></hp:p>' for p in paras)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/hwp+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("Contents/content.hpf", "<opf/>")
        z.writestr("Contents/section0.xml", f'<?xml version="1.0" encoding="UTF-8"?><hs:sec {ns}>{body}</hs:sec>')
    return buf.getvalue()


RETRO = "2026 학교 축제 무대 운영 회고\n\n나는 무대 진행표를 만들고 음향 큐를 맡았다. React로 큐 시트 화면을 만들었다.\n\n프론트엔드 화면을 내가 구현했다. Docker로 배포했다.\n\nTypeScript 도입은 검토만 했다."
TEAM = "팀 기술 문서\n\nReact와 Docker를 사용했다. 화면 개발 담당자는 문서에 적혀 있지 않다."
LECTURE = ["학교 축제 기획 특강", "", "강사 작성 교안입니다.", "React 컴포넌트 예제를 다룹니다."]
POSTING = "웹 프론트엔드 개발자 채용\n역할: 프론트엔드\n필수: React, TypeScript\n우대: Docker"


def build(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "견적_A업체_v1.xlsx": quote("A업체", 175000),
        "견적_A업체_v2.xlsx": quote("A업체", 210000, insert_row=True),
        "A업체 견적 복사본.xlsx": quote("A업체", 175000),
        "견적_B업체.xlsx": quote("B업체", 190000),
        "장학금_최초공지.txt": "한빛장학금 2026년 1학기 신청 안내\n게시일 2026.5.1\n\n신청 마감은 5월 10일까지입니다.".encode(),
        "장학금_연장공지.txt": "한빛장학금 2026년 1학기 신청 기간 연장 안내\n게시일 2026.5.9\n\n신청 마감을 5월 10일에서 5월 17일까지로 연장합니다.".encode(),
        "장학금_2학기.txt": "한빛장학금 2026년 2학기 신청 안내\n게시일 2026.10.1\n\n신청 마감은 11월 10일까지입니다.".encode(),
        "부스배치도.pptx": pptx([["학교 축제 부스 배치도", "전체 구역 안내"], ["부스 배치 2", "향수 체험 부스 — B-3 구역"]]),
        "회의록_부스.md": "# 부스 회의록\n\n‘학교 축제 부스 배치도’ 2번 슬라이드 기준으로 향수 체험 부스 위치를 확정했다.".encode(),
        "향패키지_캡처.png": pink_package(),
        "다중시트_예산.xlsx": xlsx({"요약": [["항목", "금액"], ["총예산", "1,200,000"]], "세부": [["품목", "수량", "단가", "금액"], ["현수막", 2, "45,000", None]]},
                              {("세부", "D2"): "=B2*C2"}),
        "공문.hwpx": hwpx(["축제 운영 협조 요청", "무대 설치는 9월 20일 오전 9시에 시작합니다."]),
        "텍스트.pdf": text_pdf([["학교 축제 안전 수칙", "", "1. 무대 주변 통로를 비워 둡니다."], ["2쪽", "", "소화기 위치는 본부석 옆입니다."]]),
        "스캔.pdf": scan_pdf(["축제 물품 대여 확인서", "무선 마이크 2대 반납 완료"]),
        "로고.png": logo_only(),
        "명함_하늘음향.png": logo_png("하늘음향 렌탈"),
        "참가비_cp949.csv": "이름,학과,참가비\n김하늘,컴퓨터공학과,15000\n".encode("cp949"),
        "손상.pdf": b"%PDF-1.4\n%broken file\n",
        "강연.vtt": "WEBVTT\n\n00:00:05.000 --> 00:00:09.500\n오늘은 축제 안전 관리를 이야기합니다\n\n00:01:10.000 --> 00:01:14.000\n소화기 점검이 가장 중요합니다\n".encode(),
        "README.md": "# 큐시트 도구\n\n이 도구는 무대 큐시트를 정리한다.\n\n## 고유문구\n\n파란우산-7391 모드를 켜면 자동 저장된다.".encode(),
        "export.py": 'import json\n\n# 고유문구 초록사과-2210\nwith open("SHOULD_NOT_EXIST.txt", "w") as f:\n    f.write("x")\n'.encode(),
        "축제 회고.md": RETRO.encode(),
        "팀 기술 문서.md": TEAM.encode(),
        "축제 강의자료.pdf": text_pdf([LECTURE]),
        "공고.txt": POSTING.encode(),
    }
    for name, data in files.items():
        (out / name).write_bytes(data)
    answers = {
        "T03": {"다중시트_예산.xlsx": {"query": "현수막", "locator": {"kind": "sheet", "sheet": "세부", "range": "A2:D2"}},
                "공문.hwpx": {"query": "무대 설치", "locator_kind": "para", "para": 2},
                "텍스트.pdf": {"query": "소화기 위치", "locator_kind": "page", "page": 2},
                "부스배치도.pptx": {"query": "향수 체험 부스", "locator_kind": "slide", "slide": 2},
                "강연.vtt": {"query": "소화기 점검", "locator_kind": "time", "t_start": 70},
                "스캔.pdf": {"query": "무선 마이크", "locator_kind": "page", "page": 1},
                "참가비_cp949.csv": {"query": "김하늘", "locator_kind": "sheet"}},
        "T06": {"단가": "+35,000", "합계": "+70,000"},
        "T22_68": {"posting": POSTING, "retro_total": 68},
    }
    (out / "answers.json").write_text(json.dumps(answers, ensure_ascii=False, indent=2), encoding="utf-8")
    return files


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "fixtures-out")
    fs = build(target)
    print(f"{len(fs)}개 합성 자료를 {target}에 만들었어요")
