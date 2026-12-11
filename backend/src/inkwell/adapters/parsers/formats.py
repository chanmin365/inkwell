"""형식별 파서(FormatParser 포트의 실제 구현) — R02 형식 계약표.

모든 파서는 같은 모양(ParseResult)을 돌려준다: 구간(Segment) + 형식별 Locator + 처리 범위.
문서 안의 매크로·스크립트·코드는 실행하지 않는다(R09). 외부 프로그램은 tesseract만 쓰고 시간 제한을 둔다.
"""
from __future__ import annotations

import csv
import io
import re
import subprocess
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from xml.etree import ElementTree as ET

from inkwell.shared.kernel import Locator

CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cpp", ".cc", ".h", ".hpp", ".kt", ".go", ".rs", ".rb", ".swift", ".dart", ".sh", ".sql", ".css", ".html", ".json", ".yml", ".yaml", ".toml"}
TEXT_EXT = {".txt", ".log", ".text"}
MD_EXT = {".md", ".markdown"}


@dataclass
class Seg:
    stable_key: str
    kind: str
    text: str
    locator: Locator
    context: str = ""
    cells: dict[str, Any] | None = None


@dataclass
class Image:
    """시각 특징을 뽑을 그림(이미지 파일 자체, PDF 페이지 렌더 등)."""

    data: bytes
    locator: Locator
    has_text: bool = False


@dataclass
class ParseResult:
    format: str
    status: str = "succeeded"  # succeeded / partial / unsupported / needs_input / retryable_error
    segments: list[Seg] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    images: list[Image] = field(default_factory=list)
    reason: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


# ───────────────────────── 형식 판별(내용 검사 우선) ─────────────────────────
def detect_format(head: bytes, name: str = "", mime: str = "") -> str:
    """확장자·MIME이 틀려도 내용으로 파서를 고른다. 판별 실패면 unknown(원본만 보관)."""
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\x89PNG") or head[:3] == b"\xff\xd8\xff" or head[:6] in (b"GIF87a", b"GIF89a") or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return "image"
    if head.startswith(b"PK\x03\x04"):
        if b"word/" in head or ext == ".docx":
            return "docx"
        if b"ppt/" in head or ext == ".pptx":
            return "pptx"
        if b"xl/" in head or ext == ".xlsx":
            return "xlsx"
        if b"hwp+zip" in head or ext == ".hwpx" or b"Contents/" in head:
            return "hwpx"
        return {".docx": "docx", ".pptx": "pptx", ".xlsx": "xlsx", ".hwpx": "hwpx"}.get(ext, "zip")
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        if ext == ".hwp" or "H\x00W\x00P".encode() in head or b"HWP Document" in head:
            return "hwp"
        return {".doc": "doc", ".xls": "xls", ".ppt": "ppt"}.get(ext, "ole")
    if ext in (".vtt", ".srt") or head.startswith(b"WEBVTT"):
        return "subtitle"
    if ext == ".csv" or ext == ".tsv":
        return "csv"
    if b"\x00" in head[:4096]:
        return "unknown"
    if ext in CODE_EXT:
        return "code"
    if ext in MD_EXT:
        return "md"
    if ext in TEXT_EXT or ext == "" or mime.startswith("text/"):
        return "text"
    return "unknown"


def decode_text(data: bytes) -> tuple[str, str] | None:
    """UTF-8(BOM 포함) → CP949 순서로 해독. 실패하면 None(원본만 보관)."""
    for enc in ("utf-8-sig", "cp949"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return None


# ───────────────────────── 텍스트·마크다운·카톡·코드 ─────────────────────────
_KAKAO = re.compile(r"^\[(?P<who>[^\]]+)\]\s*\[(?P<when>[^\]]+)\]\s*(?P<msg>.*)$")


def parse_text(data: bytes, fmt: str = "text") -> ParseResult:
    dec = decode_text(data)
    if dec is None:
        return ParseResult(fmt, "unsupported", reason="문자 인코딩을 해독하지 못했어요")
    text, enc = dec
    lines = text.splitlines()
    r = ParseResult(fmt, meta={"encoding": enc})
    if fmt == "code":
        for i, ln in enumerate(lines, 1):
            if ln.strip():
                r.segments.append(Seg(f"L{i}", "line", ln, Locator("lines", line_start=i, line_end=i)))
        r.title = None
        return r
    heading: list[str] = []
    block: list[tuple[int, str]] = []
    n = 0

    def flush() -> None:
        nonlocal n, block
        if not block:
            return
        n += 1
        body = "\n".join(t for _, t in block)
        ctx = ""
        m = _KAKAO.match(block[0][1])
        if m:
            ctx = f"{m.group('who')} · {m.group('when')}"
        r.segments.append(Seg(f"B{n}", "block", body, Locator("block", para=n, line_start=block[0][0], line_end=block[-1][0], heading=tuple(heading)), ctx or " › ".join(heading)))
        block = []

    for i, ln in enumerate(lines, 1):
        hm = re.match(r"^(#{1,6})\s+(.*)$", ln) if fmt == "md" else None
        if hm:
            flush()
            level = len(hm.group(1))
            heading = heading[: level - 1] + [hm.group(2).strip()]
            n += 1
            r.segments.append(Seg(f"B{n}", "heading", hm.group(2).strip(), Locator("block", para=n, line_start=i, line_end=i, heading=tuple(heading[:-1])), " › ".join(heading[:-1])))
            if r.title is None:
                r.title = hm.group(2).strip()
            continue
        if not ln.strip() or _KAKAO.match(ln):
            flush()
            if not ln.strip():
                continue
        block.append((i, ln))
    flush()
    if r.title is None and r.segments:
        first = r.segments[0].text.strip().splitlines()[0]
        r.title = first[:60]
    return r


# ───────────────────────── CSV·XLSX ─────────────────────────
def _col(n: int) -> str:
    s = ""
    while n:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


_HEAD_HINT = {"품목": "item", "항목": "item", "내용": "item", "품명": "item", "이름": "item", "수량": "수량", "단가": "단가", "금액": "합계", "합계": "합계", "공급가액": "합계", "규격": "spec", "단위": "unit"}


def _row_semantics(header: list[str], values: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for h, v in zip(header, values):
        k = _HEAD_HINT.get(re.sub(r"\s+", "", h or ""))
        if k and v not in (None, ""):
            out.setdefault(k, v)
    return out


def _table_segments(r: ParseResult, sheet: str, rows: list[list[str]], formulas: dict[tuple[int, int], str] | None = None, header_ctx: str = "") -> None:
    header: list[str] = []
    header_row = 0
    for ri, row in enumerate(rows, 1):
        vals = [("" if v is None else str(v)).strip() for v in row]
        if not any(vals) and not any((ri, ci) in (formulas or {}) for ci in range(1, len(vals) + 1)):
            continue
        if not header and sum(1 for v in vals if v and not re.fullmatch(r"[\d,.\-₩$원 ]+", v)) >= 2:
            header, header_row = vals, ri
            r.segments.append(Seg(f"{sheet}!H{ri}", "header", " | ".join(v for v in vals if v), Locator("sheet", sheet=sheet, range=f"A{ri}:{_col(len(vals))}{ri}"), header_ctx))
            continue
        last = max(i for i, v in enumerate(vals) if v or (formulas or {}).get((ri, i + 1))) + 1
        cells = []
        parts = []
        for ci, v in enumerate(vals[:last], 1):
            f = (formulas or {}).get((ri, ci))
            disp = v if v else ("계산값 미확인" if f else "")
            cells.append({"col": _col(ci), "header": header[ci - 1] if ci - 1 < len(header) else "", "raw": f or v, "display": disp, "formula": bool(f)})
            if disp:
                parts.append(disp)
        sem = _row_semantics(header, [c["display"] for c in cells])
        r.segments.append(Seg(f"{sheet}!R{ri}", "row", " | ".join(parts), Locator("sheet", sheet=sheet, range=f"A{ri}:{_col(last)}{ri}"),
                              (header_ctx + " · " if header_ctx else "") + " | ".join(header), {"cells": cells, "row": ri, "semantics": sem, "header_row": header_row}))


def parse_csv(data: bytes, name: str) -> ParseResult:
    dec = decode_text(data)
    if dec is None:
        return ParseResult("csv", "unsupported", reason="CSV 인코딩을 해독하지 못했어요(UTF-8·CP949만 지원)")
    text, enc = dec
    delim = "\t" if name.lower().endswith(".tsv") or text.count("\t") > text.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    r = ParseResult("csv", meta={"encoding": enc}, title=name)
    sheet = name.rsplit(".", 1)[0] or "CSV"
    _table_segments(r, sheet, rows)
    return r


def parse_xlsx(data: bytes) -> ParseResult:
    import openpyxl  # 외부 라이브러리는 어댑터에서만

    r = ParseResult("xlsx")
    try:
        wb_f = openpyxl.load_workbook(io.BytesIO(data), data_only=False, read_only=False)
        wb_v = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=False)
    except Exception as e:  # 암호화된 OOXML은 zip이 아니라 OLE라 여기 오지 않음
        return ParseResult("xlsx", "unsupported", reason=f"엑셀 파일을 열지 못했어요: {type(e).__name__}")
    sheets = []
    for ws in wb_v.worksheets:
        wf = wb_f[ws.title]
        formulas: dict[tuple[int, int], str] = {}
        rows: list[list[str]] = []
        merged_ctx = []
        for rng in ws.merged_cells.ranges:
            v = ws.cell(rng.min_row, rng.min_col).value
            if v and rng.min_row <= 3:
                merged_ctx.append(str(v))
        for row in ws.iter_rows():
            vals = []
            for c in row:
                fc = wf.cell(c.row, c.column)
                if isinstance(fc.value, str) and fc.value.startswith("="):
                    formulas[(c.row, c.column)] = fc.value
                v = c.value
                if isinstance(v, float) and v.is_integer():
                    v = int(v)
                if isinstance(v, (int, float)) and c.number_format and "#,##" in c.number_format:
                    v = f"{v:,}"
                vals.append("" if v is None else str(v))
            rows.append(vals)
        _table_segments(r, ws.title, rows, formulas, " · ".join(merged_ctx))
        sheets.append(ws.title)
    r.meta["sheets"] = sheets
    return r


# ───────────────────────── DOCX·PPTX·HWPX·HWP ─────────────────────────
def parse_docx(data: bytes) -> ParseResult:
    import docx  # python-docx

    try:
        d = docx.Document(io.BytesIO(data))
    except Exception as e:
        return ParseResult("docx", "unsupported", reason=f"DOCX를 열지 못했어요: {type(e).__name__}")
    r = ParseResult("docx")
    heading: list[str] = []
    n = 0
    for p in d.paragraphs:
        t = p.text.strip()
        if not t:
            continue
        n += 1
        style = (p.style.name or "").lower() if p.style is not None else ""
        m = re.match(r"(heading|제목)\s*(\d)", style)
        if m or style == "title":
            level = int(m.group(2)) if m else 1
            heading = heading[: level - 1] + [t]
            r.segments.append(Seg(f"P{n}", "heading", t, Locator("para", para=n, heading=tuple(heading[:-1])), " › ".join(heading[:-1])))
            r.title = r.title or t
            continue
        r.segments.append(Seg(f"P{n}", "para", t, Locator("para", para=n, heading=tuple(heading)), " › ".join(heading)))
    for ti, table in enumerate(d.tables, 1):
        rows = [[c.text for c in row.cells] for row in table.rows]
        sub = ParseResult("docx")
        _table_segments(sub, f"표{ti}", rows)
        for s in sub.segments:
            n += 1
            r.segments.append(Seg(f"T{ti}.{s.stable_key}", s.kind, s.text, Locator("para", para=n, heading=(f"표 {ti}",), range=s.locator.range), s.context, s.cells))
    return r


def parse_pptx(data: bytes) -> ParseResult:
    from pptx import Presentation

    try:
        prs = Presentation(io.BytesIO(data))
    except Exception as e:
        return ParseResult("pptx", "unsupported", reason=f"PPTX를 열지 못했어요: {type(e).__name__}")
    r = ParseResult("pptx")
    for si, slide in enumerate(prs.slides, 1):
        texts = []
        for sh in slide.shapes:
            if sh.has_text_frame and sh.text_frame.text.strip():
                t = sh.text_frame.text.strip()
                texts.append(t)
                r.segments.append(Seg(f"S{si}.{sh.shape_id}", "slide", t, Locator("slide", slide=si, name=str(sh.shape_id))))
            if getattr(sh, "has_table", False) and sh.has_table:
                for ri, row in enumerate(sh.table.rows, 1):
                    t = " | ".join(c.text for c in row.cells)
                    r.segments.append(Seg(f"S{si}.{sh.shape_id}.R{ri}", "row", t, Locator("slide", slide=si, name=f"{sh.shape_id}:{ri}")))
        if si == 1 and texts:
            r.title = texts[0].splitlines()[0][:80]
    return r


def _hwpx_text(el: ET.Element) -> str:
    return "".join(t.text or "" for t in el.iter() if t.tag.endswith("}t") or t.tag == "t")


def parse_hwpx(data: bytes) -> ParseResult:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return ParseResult("hwpx", "unsupported", reason="HWPX 압축을 열지 못했어요")
    sections = sorted(n for n in z.namelist() if re.match(r"Contents/section\d+\.xml$", n))
    if not sections:
        return ParseResult("hwpx", "unsupported", reason="HWPX 본문(section)을 찾지 못했어요")
    r = ParseResult("hwpx")
    n = 0
    for sec_i, name in enumerate(sections, 1):
        root = ET.fromstring(z.read(name))
        for p in root.iter():
            if not p.tag.endswith("}p"):
                continue
            # 표 안의 문단은 표 행 문단으로도 잡히므로 바깥 p만(자식 p가 없는 것)
            t = _hwpx_text(p).strip()
            if not t or any(c.tag.endswith("}tbl") for c in p.iter() if c is not p):
                continue
            n += 1
            r.segments.append(Seg(f"S{sec_i}P{n}", "para", t, Locator("para", para=n, heading=(f"구역 {sec_i}",) if len(sections) > 1 else ())))
            r.title = r.title or t[:60]
    return r


def parse_hwp(data: bytes) -> ParseResult:
    """HWP 5.0(OLE 복합 문서). BodyText/Section* 스트림의 PARA_TEXT(태그 67)를 읽는다. olefile 필요."""
    try:
        import olefile
    except ImportError:
        return ParseResult("hwp", "unsupported", reason="HWP 파서(olefile)가 설치되지 않았어요")
    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except Exception:
        return ParseResult("hwp", "unsupported", reason="HWP 파일 구조를 읽지 못했어요")
    header = ole.openstream("FileHeader").read() if ole.exists("FileHeader") else b""
    if not header.startswith(b"HWP Document File"):
        return ParseResult("hwp", "unsupported", reason="HWP 5.0 형식이 아니에요(구형 HWP 3.x 미지원)")
    flags = int.from_bytes(header[36:40], "little")
    if flags & 0x02:
        return ParseResult("hwp", "needs_input", reason="암호가 걸린 HWP예요. 암호를 푼 사본을 넣어 주세요")
    compressed = bool(flags & 0x01)
    r = ParseResult("hwp")
    n = 0
    sec = 0
    while ole.exists(f"BodyText/Section{sec}"):
        raw = ole.openstream(f"BodyText/Section{sec}").read()
        if compressed:
            raw = zlib.decompress(raw, -15)
        pos = 0
        while pos + 4 <= len(raw):
            h = int.from_bytes(raw[pos:pos + 4], "little")
            tag, size = h & 0x3FF, (h >> 20) & 0xFFF
            pos += 4
            if size == 0xFFF:
                size = int.from_bytes(raw[pos:pos + 4], "little")
                pos += 4
            body = raw[pos:pos + size]
            pos += size
            if tag == 67:  # HWPTAG_PARA_TEXT
                chars = []
                i = 0
                while i + 1 < len(body):
                    code = int.from_bytes(body[i:i + 2], "little")
                    if code < 32:
                        # 확장 제어 문자는 8 WCHAR(16바이트), 문자 제어는 1 WCHAR
                        if code in (1, 2, 3, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23):
                            i += 16
                            continue
                        if code in (10, 13):
                            chars.append("\n")
                        i += 2
                        continue
                    chars.append(chr(code))
                    i += 2
                t = "".join(chars).strip()
                if t:
                    n += 1
                    r.segments.append(Seg(f"S{sec}P{n}", "para", t, Locator("para", para=n)))
                    r.title = r.title or t[:60]
        sec += 1
    return r


# ───────────────────────── 자막 ─────────────────────────
_CUE = re.compile(r"(\d{1,2}:)?(\d{1,2}):(\d{2})[.,](\d{3})\s*-->\s*(\d{1,2}:)?(\d{1,2}):(\d{2})[.,](\d{3})")


def _secs(h: str | None, m: str, s: str, ms: str) -> float:
    return (int(h[:-1]) * 3600 if h else 0) + int(m) * 60 + int(s) + int(ms) / 1000


def parse_subtitle(data: bytes) -> ParseResult:
    dec = decode_text(data)
    if dec is None:
        return ParseResult("subtitle", "unsupported", reason="자막 인코딩을 해독하지 못했어요")
    r = ParseResult("subtitle")
    lines = dec[0].splitlines()
    i, n = 0, 0
    while i < len(lines):
        m = _CUE.search(lines[i])
        if m:
            a, b = _secs(m.group(1), m.group(2), m.group(3), m.group(4)), _secs(m.group(5), m.group(6), m.group(7), m.group(8))
            txt = []
            i += 1
            while i < len(lines) and lines[i].strip():
                txt.append(re.sub(r"<[^>]+>", "", lines[i]))
                i += 1
            if txt:
                n += 1
                r.segments.append(Seg(f"C{n}", "cue", " ".join(txt), Locator("time", t_start=a, t_end=b)))
        i += 1
    return r


# ───────────────────────── HTML(기사) ─────────────────────────
class _Html(HTMLParser):
    BLOCK = {"p", "h1", "h2", "h3", "h4", "li", "td", "th", "blockquote", "pre", "div", "section", "article", "br"}

    def __init__(self) -> None:
        super().__init__()
        self.blocks: list[str] = []
        self.cur: list[str] = []
        self.skip = 0
        self.title = ""
        self.in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style", "noscript", "nav", "footer", "header", "form", "svg"):
            self.skip += 1
        if tag == "title":
            self.in_title = True
        if tag in self.BLOCK:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "nav", "footer", "header", "form", "svg") and self.skip:
            self.skip -= 1
        if tag == "title":
            self.in_title = False
        if tag in self.BLOCK:
            self._flush()

    def handle_data(self, d: str) -> None:
        if self.in_title:
            self.title += d
        elif not self.skip:
            self.cur.append(d)

    def _flush(self) -> None:
        t = re.sub(r"\s+", " ", "".join(self.cur)).strip()
        if len(t) >= 2:
            self.blocks.append(t)
        self.cur = []


def parse_html(html: str) -> ParseResult:
    p = _Html()
    p.feed(html)
    p._flush()
    r = ParseResult("url", title=p.title.strip() or None)
    for i, b in enumerate(p.blocks, 1):
        r.segments.append(Seg(f"H{i}", "block", b, Locator("block", para=i)))
    body_len = sum(len(b) for b in p.blocks)
    if body_len < 80 or re.search(r"로그인이 필요|login required|sign in to continue|접근 권한이 없", html[:20000], re.I) and body_len < 600:
        r.status = "partial"
        r.reason = "본문 미확보(로그인·오류 페이지만 받음)"
    return r


# ───────────────────────── OCR(tesseract) ─────────────────────────
def _tesseract_tsv(png: bytes, psm: int, timeout: int) -> list[tuple[float, str, int, int, int, int, tuple[int, int, int]]] | None:
    with tempfile.NamedTemporaryFile(suffix=".png") as f:
        f.write(png)
        f.flush()
        try:
            out = subprocess.run(["tesseract", f.name, "stdout", "-l", "kor+eng", "--psm", str(psm), "tsv"], capture_output=True, timeout=timeout, check=False)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None
    if out.returncode != 0:
        return None
    words = []
    for row in out.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or not cols[11].strip():
            continue
        try:
            conf = float(cols[10])
        except ValueError:
            continue
        if conf < 30:
            continue
        words.append((conf, cols[11], int(cols[6]), int(cols[7]), int(cols[8]), int(cols[9]), (int(cols[2]), int(cols[3]), int(cols[4]))))
    return words


_HANGUL1 = re.compile(r"^[가-힣]$")


def _join_syllables(tokens: list[str]) -> str:
    """tesseract가 한글 음절 사이에 넣는 공백을 붙인다(‘하 늘 음향’ → ‘하늘음향’)."""
    out: list[str] = []
    for t in tokens:
        if out and (_HANGUL1.match(t) or _HANGUL1.match(out[-1][-1:]) and len(out[-1]) >= 1 and _HANGUL1.match(out[-1].split()[-1] if out[-1] else "")) and re.match(r"^[가-힣]", t) and re.search(r"[가-힣]$", out[-1]) and (_HANGUL1.match(t) or len(out[-1]) == 1):
            out[-1] = out[-1] + t
        else:
            out.append(t)
    return " ".join(out)


def to_rgb(im: Any, bg: tuple[int, int, int] = (255, 255, 255)) -> Any:
    """투명 픽셀이 있는 이미지(RGBA·LA·투명 팔레트)는 흰 바탕에 합성해 RGB로. 그냥 convert('RGB')하면 투명 바탕이 검게 돼 검은 글자가 사라진다."""
    from PIL import Image as PImage

    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        base = PImage.new("RGB", im.size, bg)
        base.paste(im, mask=im.getchannel("A"))
        return base
    return im.convert("RGB")


def ocr_image(data: bytes, timeout: int = 60) -> tuple[list[tuple[str, tuple[float, float, float, float]]], tuple[int, int], list[list[str]]] | None:
    """한·영 OCR. 줄 단위 텍스트와 원본 크기 기준 정규화 사각형. tesseract가 없으면 None.

    원본 크기로 먼저 읽고 결과가 불충분한 작은 이미지만 2배로 키워 다시 읽는다.
    자동 배치(psm 3)에서 충분한 글자를 못 찾으면 흩어진 글자(psm 11)·한 덩어리(psm 6)로 다시 시도한다.
    좌표는 키운 배율을 되돌려 원본 기준으로 정규화한다.
    세 번째 값: 줄마다 신뢰도가 낮은 낱말(확인 대상). 흐린 줄은 3배로 키워 한 줄로 다시 읽어 본다.
    """
    from PIL import Image as PImage, ImageOps

    try:
        im = PImage.open(io.BytesIO(data))
        im = ImageOps.exif_transpose(im)  # 회전 보정(좌표는 보정된 원본 기준)
        W, H = im.size
        im = to_rgb(im)
    except Exception:
        return None
    best = None
    for scale in (1, 2) if max(W, H) < 1400 else (1,):
        work = im.resize((W * scale, H * scale)) if scale > 1 else im
        buf = io.BytesIO()
        work.save(buf, "PNG")
        png = buf.getvalue()
        for psm in (3, 11, 6):
            words = _tesseract_tsv(png, psm, timeout)
            if words is None:
                return None
            chars = sum(len(word[1]) for word in words)
            score = sum(len(word[1]) * word[0] for word in words)
            if best is None or score > best[0]:
                best = (score, scale, words)
            # 긴 숫자 한 줄이나 저신뢰 오독만으로 확대 재시도를 건너뛰지 않는다.
            if score > 2000 and score >= chars * 85:
                break
        else:
            continue
        best = (score, scale, words)
        break
    if best is None:
        words, scale = [], 1
    else:
        _, scale, words = best
    lines: dict[tuple[int, int, int], list[tuple[str, int, int, int, int, float]]] = {}
    for conf, text, x, y, w, h, key in words:
        lines.setdefault(key, []).append((text, x, y, w, h, conf))
    res, unsure = [], []
    for _, ws in sorted(lines.items()):
        x0 = min(w[1] for w in ws) / scale
        y0 = min(w[2] for w in ws) / scale
        x1 = max(w[1] + w[3] for w in ws) / scale
        y1 = max(w[2] + w[4] for w in ws) / scale
        texts = [(w[0], w[5]) for w in ws]
        if min(c for _, c in texts) < LOW_CONF:  # 흐린 낱말이 있는 줄만 3배로 키워 한 줄로 다시 읽고, 더 확실하면 바꾼다
            again = _reread_line(im, (x0, y0, x1, y1), timeout)
            if again and sum(c for _, c in again) / len(again) > sum(c for _, c in texts) / len(texts):
                texts = again
        res.append((_join_syllables([t for t, _ in texts]), (round(x0 / W, 4), round(y0 / H, 4), round(x1 / W, 4), round(y1 / H, 4))))
        unsure.append([t for t, c in texts if c < LOW_CONF])
    return res, (W, H), unsure


LOW_CONF = 70  # 이보다 낮은 낱말은 사용자 확인 대상(공고 요건의 ‘OCR 확인 필요’)


def _reread_line(im: Any, box: tuple[float, float, float, float], timeout: int) -> list[tuple[str, float]] | None:
    x0, y0, x1, y1 = box
    pad = max(4, int((y1 - y0) * 0.3))
    crop = im.crop((max(0, int(x0) - pad), max(0, int(y0) - pad), min(im.size[0], int(x1) + pad), min(im.size[1], int(y1) + pad)))
    crop = crop.resize((crop.size[0] * 3, crop.size[1] * 3))
    buf = io.BytesIO()
    crop.save(buf, "PNG")
    words = _tesseract_tsv(buf.getvalue(), 7, timeout)
    return [(w[1], w[0]) for w in words] if words else None


def parse_image(data: bytes, ocr: Any = ocr_image) -> ParseResult:
    r = ParseResult("image")
    o = ocr(data)
    if o is None:
        r.status = "partial"
        r.reason = "OCR을 실행하지 못했어요(시각 검색만 가능)"
        r.images.append(Image(data, Locator("image", rect=(0, 0, 1, 1))))
        return r
    lines = o[0]
    for i, (t, rect) in enumerate(lines, 1):
        r.segments.append(Seg(f"O{i}", "ocr", t, Locator("image", rect=rect)))
    r.images.append(Image(data, Locator("image", rect=(0, 0, 1, 1)), has_text=bool(lines)))
    r.title = lines[0][0][:60] if lines else None
    return r


# ───────────────────────── PDF ─────────────────────────
def parse_pdf(data: bytes, ocr: Any = ocr_image, max_pages: int = 500) -> ParseResult:
    """텍스트 PDF는 페이지별 추출, 글자가 없거나 불량한 페이지만 OCR. 좌표는 원본 크기 기준 정규화."""
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        msg = str(e).lower()
        if "password" in msg:
            return ParseResult("pdf", "needs_input", reason="암호가 걸린 PDF예요. 암호를 푼 사본을 넣어 주세요")
        return ParseResult("pdf", "unsupported", reason="손상된 PDF라 열지 못했어요")
    r = ParseResult("pdf")
    ok_pages, ocr_pages, failed = [], [], []
    for pi in range(min(len(pdf), max_pages)):
        page = pdf[pi]
        W, H = page.get_size()
        tp = page.get_textpage()
        text = tp.get_text_range() or ""
        good = len(re.sub(r"\s", "", text)) >= 15 and (text.count("�") / max(1, len(text))) < 0.05
        if good:
            ok_pages.append(pi + 1)
            # 줄 단위로 나눠 문단(빈 줄 기준) 사각형을 계산
            idx = 0
            para: list[tuple[int, int]] = []
            pn = 0

            def emit(span: list[tuple[int, int]]) -> None:
                nonlocal pn
                if not span:
                    return
                a, b = span[0][0], span[-1][1]
                seg_text = text[a:b].strip()
                if not seg_text:
                    return
                xs0, ys0, xs1, ys1 = [], [], [], []
                for ci in range(a, min(b, tp.count_chars())):
                    try:
                        x0, y0, x1, y1 = tp.get_charbox(ci)
                    except Exception:
                        continue
                    if x1 - x0 <= 0:
                        continue
                    xs0.append(x0); ys0.append(y0); xs1.append(x1); ys1.append(y1)
                rect = None
                if xs0:
                    rect = (round(min(xs0) / W, 4), round(1 - max(ys1) / H, 4), round(max(xs1) / W, 4), round(1 - min(ys0) / H, 4))
                pn += 1
                r.segments.append(Seg(f"p{pi + 1}.{pn}", "para", seg_text, Locator("page", page=pi + 1, rect=rect)))

            for ln in text.splitlines(keepends=True):
                a, b = idx, idx + len(ln.rstrip("\r\n"))
                idx += len(ln)
                if not ln.strip():
                    emit(para)
                    para = []
                    continue
                para.append((a, b))
                if len(para) >= 6:
                    emit(para)
                    para = []
            emit(para)
        else:
            bmp = page.render(scale=2).to_pil()
            buf = io.BytesIO()
            bmp.save(buf, "PNG")
            o = ocr(buf.getvalue())
            if o is None or not o[0]:
                failed.append(pi + 1)
                r.images.append(Image(buf.getvalue(), Locator("page", page=pi + 1, rect=(0, 0, 1, 1))))
                continue
            ocr_pages.append(pi + 1)
            for li, (t, rect) in enumerate(o[0], 1):
                r.segments.append(Seg(f"p{pi + 1}.o{li}", "ocr", t, Locator("page", page=pi + 1, rect=rect)))
            r.images.append(Image(buf.getvalue(), Locator("page", page=pi + 1, rect=(0, 0, 1, 1)), True))
    r.coverage = {"pages": len(pdf), "text_pages": ok_pages, "ocr_pages": ocr_pages, "failed_pages": failed}
    if failed:
        r.status = "partial"
        r.reason = f"{len(failed)}쪽은 글자를 찾지 못했어요(p.{', p.'.join(map(str, failed))})"
    first = next((s.text for s in r.segments), "")
    r.title = first.splitlines()[0][:80] if first else None
    return r


def is_ooxml_encrypted(head: bytes, data: bytes) -> bool:
    """암호 걸린 DOCX/XLSX/PPTX는 OLE 컨테이너 안의 EncryptedPackage다."""
    return head.startswith(b"\xd0\xcf\x11\xe0") and b"E\x00n\x00c\x00r\x00y\x00p\x00t\x00e\x00d\x00P\x00a\x00c\x00k\x00a\x00g\x00e" in data[:200000]


def parse_any(fmt: str, data: bytes, name: str, ocr: Any = ocr_image) -> ParseResult:
    """형식 이름으로 파서를 고른다. 지원 범위 밖은 unsupported(원본은 이미 보관됨)."""
    if fmt in ("ole", "doc", "xls", "ppt") and is_ooxml_encrypted(data[:8], data):
        return ParseResult(fmt, "needs_input", reason="암호가 걸린 Office 파일이에요. 암호를 푼 사본을 넣어 주세요")
    table = {
        "pdf": lambda: parse_pdf(data, ocr), "image": lambda: parse_image(data, ocr), "docx": lambda: parse_docx(data),
        "pptx": lambda: parse_pptx(data), "xlsx": lambda: parse_xlsx(data), "csv": lambda: parse_csv(data, name),
        "hwpx": lambda: parse_hwpx(data), "hwp": lambda: parse_hwp(data), "subtitle": lambda: parse_subtitle(data),
        "text": lambda: parse_text(data, "text"), "md": lambda: parse_text(data, "md"), "code": lambda: parse_text(data, "code"),
    }
    fn = table.get(fmt)
    if fn is None:
        legacy = {"doc": "구형 DOC", "xls": "구형 XLS", "ppt": "구형 PPT"}.get(fmt)
        return ParseResult(fmt, "unsupported", reason=f"{legacy}는 지원 범위 밖이에요. DOCX·XLSX·PPTX로 저장해 다시 넣어 주세요" if legacy else "지원하지 않는 형식이에요. 원본은 보관했어요")
    try:
        return fn()
    except Exception as e:  # 파서 실패는 재시도 가능한 오류로(원본은 이미 보관)
        return ParseResult(fmt, "retryable_error", reason=f"추출 중 오류: {type(e).__name__}")
