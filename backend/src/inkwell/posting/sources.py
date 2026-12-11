"""공고 가져오기(2026-12-07): 공개 URL → 채용 상세 본문(글자 + 본문에 삽입된 공고 이미지 OCR), 필요하면 렌더링 캡처.

- 인터넷은 공고 페이지·이미지를 받을 때만 쓴다. OCR(tesseract)·요건 분석(gpt-oss)·내 자료 비교는 맥 안에서.
- 본문 영역만: header·nav·footer·aside·form·script와 광고·추천·다른 공고 목록(클래스·아이디 이름)은 뺀다.
  이미지는 로고·아이콘·배너·광고(이름·크기)를 빼고, 본문 영역의 큰 이미지만 OCR한다. 세로로 긴 이미지는 잘라 읽어 하단 조건까지.
- 상세가 iframe에 있으면 그 문서도 받는다(최대 3개). 글자가 거의 없고 이미지도 없으면 렌더러(Playwright)로 공개 페이지를 열어
  본문 영역을 캡처해 OCR한다(렌더러가 없으면 ‘본문을 가져오지 못했어요’ + 캡처 첨부 안내).
- 결과 구간(segment)은 근거 열기용 위치를 가진다: {"kind":"text","n":문단} 또는 {"kind":"image","asset":이미지 id,"rect":[x0,y0,x1,y1]}.
사용처: posting.application.Postings.process_fetch(워커), attach(캡처·PDF 첨부).
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
SKIP_TAGS = {"script", "style", "noscript", "header", "nav", "footer", "aside", "form", "select", "button", "svg", "template"}
# 광고·추천·다른 공고·회사 소개 카드처럼 본문이 아닌 영역(클래스·아이디 이름의 일부)
NOISE = re.compile(r"(?:^|[-_ ])(?:ad|ads|advert|banner|gnb|lnb|snb|footer|header|nav|menu|breadcrumb|recommend|related|other|similar|popular|"
                   r"list|ranking|sidebar|aside|share|sns|login|comment|cookie|modal|popup|quick|floating)(?:$|[-_ 0-9])", re.I)
IMG_NOISE = re.compile(r"logo|icon|ico_|btn|button|banner|sprite|blank|spacer|pixel|badge|avatar|profile|thumb|emoji|arrow|bullet|/ad[s/_]|adserver|doubleclick", re.I)
DETAIL_HINT = re.compile(r"detail|content|view|recruit|job|posting|jd|desc|position|wd|template|editor|article", re.I)
REQ_WORDS = ("자격", "우대", "필수", "담당", "업무", "모집", "요건", "지원", "경력", "전형", "근무", "복리",
             "required", "requirement", "preferred", "qualification", "responsibilit", "skills", "experience", "apply")
MIN_W, MIN_H = 300, 150  # 이보다 작은 그림은 로고·아이콘으로 본다
MAX_IMAGES, MAX_IFRAMES, TILE_H = 12, 3, 1800


@dataclass
class Asset:
    id: str
    kind: str  # image / render / upload
    url: str | None
    data: bytes
    mime: str
    width: int = 0
    height: int = 0


@dataclass
class Gathered:
    status: str = "ok"  # ok / partial / failed
    title: str | None = None
    final_url: str | None = None
    segments: list[dict[str, Any]] = field(default_factory=list)  # {id, text, loc}
    assets: list[Asset] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # 사람에게 보여 줄 진행·누락 설명
    partial: list[dict[str, str]] = field(default_factory=list)  # 부분 확인의 근거 {kind, text}: ocr_region·parse·no_conditions
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n".join(s["text"] for s in self.segments)


# ───────────────────────── HTML 본문 고르기 ─────────────────────────
class _Node:
    __slots__ = ("tag", "attrs", "children", "parent", "text")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "_Node | None") -> None:
        self.tag, self.attrs, self.parent, self.children, self.text = tag, attrs, parent, [], []


class _Tree(HTMLParser):
    VOID = {"img", "br", "hr", "meta", "link", "input", "source", "area", "base", "col", "embed", "param", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {}, None)
        self.cur = self.root
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        n = _Node(tag, {k: (v or "") for k, v in attrs}, self.cur)
        self.cur.children.append(n)
        if tag == "title":
            self._in_title = True
        if tag not in self.VOID:
            self.cur = n

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent  # type: ignore[assignment]
        if n is not self.root:
            self.cur = n.parent  # type: ignore[assignment]

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if data.strip():
            self.cur.children.append(data)


def _noisy(n: _Node) -> bool:
    if n.tag in SKIP_TAGS:
        return True
    name = f"{n.attrs.get('class', '')} {n.attrs.get('id', '')}"
    return bool(name.strip() and NOISE.search(name) and not DETAIL_HINT.search(n.attrs.get("id", "")))


BLOCK = {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "dd", "dt", "pre", "table", "ul", "ol", "br"}


def _collect(n: _Node, out_text: list[str], out_imgs: list[dict[str, str]], out_frames: list[str], buf: list[str]) -> None:
    for c in n.children:
        if isinstance(c, str):
            buf.append(c.strip())
            continue
        if _noisy(c):
            continue
        if c.tag == "img":
            src = c.attrs.get("data-src") or c.attrs.get("data-original") or c.attrs.get("src") or ""
            if src and not src.startswith("data:"):
                out_imgs.append({"src": src, "alt": c.attrs.get("alt", ""), "w": c.attrs.get("width", ""), "h": c.attrs.get("height", ""), "cls": c.attrs.get("class", "")})
            continue
        if c.tag == "iframe":
            if c.attrs.get("src"):
                out_frames.append(c.attrs["src"])
            continue
        if c.tag in BLOCK and buf:
            out_text.append(" ".join(x for x in buf if x))
            buf.clear()
        _collect(c, out_text, out_imgs, out_frames, buf)
        if c.tag in BLOCK and buf:
            out_text.append(" ".join(x for x in buf if x))
            buf.clear()


def _score(n: _Node) -> float:
    """상세 본문 후보 점수: 채용 낱말이 든 글자 양 + 큰 그림 수 + 이름 힌트."""
    t: list[str] = []
    imgs: list[dict[str, str]] = []
    _collect(n, t, imgs, [], [])
    text = " ".join(t)
    s = len(text) * 0.01 + sum(text.count(w) for w in REQ_WORDS) * 3 + len([i for i in imgs if not IMG_NOISE.search(i["src"] + i["alt"] + i["cls"])]) * 4
    if DETAIL_HINT.search(f"{n.attrs.get('class', '')} {n.attrs.get('id', '')}"):
        s *= 1.3
    return s


def pick_main(html: str) -> tuple[str, list[str], list[dict[str, str]], list[str]]:
    """페이지에서 채용 상세 영역을 고른다. 반환: (제목, 문단들, 그림들, iframe 주소들)."""
    t = _Tree()
    try:
        t.feed(html)
    except Exception:  # 깨진 HTML도 받은 데까지
        pass
    body = t.root
    best, best_s = body, _score(body)
    stack = [body]
    total = best_s or 1
    while stack:  # 전체 점수의 대부분(60% 이상)을 가진 가장 안쪽 요소 = 본문 영역
        n = stack.pop()
        for c in n.children:
            if isinstance(c, str) or _noisy(c) or c.tag in ("img", "iframe"):
                continue
            s = _score(c)
            if s >= total * 0.6 and s > 0:
                best, best_s = c, s
                stack.append(c)
    texts: list[str] = []
    imgs: list[dict[str, str]] = []
    frames: list[str] = []
    _collect(best, texts, imgs, frames, [])
    # 본문 영역 밖의 iframe도 상세일 수 있다(사이트가 본문을 iframe으로 넣는 경우)
    all_frames: list[str] = []
    _collect(body, [], [], all_frames, [])
    for f in all_frames:
        if f not in frames and DETAIL_HINT.search(f):
            frames.append(f)
    texts = [re.sub(r"\s+", " ", x).strip() for x in texts]
    return t.title.strip(), [x for x in texts if len(x) >= 2], imgs, frames


# ───────────────────────── OCR ─────────────────────────
def image_size(data: bytes) -> tuple[int, int] | None:
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:
        return None


def ocr_tall(data: bytes, ocr: Callable[[bytes], Any]) -> tuple[list[tuple[str, tuple[float, float, float, float]]], bool]:
    """세로로 긴 공고 이미지는 겹치게 잘라 읽는다(하단 조건까지). 좌표는 원본 전체 기준 0~1. 반환: ([(글자, 사각형, 흐린 낱말)], OCR 실행 여부)."""
    from PIL import Image

    from inkwell.adapters.parsers.formats import to_rgb
    try:
        im = to_rgb(Image.open(io.BytesIO(data)))
    except Exception:
        return [], False
    W, H = im.size
    if H <= TILE_H * 1.3:
        o = ocr(data)
        return ([(t, r, _unsure(o, i)) for i, (t, r) in enumerate(o[0])] if o else []), o is not None
    out: list[tuple[str, tuple[float, float, float, float], list[str]]] = []
    seen: set[str] = set()
    ran = False
    y = 0
    while y < H:
        y1 = min(H, y + TILE_H)
        buf = io.BytesIO()
        im.crop((0, y, W, y1)).save(buf, "PNG")
        o = ocr(buf.getvalue())
        if o is not None:
            ran = True
            for i, (text, (x0, ty0, x1, ty1)) in enumerate(o[0]):
                key = re.sub(r"\s", "", text)
                gy0 = (y + ty0 * (y1 - y)) / H
                if key in seen and gy0 * H < y + 120:  # 겹친 띠에서 같은 줄 두 번 읽지 않기
                    continue
                seen.add(key)
                out.append((text, (x0, round(gy0, 4), x1, round((y + ty1 * (y1 - y)) / H, 4)), _unsure(o, i)))
        if y1 >= H:
            break
        y = y1 - 120
    return out, ran


def _unsure(o: Any, i: int) -> list[str]:
    """OCR 결과의 세 번째 값(줄마다 흐린 낱말)이 있으면 그 줄 것을. 예전 형식(줄·크기만)이면 없음."""
    return list(o[2][i]) if len(o) > 2 and i < len(o[2]) else []


# ───────────────────────── 모으기 ─────────────────────────
def gather(url: str, fetch: Callable[[str], Any], ocr: Callable[[bytes], Any], render: Callable[[str], Any] | None = None) -> Gathered:
    """공개 URL에서 채용 상세를 모은다. fetch(url)->Fetched, ocr(bytes)->(lines,size)|None, render(url)->{png,text,url}|None."""
    g = Gathered(final_url=url)
    try:
        f = fetch(url)
    except Exception as e:  # 막힘·주소 오류·네트워크
        g.status = "failed"
        g.notes.append(f"페이지를 열지 못했어요({str(e)[:80]})")
        return _maybe_render(g, url, ocr, render)
    if f.status >= 400 or not f.body:
        g.status = "failed"
        g.notes.append(f"페이지가 응답하지 않았어요(HTTP {f.status})")
        return _maybe_render(g, url, ocr, render)
    g.final_url = f.url
    if "image/" in (f.content_type or ""):  # 링크가 공고 이미지 자체
        _ocr_asset(g, Asset("a1", "image", f.url, f.body, f.content_type), ocr)
        return _finish(g)
    html = _decode(f.body, f.content_type)
    title, texts, imgs, frames = pick_main(html)
    g.title = title or None
    for i, t in enumerate(texts, 1):
        g.segments.append({"id": f"t{i}", "text": t, "loc": {"kind": "text", "n": i}})
    # 상세가 iframe에 든 사이트: 그 문서도 같은 방식으로
    for fr in frames[:MAX_IFRAMES]:
        fu = urljoin(f.url, fr)
        try:
            ff = fetch(fu)
        except Exception:
            g.notes.append("본문 틀(iframe) 하나를 열지 못했어요")
            continue
        if ff.status < 400 and ff.body:
            _, t2, i2, _ = pick_main(_decode(ff.body, ff.content_type))
            base = len(g.segments)
            for j, t in enumerate(t2, 1):
                g.segments.append({"id": f"t{base + j}", "text": t, "loc": {"kind": "text", "n": base + j}})
            imgs += [{**x, "base": ff.url} for x in i2]
    g.stats["text_chars"] = sum(len(s["text"]) for s in g.segments)
    # 본문 이미지 OCR(로고·아이콘·배너는 이름·크기로 거름)
    n_ok = n_skip = 0
    seen_src: set[str] = set()
    for im in imgs:
        src = urljoin(im.get("base") or f.url, im["src"])
        if src in seen_src:
            continue
        seen_src.add(src)
        if IMG_NOISE.search(f"{im['src']} {im['alt']} {im['cls']}") or len(g.assets) >= MAX_IMAGES:
            n_skip += 1
            continue
        try:
            fi = fetch(src)
        except Exception:
            g.notes.append("공고 이미지 하나를 받지 못했어요")
            continue
        if fi.status >= 400 or not fi.body:
            continue
        sz = image_size(fi.body)
        if not sz or sz[0] < MIN_W or sz[1] < MIN_H:
            n_skip += 1
            continue
        a = Asset(f"a{len(g.assets) + 1}", "image", src, fi.body, fi.content_type or "image/*", *sz)
        if _ocr_asset(g, a, ocr):
            n_ok += 1
    g.stats.update({"images_read": n_ok, "images_skipped": n_skip})
    if not _has_posting_text(g):  # 글자도 이미지도 부족 → 화면에 그려야 보이는 공고일 수 있다
        _maybe_render(g, f.url, ocr, render)
    return _finish(g, is_link=True)


def _decode(body: bytes, ctype: str | None) -> str:
    m = re.search(r"charset=([\w-]+)", ctype or "", re.I) or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4000], re.I)
    enc = (m.group(1).decode() if isinstance(m.group(1), bytes) else m.group(1)) if m else "utf-8"
    try:
        return body.decode(enc, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


def _ocr_asset(g: Gathered, a: Asset, ocr: Callable[[bytes], Any]) -> bool:
    lines, ran = ocr_tall(a.data, ocr)
    if not ran:
        g.notes.append("OCR을 실행하지 못했어요(tesseract 확인 필요)")
        return False
    if not a.width:
        sz = image_size(a.data) or (0, 0)
        a.width, a.height = sz
    g.assets.append(a)
    base = len(g.segments)
    for j, (t, rect, unsure) in enumerate(lines, 1):
        g.segments.append({"id": f"{a.id}.{j}", "text": t, "loc": {"kind": "image", "asset": a.id, "rect": list(rect)}, **({"unsure": unsure} if unsure else {})})
    if not lines:
        g.notes.append(f"이미지 {a.id}에서 글자를 찾지 못했어요")
    for y0, y1 in uncovered_bands(a.data, [r for _, r, _ in lines]):
        pos = "상단" if (y0 + y1) / 2 < 1 / 3 else "하단" if (y0 + y1) / 2 > 2 / 3 else "중간"
        g.partial.append({"kind": "ocr_region", "asset": a.id, "rect": [0, round(y0, 4), 1, round(y1, 4)],
                          "text": f"이미지 {pos} 일부 글자 인식 실패(세로 {y0 * 100:.0f}~{y1 * 100:.0f}% 구간에 글자로 보이는 부분이 있지만 읽지 못했어요)"})
    return bool(lines) or base != len(g.segments)


def uncovered_bands(data: bytes, rects: list[Any], min_h: float = 0.012) -> list[tuple[float, float]]:
    """글자로 보이는(바탕과 대비가 큰) 가로 띠 중 OCR 줄 상자가 덮지 않은 곳. 반환: 세로 위치 0~1 구간들.
    ponytail: 행 단위 투영이라 같은 높이의 옆 칸 누락은 못 잡는다(두 단 공고는 열 투영이 필요)."""
    from PIL import Image

    from inkwell.adapters.parsers.formats import to_rgb
    try:
        im = to_rgb(Image.open(io.BytesIO(data))).convert("L")
    except Exception:
        return []
    W, H = im.size
    w = min(300, W)
    h = max(1, round(H * w / W))
    px = list(im.resize((w, h)).getdata())
    bg = sorted(px)[len(px) // 2]
    ink = [sum(1 for x in range(w) if abs(px[y * w + x] - bg) > 45) for y in range(h)]
    pad = 0.006
    cov = [any(r[1] - pad <= (y + 0.5) / h <= r[3] + pad for r in rects) for y in range(h)]
    out, y = [], 0
    while y < h:
        if ink[y] >= 2 and not cov[y]:
            y0 = y
            while y < h and (ink[y] >= 2 or (y + 1 < h and ink[y + 1] >= 2)) and not cov[y]:
                y += 1
            if (y - y0) / h >= min_h and sum(ink[y0:y]) >= 12:
                out.append((y0 / h, y / h))
        y += 1
    return out


def _has_posting_text(g: Gathered) -> bool:
    """채용 조건으로 보이는 글이 있는가(조건 낱말 2개 이상). 글자 수가 많아도 조건 낱말이 없으면 메뉴·안내문일 수 있다."""
    t = g.text
    return len(t) >= 20 and sum(t.count(w) for w in REQ_WORDS) >= 2


def _maybe_render(g: Gathered, url: str, ocr: Callable[[bytes], Any], render: Callable[[str], Any] | None) -> Gathered:
    if render is None:
        if g.status != "failed" and not _has_posting_text(g):
            g.notes.append("글자로 된 본문이 거의 없고, 화면 캡처 도구가 없어 그려진 공고를 읽지 못했어요")
        return g
    try:
        r = render(url)
    except Exception as e:
        g.notes.append(f"페이지를 화면에 열어 캡처하지 못했어요({str(e)[:80]})")
        return g
    if not r:
        return g
    g.notes.append("페이지를 화면에 열어 본문 영역을 캡처해 읽었어요")
    if r.get("text") and len(r["text"]) > len(g.text):
        base = len(g.segments)
        for j, t in enumerate([x.strip() for x in r["text"].splitlines() if x.strip()], 1):
            g.segments.append({"id": f"r{base + j}", "text": t, "loc": {"kind": "text", "n": base + j, "rendered": True}})
    for k, png in enumerate(r.get("shots") or [], 1):
        _ocr_asset(g, Asset(f"s{k}", "render", r.get("url") or url, png, "image/png"), ocr)
    if g.status == "failed" and g.segments:
        g.status = "ok"
    return g


def _finish(g: Gathered, is_link: bool = False) -> Gathered:
    """본문 확보 상태. ‘부분 확인’은 근거가 있을 때만(읽지 못한 글자 영역·잘린 첨부·링크에서 조건 문구 없음).
    짧거나 한국어 단서가 적다는 이유만으로는 부분 확인으로 두지 않는다."""
    if not g.segments:
        g.status = "failed"
        if not any("가져오지 못" in n for n in g.notes):
            g.notes.append("본문을 가져오지 못했어요")
        return g
    if is_link and not _has_posting_text(g):
        g.partial.append({"kind": "no_conditions", "text": "링크에서 채용 조건으로 보이는 문구(자격·필수·우대 등)를 찾지 못했어요 · 메뉴나 안내문만 받았을 수 있어요"})
    if g.partial:
        g.status = "partial"
    return g


def from_upload(data: bytes, name: str, mime: str, parsers: Any, ocr: Callable[[bytes], Any], start: int = 1) -> Gathered:
    """스크린샷·PDF 첨부: 이미지는 긴 이미지 나눠 읽기, PDF는 글자 층 + 스캔 쪽 OCR(기존 파서)."""
    g = Gathered()
    aid = f"u{start}"
    if (mime or "").startswith("image/") or re.search(r"\.(png|jpe?g|gif|webp|heic|bmp)$", name or "", re.I):
        _ocr_asset(g, Asset(aid, "upload", None, data, mime or "image/png"), ocr)
    else:
        fmt = parsers.detect(data[:8192], name or "", mime or "")
        res = parsers.parse(fmt, data, name or "공고")
        g.assets.append(Asset(aid, "upload", None, data, mime or "application/pdf"))
        for j, s in enumerate(res.segments, 1):
            loc = s.locator.to_dict() if hasattr(s.locator, "to_dict") else {}
            g.segments.append({"id": f"{aid}.{j}", "text": s.text, "loc": {"kind": "page", "asset": aid, "page": loc.get("page"), "rect": loc.get("rect")}})
        if getattr(res, "status", "ok") == "partial":
            g.partial.append({"kind": "parse", "text": getattr(res, "reason", None) or "첨부 일부만 읽었어요"})
    return _finish(g)


def host_of(url: str) -> str:
    return urlsplit(url).hostname or ""
