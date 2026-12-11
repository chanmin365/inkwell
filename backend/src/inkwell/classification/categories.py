"""고정 카테고리 7개와 미분류(2026-12-10). 분류 기준은 자료의 실제 사용 목적이다(낱말·파일명이 아니라).

모델은 허용된 id 중 하나 또는 unsorted를 내고, 서버(validate_category)가 id·확신·본문 근거를 확인한 뒤에만 적용한다.
세부 주제(Java, 식문화 등)는 태그로만 남기고 통을 새로 만들지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Category:
    id: str
    roll_id: str
    name: str
    rule: str


CATEGORIES = (
    Category("school", "cat_school", "학업·학교", "수업·과제·시험·학교 행정에 쓰는 자료(강의자료, 제출 과제, 수업 발표)"),
    Category("work", "cat_work", "업무·프로젝트", "특정 일이나 프로젝트를 기획·제작·운영하는 자료(회의록, 행사 견적서, 프로젝트 폴더)"),
    Category("dev", "cat_dev", "개발·기술", "여러 작업에서 다시 참고할 기술 지식(개념 정리, 예제 코드, 오류 해결 메모)"),
    Category("career", "cat_career", "취업·커리어", "지원과 경력 관리에 쓰는 자료(채용공고, 이력서, 제출용 포트폴리오, 면접 준비)"),
    Category("life", "cat_life", "생활·취미", "일상이나 취미에서 직접 쓰는 자료(여행 일정, 식물 관리, 레시피)"),
    Category("finance", "cat_finance", "금융·행정", "결제·정산·계약·행정처리가 주목적인 자료(영수증, 지출 증빙, 세금 서류, 신청서)"),
    Category("reference", "cat_reference", "레퍼런스·아이디어", "참고하거나 아이디어를 얻으려고 모은 자료(브랜드 사례, 디자인 캡처, 레퍼런스)"),
)
BY_ID = {c.id: c for c in CATEGORIES}
BY_ROLL = {c.roll_id: c for c in CATEGORIES}
ROLL_IDS = tuple(c.roll_id for c in CATEGORIES)
UNSORTED = "unsorted"


def validate_category(raw: Any, seg_ids: set[str]) -> dict[str, Any]:
    """모델 답 검증. 허용 id + 확신 high/medium + 이유 + 본문 근거 구간이 모두 있어야 배치한다.
    하나라도 없으면 unsorted(근거 부족). 애매한 자료를 ‘레퍼런스’로 보내는 기본값은 없다."""
    if not isinstance(raw, dict):
        raise ValueError("category 응답은 객체여야 함")
    cid = str(raw.get("category") or "").strip()
    reason = str(raw.get("reason") or "").strip()[:200]
    ids = [str(x).strip() for x in (raw.get("segment_ids") or []) if str(x).strip() in seg_ids][:3]
    conf = str(raw.get("confidence") or "").strip().lower()
    if cid not in BY_ID:
        return {"category": UNSORTED, "status": "unsorted", "reason": reason or "목적을 판단할 근거가 부족해요", "segment_ids": ids}
    if conf not in ("high", "medium") or not reason or not ids:
        why = "확신이 낮아요" if conf not in ("high", "medium") else ("이유가 없어요" if not reason else "본문 근거가 없어요")
        return {"category": UNSORTED, "status": "unsorted", "reason": f"근거 부족({why}) · 모델 제안: {BY_ID[cid].name}", "segment_ids": ids}
    return {"category": cid, "status": "decided", "reason": reason, "segment_ids": ids}
