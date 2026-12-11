"""캡처·파일·표 일부로 검색(R08). 입력은 임시 영역(temp DB·temp 볼륨)에만 두고 TTL 1시간.

결과 구획: 동일 파일/원본 후보(source_candidate) · 내용이 관련된 자료(related) · 시각적으로 유사(visual).
한 문서의 서로 먼 행에서 단어를 주워 한 줄 일치로 판정하지 않는다(같은 행 구간 안에서만 강한 후보).
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from typing import Any

from inkwell.catalog.application import CaptureItem, CaptureItems
from inkwell.shared.app import Deps, dumps, loads
from inkwell.shared.kernel import Expired, Invalid, Locator, NotInScope, compact

VISUAL_MIN = 0.80


def _tokens(line: str) -> list[str]:
    parts = [p for p in re.split(r"\t|\||\s{2,}|,(?=\D)", line) if p.strip()]
    if len(parts) <= 1:
        parts = line.split()
    toks = []
    for p in parts:
        c = compact(p)
        if len(c) >= 2 or c.isdigit():
            toks.append(c)
    return list(dict.fromkeys(toks))


class QueryInputs:
    def __init__(self, deps: Deps, capture: CaptureItems) -> None:
        self.d = deps
        self.capture = capture

    def create(self, kind: str, data: bytes | None = None, text: str | None = None, filename: str | None = None, mime: str = "") -> dict[str, Any]:
        d = self.d
        if kind not in ("image", "table", "text", "file"):
            raise Invalid("입력 종류는 image·table·text·file이에요")
        qid = d.ids.new("q")
        now = d.now_dt()
        path, sha, ocr_lines = None, None, None
        if data is not None:
            sha = hashlib.sha256(data).hexdigest()
            path = d.tempfiles.write(qid, data)
            fmt = d.parsers.detect(data[:8192], filename or "", mime)
            if fmt == "image":
                o = d.parsers.ocr(data)
                ocr_lines = [{"text": t, "rect": list(r)} for t, r in (o[0] if o else [])]
                text = "\n".join(x["text"] for x in ocr_lines) if ocr_lines else (text or "")
                kind = "image"
            elif fmt not in ("unknown",):
                res = d.parsers.parse(fmt, data, filename or "")
                text = "\n".join(s.text for s in res.segments[:400])
        with d.tempdb.uow() as tx:
            tx.insert("query_inputs", {"id": qid, "purpose": "search", "kind": kind, "file_name": filename, "mime": mime, "temp_path": path, "sha256": sha,
                                       "text": text, "ocr": dumps(ocr_lines) if ocr_lines is not None else None, "created_at": now.isoformat(),
                                       "expires_at": (now + timedelta(seconds=d.settings.query_input_ttl_seconds)).isoformat()})
        return {"query_input_id": qid, "kind": kind, "expires_at": (now + timedelta(seconds=d.settings.query_input_ttl_seconds)).isoformat(),
                "ocr_lines": len(ocr_lines or []), "has_text": bool((text or "").strip())}

    def _get(self, qid: str) -> dict[str, Any]:
        with self.d.tempdb.read() as tx:
            q = tx.one("SELECT * FROM query_inputs WHERE id=?", qid)
        if not q or q["closed"]:
            raise Expired("검색 입력이 닫혔거나 만료됐어요. 다시 첨부해 주세요")
        if datetime.fromisoformat(q["expires_at"]) <= self.d.now_dt():
            self.close(qid)
            raise Expired("검색 입력이 만료됐어요(1시간). 다시 첨부해 주세요")
        return q

    def close(self, qid: str) -> dict[str, Any]:
        with self.d.tempdb.uow() as tx:
            q = tx.one("SELECT * FROM query_inputs WHERE id=?", qid)
            tx.x("DELETE FROM query_inputs WHERE id=?", qid)
        if q:
            self.d.tempfiles.remove(q["temp_path"])
        return {"closed": qid}

    def sweep(self) -> int:
        """비정상 종료 대비 TTL 정리(임시 파일·OCR 결과)."""
        now = self.d.now().__str__()
        with self.d.tempdb.uow() as tx:
            old = tx.q("SELECT id, temp_path FROM query_inputs WHERE expires_at <= ? OR closed=1", now)
            tx.x("DELETE FROM query_inputs WHERE expires_at <= ? OR closed=1", now)
        for o in old:
            self.d.tempfiles.remove(o["temp_path"])
        return len(old)

    def promote(self, qid: str, promote_key: str) -> dict[str, Any]:
        """‘자료실에도 저장’: 같은 승격 키는 영구 Capture에 기록돼 재전송에 같은 ID를 돌려준다."""
        with self.d.db.read() as tx:
            c = tx.one("SELECT * FROM captures WHERE client_request_id=? AND item_key='query-input'", f"promote:{promote_key}")
        if c:
            return {"status": "existing", "capture_id": c["id"], "document_id": c["document_id"], "version_id": c["version_id"]}
        q = self._get(qid)
        if q["temp_path"]:
            with open(q["temp_path"], "rb") as f:
                data = f.read()
            item = CaptureItem("query-input", "file", "promote", filename=q["file_name"] or f"캡처-{qid}.png", mime=q["mime"] or "", chunks=[data])
        else:
            item = CaptureItem("query-input", "text", "promote", text=q["text"] or "")
        r = self.capture.execute(f"promote:{promote_key}", [item])[0]
        return r.to_dict()

    # ─────────────── 검색 ───────────────
    def search(self, qid: str) -> dict[str, Any]:
        q = self._get(qid)
        text = q["text"] or ""
        lines = [ln for ln in text.splitlines() if ln.strip()]
        rows = [(_tokens(ln), ln) for ln in lines]
        rows = [(t, ln) for t, ln in rows if len(t) >= 2]
        cap_entity = re.search(r"([A-Za-z가-힣0-9]+(?:업체|상사|렌탈|음향))", text)
        source, related, visual = {}, {}, {}
        with self.d.db.read() as tx:
            docs = {r["id"]: r for r in tx.q("SELECT d.*, p.entity FROM documents d LEFT JOIN version_profiles p ON p.version_id=d.current_version_id WHERE d.visibility='active'")}
            if q["sha256"]:
                for v in tx.q("SELECT v.* FROM versions v JOIN blobs b ON b.id=v.blob_id WHERE b.sha256=?", q["sha256"]):
                    if v["document_id"] in docs:
                        source[v["document_id"]] = self._hit(tx, docs, v["document_id"], v["id"], [{"quote": "파일 해시 정확 일치", "locator": {"kind": "field", "name": "파일"}, "label": "같은 파일", "version_id": v["id"]}], "file_hash")
            if rows:
                segs = tx.q("SELECT s.*, v.document_id FROM segments s JOIN versions v ON v.id=s.version_id WHERE s.generation=v.index_generation AND s.kind IN ('row','ocr','para','block','line','slide')")
                for s in segs:
                    if s["document_id"] not in docs:
                        continue
                    c = s["compact_text"]
                    for toks, ln in rows:
                        found = [t for t in toks if t in c]
                        nums = [t for t in toks if re.fullmatch(r"\d+", t)]
                        if len(found) >= max(2, int(len(toks) * 0.75 + 0.999)) and all(n in c for n in nums):
                            loc = Locator.from_dict(loads(s["locator"]))
                            ev = {"segment_id": s["id"], "version_id": s["version_id"], "quote": s["raw_text"][:200], "locator": loc.to_dict(), "label": loc.label(), "matched": ln}
                            h = source.setdefault(s["document_id"], self._hit(tx, docs, s["document_id"], s["version_id"], [], "row"))
                            if len(h["evidence"]) < 3:
                                h["evidence"].append(ev)
                            break
                # 관련 자료: 같은 행은 아니지만 단서(품목·업체명·연락처)가 맞는 문서
                all_tokens = {t for toks, _ in rows for t in toks if not re.fullmatch(r"\d+", t)}
                if cap_entity:
                    all_tokens.add(compact(cap_entity.group(1)))
                for did in docs:
                    if did in source:
                        continue
                    segs_d = tx.q("SELECT s.id, s.raw_text, s.compact_text, s.locator, s.version_id FROM segments s JOIN documents d ON d.current_version_id=s.version_id WHERE d.id=?", did)
                    best = None
                    for s in segs_d:
                        k = [t for t in all_tokens if t in s["compact_text"]]
                        if k and (best is None or len(k) > len(best[1])):
                            best = (s, k)
                    if best and (len(best[1]) >= 2 or (cap_entity and compact(cap_entity.group(1)) in best[1])):
                        s = best[0]
                        loc = Locator.from_dict(loads(s["locator"]))
                        related[did] = self._hit(tx, docs, did, s["version_id"], [{"segment_id": s["id"], "version_id": s["version_id"], "quote": s["raw_text"][:200], "locator": loc.to_dict(), "label": loc.label(), "clues": best[1]}], "related")
            if q["kind"] == "image" and q["temp_path"]:
                with open(q["temp_path"], "rb") as f:
                    vf = self.d.parsers.visual(f.read())
                if vf:
                    for r in tx.q("SELECT i.*, v.document_id FROM image_features i JOIN versions v ON v.id=i.version_id"):
                        if r["document_id"] not in docs or r["document_id"] in source:
                            continue
                        sim = self.d.parsers.visual_similarity(vf.dhash, vf.hist, r["dhash"], r["hist"])
                        if sim >= VISUAL_MIN:
                            loc = Locator.from_dict(loads(r["locator"]))
                            h = self._hit(tx, docs, r["document_id"], r["version_id"], [{"version_id": r["version_id"], "quote": f"시각 유사도 {sim:.2f}", "locator": loc.to_dict(), "label": loc.label()}], "visual")
                            h["similarity"] = sim
                            # 업체 신원: 같은 문서 안에 업체명이 OCR로 확인될 때만 그 업체 자료를 연결(시각 근접도만으로 단정 금지)
                            ent = docs[r["document_id"]]["entity"] or self._entity_in(tx, r["version_id"])
                            if ent:
                                h["identity"] = {"entity": ent, "basis": "같은 이미지가 든 문서의 업체명",
                                                 "documents": [self._hit(tx, docs, x["id"], x["current_version_id"], [], "entity") for x in docs.values()
                                                               if x["id"] != r["document_id"] and (x["entity"] == ent or ent in (x["title_override"] or x["title"]))][:5]}
                            else:
                                h["identity"] = None
                            prev = visual.get(r["document_id"])
                            if not prev or prev["similarity"] < sim:
                                visual[r["document_id"]] = h
        if cap_entity:
            ce = compact(cap_entity.group(1))
            for h in source.values():
                if h.get("entity") and compact(h["entity"]) != ce:
                    h["note"] = "다른 업체 문서"
        return {"query_input_id": qid, "sections": {
            "source_candidate": sorted(source.values(), key=lambda h: h["document_id"]),
            "related": sorted(related.values(), key=lambda h: h["document_id"]),
            "visual": sorted(visual.values(), key=lambda h: -h.get("similarity", 0)),
        }, "applied_filters": [], "relaxations": []}

    def _entity_in(self, tx: Any, vid: str) -> str | None:
        for s in tx.q("SELECT raw_text FROM segments WHERE version_id=?", vid):
            m = re.search(r"([A-Za-z가-힣0-9]+(?:업체|상사|렌탈|음향|스튜디오|기획))", s["raw_text"].replace(" ", ""))
            if m:
                return m.group(1)
        return None

    def _hit(self, tx: Any, docs: dict[str, Any], did: str, vid: str, evidence: list[dict[str, Any]], match_type: str) -> dict[str, Any]:
        doc = docs[did]
        return {"document_id": did, "title": doc["title_override"] or doc["title"], "version_id": vid, "current_version_id": doc["current_version_id"],
                "old_version": vid != doc["current_version_id"], "match_type": match_type, "evidence": evidence, "entity": doc["entity"]}
