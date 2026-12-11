// 제스처 순수 함수 시험(X04, R11). 실행: node --test --import tsx src/features/film/gesture.test.ts
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { classifyPointer, startPointer, trackPointer, step, escape, cutsMoved } from './gesture.ts';

const path = (pts: [number, number][]) => pts.reduce((t, [x, y]) => trackPointer(t, x, y), startPointer(pts[0][0], pts[0][1]));

test('6px 미만으로 떼면 클릭', () => {
  assert.deepEqual(classifyPointer(path([[100, 100], [103, 102], [104, 101]])), { kind: 'click' });
});

test('X04: 6px 넘게 끌었다 제자리로 돌아와 놓으면 클릭이 아니다', () => {
  const t = path([[100, 100], [90, 100], [80, 101], [100, 100]]);
  assert.ok(t.maxDistance >= 6 && t.passedThreshold);
  const v = classifyPointer(t);
  assert.equal(v.kind, 'drag');
  assert.deepEqual(v, { kind: 'drag', direction: 'none' });
});

test('왼쪽 드래그는 펼침, 오른쪽은 감기', () => {
  assert.deepEqual(classifyPointer(path([[100, 100], [40, 104]])), { kind: 'drag', direction: 'unroll' });
  assert.deepEqual(classifyPointer(path([[100, 100], [170, 98]])), { kind: 'drag', direction: 'wind' });
});

test('수직 성분이 크면 무시(페이지 스크롤)', () => {
  assert.deepEqual(classifyPointer(path([[100, 100], [102, 160]])), { kind: 'ignore' });
});

test('컷 이동은 끝에서 멈추고, 컷이 하나면 유지', () => {
  assert.equal(step(0, 3, -1), 0);
  assert.equal(step(2, 3, 1), 2);
  assert.equal(step(0, 1, 1), 0);
  assert.equal(cutsMoved(-250, 120), 2);
});

test('Esc는 한 단계만 닫는다', () => {
  const s = escape([{ t: 'roll', rollId: 'r', index: 0 }, { t: 'detail', documentId: 'd' }]);
  assert.equal(s.length, 1);
});
