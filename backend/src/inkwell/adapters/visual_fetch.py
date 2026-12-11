"""로컬 시각 특징(ImageFeatures)과 URL 수집(UrlFetcher) 어댑터.

- 시각 특징: dHash(64비트) + HSV 색 히스토그램. 모델 없이 노트북 안에서 계산한다(R08 로고 검색).
- URL 수집: 내부 주소·루프백·링크로컬과 재지정 우회를 차단(R09). 본문은 데이터로만 취급.
"""
from __future__ import annotations

import colorsys
import io
import ipaddress
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import numpy as np

COLOR_BINS = ["red", "orange", "yellow", "green", "blue", "purple", "pink"]


@dataclass(frozen=True)
class Visual:
    dhash: str
    hist: bytes  # float32 × 12
    colors: list[str]


def visual_features(data: bytes) -> Visual | None:
    from PIL import Image

    from inkwell.adapters.parsers.formats import to_rgb

    try:
        im = to_rgb(Image.open(io.BytesIO(data)))
    except Exception:
        return None
    g = im.convert("L").resize((9, 8))
    px = np.asarray(g, dtype=np.int16)
    bits = (px[:, 1:] > px[:, :-1]).flatten()
    dh = "".join("1" if b else "0" for b in bits)
    dhash = f"{int(dh, 2):016x}"
    small = np.asarray(im.resize((48, 48)), dtype=np.float32) / 255.0
    hist = np.zeros(12, dtype=np.float32)  # 7 색상 + 흰·검·회 + 채도평균 + 밝기평균
    counts: dict[str, int] = {}
    for r, gg, b in small.reshape(-1, 3):
        h, s, v = colorsys.rgb_to_hsv(float(r), float(gg), float(b))
        if v < 0.18:
            name = "black"
        elif s < 0.15:
            name = "white" if v > 0.85 else "gray"
        else:
            deg = h * 360
            if (deg >= 330 or deg < 15) and v > 0.75 and s < 0.6:
                name = "pink"
            elif deg >= 300 or deg < 15:
                name = "pink" if s < 0.55 else "red"
            elif deg < 40:
                name = "orange"
            elif deg < 70:
                name = "yellow"
            elif deg < 170:
                name = "green"
            elif deg < 255:
                name = "blue"
            else:
                name = "purple"
        counts[name] = counts.get(name, 0) + 1
    order = COLOR_BINS + ["white", "black", "gray"]
    total = sum(counts.values()) or 1
    for i, n in enumerate(order):
        hist[i] = counts.get(n, 0) / total
    hist[10] = float(small.std())
    hist[11] = float(small.mean())
    colors = [n for n in order if counts.get(n, 0) / total >= 0.12 and n not in ("gray",)]
    return Visual(dhash, hist.tobytes(), colors)


def visual_similarity(a_hash: str, a_hist: bytes, b_hash: str, b_hist: bytes) -> float:
    """0~1. 해시 해밍 거리(구도)와 색 분포(코사인)를 섞는다."""
    ham = bin(int(a_hash, 16) ^ int(b_hash, 16)).count("1")
    hs = 1 - ham / 64
    x = np.frombuffer(a_hist, dtype=np.float32)[:10]
    y = np.frombuffer(b_hist, dtype=np.float32)[:10]
    cs = float(x @ y / ((np.linalg.norm(x) * np.linalg.norm(y)) or 1))
    return round(0.65 * hs + 0.35 * cs, 4)


# ───────────────────────── URL 수집 ─────────────────────────
class FetchBlocked(Exception):
    pass


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _check_host(host: str) -> None:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise FetchBlocked(f"주소를 찾지 못했어요: {host}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.version == 6 and ip in _NAT64:  # NAT64(64:ff9b::/96) 망: 안에 든 IPv4로 판정
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise FetchBlocked("내부 주소로는 수집하지 않아요")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # type: ignore[no-untyped-def]
        return None


@dataclass
class Fetched:
    url: str
    status: int
    content_type: str
    body: bytes


class SafeFetcher:
    """SSRF 가드: 매 재지정마다 호스트를 다시 검사한다. 최대 5회, 10MB, 20초."""

    def __init__(self, timeout: float = 20, max_bytes: int = 10 * 1024 * 1024) -> None:
        self.timeout, self.max_bytes = timeout, max_bytes
        self.opener = urllib.request.build_opener(_NoRedirect)

    def fetch(self, url: str, ua: str | None = None) -> Fetched:
        for _ in range(6):
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise FetchBlocked("http/https 주소만 수집해요")
            _check_host(parts.hostname)
            req = urllib.request.Request(url, headers={"User-Agent": ua or "INKWELL/0.1 (local archive)", "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5"})
            try:
                resp = self.opener.open(req, timeout=self.timeout)
            except urllib.error.HTTPError as e:
                if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                    url = urljoin(url, e.headers["Location"])
                    continue
                return Fetched(url, e.code, e.headers.get("Content-Type", ""), b"")
            body = resp.read(self.max_bytes + 1)[: self.max_bytes]
            return Fetched(url, resp.status, resp.headers.get("Content-Type", ""), body)
        raise FetchBlocked("재지정이 너무 많아요")


class OfflineFetcher:
    """네트워크가 없을 때(T30): 링크만 보존하고 본문 미확보로 표시."""

    def fetch(self, url: str, ua: str | None = None) -> Fetched:
        raise FetchBlocked("인터넷에 연결되어 있지 않아 본문을 받지 못했어요")


def youtube_id(url: str) -> str | None:
    m = re.search(r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/shorts/)([\w-]{6,})", url)
    return m.group(1) if m else None
