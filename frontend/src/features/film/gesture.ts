/**
 * 필름 롤 제스처 판정(R11, 설계서 §10) — React 없이 단위 시험하는 순수 함수.
 *
 * trackPointer: 포인터가 움직이는 동안 시작점 기준 최대 이동 거리·기준 통과 여부·주 방향·마지막 수평 이동량을 누적.
 * classifyPointer: 손을 뗄 때 누적값만으로 판정. 시작점과 끝점만 비교하지 않으므로
 *   끌었다가 제자리에 놓아도 passedThreshold=true → 클릭이 아니다(X04).
 */
export const DRAG_THRESHOLD = 6; // px

export interface PointerTrack {
  x0: number;
  y0: number;
  maxDistance: number;
  passedThreshold: boolean;
  axis: 'none' | 'x' | 'y';
  dx: number; // 마지막 수평 이동량(시작점 기준)
  dy: number;
}

export function startPointer(x: number, y: number): PointerTrack {
  return { x0: x, y0: y, maxDistance: 0, passedThreshold: false, axis: 'none', dx: 0, dy: 0 };
}

export function trackPointer(t: PointerTrack, x: number, y: number): PointerTrack {
  const dx = x - t.x0;
  const dy = y - t.y0;
  const dist = Math.hypot(dx, dy);
  const maxDistance = Math.max(t.maxDistance, dist);
  const passedThreshold = t.passedThreshold || maxDistance >= DRAG_THRESHOLD;
  // 주 방향은 기준을 처음 넘는 순간에 정하고 이후 바꾸지 않는다
  let axis = t.axis;
  if (axis === 'none' && passedThreshold) axis = Math.abs(dx) >= Math.abs(dy) ? 'x' : 'y';
  return { ...t, maxDistance, passedThreshold, axis, dx, dy };
}

export type PointerVerdict =
  | { kind: 'click' }
  | { kind: 'drag'; direction: 'unroll' | 'wind' | 'none' } // 왼쪽 = 펼침, 오른쪽 = 감기
  | { kind: 'ignore' }; // 수직 → 페이지 스크롤에 맡김

export function classifyPointer(t: Pick<PointerTrack, 'maxDistance' | 'passedThreshold' | 'axis' | 'dx'>): PointerVerdict {
  if (!t.passedThreshold && t.maxDistance < DRAG_THRESHOLD) return { kind: 'click' };
  if (t.axis === 'y') return { kind: 'ignore' };
  if (Math.abs(t.dx) < DRAG_THRESHOLD) return { kind: 'drag', direction: 'none' }; // 끌었다 제자리 → 현재 컷 유지
  return { kind: 'drag', direction: t.dx < 0 ? 'unroll' : 'wind' };
}

/** 드래그로 이동할 컷 수: 셀 너비(px)당 한 컷. 끝에서 멈춘다. */
export function cutsMoved(dx: number, cellPx: number): number {
  return Math.round(Math.abs(dx) / Math.max(1, cellPx));
}

export function clampIndex(i: number, n: number): number {
  return Math.max(0, Math.min(Math.max(0, n - 1), i));
}

/** 화면 상태 리듀서: 패널 스택·필름 단계(Esc는 원문 → 상세 → 롤 → 선반 순서로 한 단계씩). */
export type Layer = { t: 'roll'; rollId: string; index: number } | { t: 'detail'; documentId: string; versionId?: string } | { t: 'original'; versionId: string; locator?: unknown };

export function escape(stack: Layer[]): Layer[] {
  return stack.slice(0, -1);
}

export function step(index: number, n: number, dir: -1 | 1): number {
  return clampIndex(index + dir, n);
}
