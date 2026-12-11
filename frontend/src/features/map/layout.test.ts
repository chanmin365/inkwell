import { test } from 'node:test';
import assert from 'node:assert/strict';
import { categoryLayout, categoryLinks, detailLayout, shortLoc } from './layout';

test('카테고리끼리 칸 간격 이상 떨어진다(이름 겹침 방지)', () => {
  const ids = Array.from({ length: 17 }, (_, i) => `roll:${i}`);
  const { pos, radius } = categoryLayout(ids, {});
  for (const a of ids) for (const b of ids) {
    if (a >= b) continue;
    const d = Math.hypot(pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]);
    assert.ok(d >= 4.5, `${a}-${b} ${d}`);
    assert.ok(d > radius[a] + radius[b] + 1.5);
  }
});

test('상세 배치: 이웃은 안쪽 타원 바깥에 있다', () => {
  const { pos, rx } = detailLayout(['a', 'b', 'c'], [{ id: 'x', anchor: 'a' }, { id: 'y', anchor: 'a' }]);
  for (const id of ['a', 'b', 'c']) assert.ok(Math.abs(pos[id][0]) <= rx + 1e-9);
  assert.ok(Math.hypot(pos.x[0], pos.x[2]) > Math.hypot(pos.a[0], pos.a[2]));
  assert.notDeepEqual(pos.x, pos.y);
  const two = detailLayout(['p', 'q'], []).pos; // 둘이면 앞뒤가 아니라 좌우
  assert.ok(Math.abs(two.p[2]) < 1e-9 && Math.abs(two.q[2]) < 1e-9 && two.p[0] < 0 && two.q[0] > 0);
});

test('통 연결은 다른 통끼리만 세고, 위치는 짧게', () => {
  const links = categoryLinks([{ source: 'd1', target: 'd2' }, { source: 'd1', target: 'd3' }], { d1: ['A'], d2: ['B'], d3: ['A'] });
  assert.deepEqual(links, { 'A|B': 1 });
  assert.equal(shortLoc({ kind: 'sheet', label: '장비!A2:C2' }), 'A2:C2');
  assert.equal(shortLoc({ kind: 'slide', label: '슬라이드 2' }), '슬라이드 2');
  assert.equal(shortLoc({ kind: 'field', label: '제목' }), null);
});
