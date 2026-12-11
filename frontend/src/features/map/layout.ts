/** 근거 지도 배치·집계(순수 함수). 화면(Three.js)과 분리해 node --test로 검사한다. */
type Json = Record<string, any>;
export type P3 = [number, number, number];

export const UNSORTED = 'unsorted'; // 어느 통에도 없는 자료 묶음(가짜 카테고리)

/** 전체 지도: 카테고리를 겹치지 않는 격자에 놓는다. 반지름은 자료 수에 따라 0.8~1.6, 칸 간격 6. */
export function categoryLayout(ids: string[], counts: Record<string, number>) {
  const cols = Math.max(1, Math.ceil(Math.sqrt(ids.length * 1.8)));
  const rows = Math.ceil(ids.length / cols);
  const GAP = 6;
  const pos: Record<string, P3> = {};
  const radius: Record<string, number> = {};
  ids.forEach((id, i) => {
    const r = Math.floor(i / cols), c = i % cols;
    const inRow = r === rows - 1 ? ids.length - r * cols : cols; // 마지막 줄은 가운데 정렬
    pos[id] = [(c - (inRow - 1) / 2) * GAP, ((rows - 1) / 2 - r) * GAP, (r % 2) * -1.5]; // 줄 간격도 6: 이름이 아랫줄 구에 닿지 않게
    radius[id] = 0.8 + Math.min(0.8, Math.sqrt(counts[id] || 1) * 0.25);
  });
  return { pos, radius, width: cols * GAP, height: rows * GAP };
}

/** 상세 지도: 안쪽 자료는 타원, 이웃(다른 주제)은 연결된 안쪽 자료 방향의 바깥 타원에 둔다. */
export function detailLayout(inner: string[], outer: { id: string; anchor?: string }[]) {
  const n = Math.max(1, inner.length);
  const rx = Math.max(7.5, n * 1.7), rz = rx * 0.72; // 앞 카드가 뒤 카드 이름을 가리지 않을 만큼 깊게
  const pos: Record<string, P3> = {};
  const ang: Record<string, number> = {};
  inner.forEach((id, i) => {
    // 좌우 대칭 시작점: 둘이면 좌·우, 홀수면 뒤 가운데부터, 넷 이상 짝수면 비스듬한 모서리부터(앞뒤 일렬로 겹치지 않게)
    const a0 = n === 2 ? Math.PI : n % 2 ? -Math.PI / 2 : Math.PI - Math.PI / n;
    const a = a0 - (i / n) * Math.PI * 2;
    ang[id] = a;
    pos[id] = n === 1 ? [0, 0, 0] : [Math.cos(a) * rx, 0, Math.sin(a) * rz];
  });
  const used: Record<string, number> = {};
  outer.forEach((o, i) => {
    const base = o.anchor != null && ang[o.anchor] != null ? ang[o.anchor] : (i / Math.max(1, outer.length)) * Math.PI * 2;
    const k = (used[o.anchor || ''] = (used[o.anchor || ''] || 0) + 1) - 1;
    const a = base + (k % 2 ? 1 : -1) * Math.ceil(k / 2) * 0.32;
    pos[o.id] = [Math.cos(a) * rx * 1.75, 0.6, Math.sin(a) * rz * 1.75];
  });
  return { pos, rx, rz };
}

/** 문서끼리의 관계를 통 쌍으로 모은다(같은 통 안은 제외). 키는 정렬된 'a|b'. */
export function categoryLinks(relations: Json[], rollsOf: Record<string, string[]>) {
  const out: Record<string, number> = {};
  for (const e of relations) {
    for (const a of rollsOf[e.source] || []) for (const b of rollsOf[e.target] || []) {
      if (a === b) continue;
      const k = a < b ? `${a}|${b}` : `${b}|${a}`;
      out[k] = (out[k] || 0) + 1;
    }
  }
  return out;
}

const SHOWN = new Set(['page', 'slide', 'para', 'sheet', 'lines', 'time']);
/** 카드 아래 짧은 근거 위치(‘슬라이드 2’, ‘A2:D2’). 위치가 없거나 제목·필드뿐이면 null. */
export function shortLoc(loc: Json | null | undefined): string | null {
  if (!loc || !SHOWN.has(loc.kind) || !loc.label) return null;
  if (loc.kind === 'sheet') return String(loc.label).split('!').pop() || null;
  if (loc.kind === 'para') return String(loc.label).split(' › ').pop() || null;
  return loc.label;
}
