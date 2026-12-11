/**
 * 홈 오른쪽 업로드 안내의 자리(QA-06·RT-01): 오른쪽 기본 카드 더미 아래, 필름통 선반과 겹치지 않는 곳.
 * 1) 선반 오른쪽 옆에 폭 200px 이상 남으면 그 폭으로 줄여 아래쪽에 둔다(선반과 다른 가로 영역).
 * 2) 아니면 선반 위로 올리고, 높이가 모자라면 설명 줄을 접어 버튼만, 그래도 없으면 숨긴다(상단 바에 ‘파일 넣기’가 있다).
 */
export type Side = { mode: 'full' | 'compact' | 'none'; top: number; left: number; width: number };
export const SIDE_FULL_H = 122, SIDE_COMPACT_H = 44;

export function placeSide(W: number, H: number, cardsBottom: number, dockW: number, dockH: number): Side {
  const margin = W < 1200 ? 24 : 64;
  const dockRight = W / 2 + dockW / 2, dockTop = H - 28 - dockH;
  const room = W - margin - (dockRight + 12);
  const width = Math.min(300, room >= 200 ? room : 300);
  const left = W - margin - width;
  const floor = room >= 200 ? H - 12 : dockTop - 12; // 안내 아래 끝이 넘으면 안 되는 선
  const want = H - 150 - 110; // 넓은 화면의 원래 자리
  for (const [mode, h] of [['full', width < 260 ? SIDE_FULL_H + 26 : SIDE_FULL_H], ['compact', SIDE_COMPACT_H]] as const) {
    if (cardsBottom + h <= floor) return { mode, top: Math.min(Math.max(cardsBottom, want), floor - h), left, width };
  }
  return { mode: 'none', top: 0, left, width };
}
