import { test } from 'node:test';
import assert from 'node:assert/strict';
import { placeSide, SIDE_COMPACT_H } from './side';

const overlap = (a: number[], b: number[]) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];

test('안내는 카드 아래·선반과 겹치지 않음(1024·1100·1280·1440)', () => {
  for (const [W, H, dockW, dockH] of [[1024, 720, 496, 101], [1100, 720, 520, 101], [1280, 720, 484, 106], [1440, 900, 600, 117]]) {
    const cardsBottom = 0.4 * H + 232 + 18;
    const s = placeSide(W, H, cardsBottom, dockW, dockH);
    assert.notEqual(s.mode, 'none', `${W}`);
    const h = s.mode === 'full' ? 122 : SIDE_COMPACT_H;
    const side = [s.left, s.top, s.left + s.width, s.top + h];
    const dock = [W / 2 - dockW / 2, H - 28 - dockH, W / 2 + dockW / 2, H - 28];
    assert.ok(!overlap(side, dock), `${W}: 선반과 겹침 ${side} ${dock}`);
    assert.ok(s.top >= cardsBottom && side[2] <= W, `${W}: 카드 위·화면 밖`);
  }
});
