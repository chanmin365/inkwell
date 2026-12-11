// 일괄 업로드 묶음 계획 시험. 실행: node --test --import tsx src/features/camera/uploader.test.ts
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { keyOf, planBatches, summarize } from './uploader.ts';

const f = (name: string, size: number) => ({ file: { name, size, lastModified: 1 } as unknown as File, path: name });

test('10개 단위·80MB 단위로 나누고 큰 파일은 혼자 보낸다', () => {
  const es = [...Array.from({ length: 12 }, (_, i) => f(`a${i}`, 1000)), f('big', 300 * 1024 * 1024), f('z', 10)];
  const b = planBatches(es);
  assert.deepEqual(b.map((x) => x.length), [10, 2, 1, 1]);
  assert.equal(b[2][0].path, 'big');
});

test('하위 폴더의 같은 이름 파일도 키가 다르다', () => {
  assert.notEqual(keyOf({ file: { size: 1, lastModified: 1 } as File, path: 'a/README.md' }), keyOf({ file: { size: 1, lastModified: 1 } as File, path: 'b/README.md' }));
});

test('개수 요약', () => {
  assert.deepEqual(summarize([{ status: 'saved' }, { status: 'failed' }, { status: 'sending' }] as any), { total: 3, saved: 1, failed: 1, pending: 1 });
});

test('폴더 드롭: 하위 폴더까지 읽고, 읽지 못한 파일 하나는 실패로 남기고 나머지는 계속', async () => {
  const { entriesFromDataTransfer } = await import('./uploader.ts');
  const file = (name: string, ok = true) => ({ isFile: true, isDirectory: false, name, file: (res: any, rej: any) => (ok ? res({ name, size: 3, lastModified: 1 }) : rej(new Error('denied'))) });
  const dir = (name: string, children: any[]) => {
    let given = false;
    return { isFile: false, isDirectory: true, name, createReader: () => ({ readEntries: (res: any) => { res(given ? [] : children); given = true; } }) };
  };
  const root = dir('수업', [file('개요.txt'), dir('1주차', [file('README.txt')]), dir('2주차', [file('README.txt'), file('잠김.txt', false)])]);
  const dt = { items: [{ webkitGetAsEntry: () => root }], files: [] } as any;
  const es = await entriesFromDataTransfer(dt);
  assert.deepEqual(es.map((e) => [e.path, !!e.error]), [['수업/개요.txt', false], ['수업/1주차/README.txt', false], ['수업/2주차/README.txt', false], ['수업/2주차/잠김.txt', true]]);
});

test('Finder에서 여러 파일을 놓으면(폴더 아님) 파일마다 항목', async () => {
  const { entriesFromDataTransfer } = await import('./uploader.ts');
  const files = Array.from({ length: 10 }, (_, i) => ({ name: `f${i}.txt`, size: 1, lastModified: 1 }));
  const dt = { items: files.map((f) => ({ webkitGetAsEntry: () => ({ isFile: true, name: f.name, file: (res: any) => res(f) }) })), files } as any;
  assert.equal((await entriesFromDataTransfer(dt)).length, 10);
});

test('폴더 드롭: 루트 폴더명까지 출처 경로에 남는다(Korean Language/수업/1주차.pdf)', async () => {
  const { entriesFromDataTransfer } = await import('./uploader.ts');
  const file = (name: string) => ({ isFile: true, isDirectory: false, name, file: (res: any) => res({ name, size: 3, lastModified: 1 }) });
  const dir = (name: string, children: any[]) => {
    let given = false;
    return { isFile: false, isDirectory: true, name, createReader: () => ({ readEntries: (res: any) => { res(given ? [] : children); given = true; } }) };
  };
  const root = dir('Korean Language', [dir('수업', [file('1주차.pdf'), file('메모.txt')]), dir('과제', [file('메모.txt')])]);
  const es = await entriesFromDataTransfer({ items: [{ webkitGetAsEntry: () => root }], files: [] } as any);
  assert.deepEqual(es.map((e) => e.path).sort(), ['Korean Language/과제/메모.txt', 'Korean Language/수업/1주차.pdf', 'Korean Language/수업/메모.txt']);
});

test('프로젝트 폴더 드롭: 숨김·빌드 폴더·.gitignore 대상은 건너뛰고 센다(안은 읽지 않음)', async () => {
  const { entriesFromDataTransfer } = await import('./uploader.ts');
  const file = (name: string, text = 'x') => ({ isFile: true, isDirectory: false, name, file: (res: any) => res({ name, size: text.length, lastModified: 1, text: async () => text }) });
  const opened: string[] = [];
  const dir = (name: string, children: any[]) => {
    let given = false;
    return { isFile: false, isDirectory: true, name, createReader: () => { opened.push(name); return { readEntries: (res: any) => { res(given ? [] : children); given = true; } }; } };
  };
  const root = dir('korean language', [
    file('.gitignore', '# 비밀\n*.env\nClaude\\ outputs/\n/local.properties\n'),
    file('README.md'), file('local.properties'), file('openai.env'),
    dir('.git', [file('HEAD')]), dir('app', [dir('build', [file('a.class')]), dir('src', [file('Main.kt'), file('local.properties')])]),
    dir('Claude outputs', [file('x.md')]), dir('docs', [file('기획.md'), file('.DS_Store')]),
  ]);
  const skipped = { n: 0 };
  const es = await entriesFromDataTransfer({ items: [{ webkitGetAsEntry: () => root }], files: [] } as any, skipped);
  assert.deepEqual(es.map((e) => e.path).sort(), ['korean language/README.md', 'korean language/app/src/Main.kt', 'korean language/app/src/local.properties', 'korean language/docs/기획.md']);
  assert.equal(skipped.n, 7); // .gitignore, local.properties, openai.env, .git, build, Claude outputs, .DS_Store
  assert.ok(!opened.includes('.git') && !opened.includes('build'));
});

test('폴더 고르기 결과 거르기: 같은 규칙', async () => {
  const { filterEntries } = await import('./ignore.ts');
  const f = (path: string, text = '') => ({ path, file: { name: path.split('/').pop(), size: 1, lastModified: 1, text: async () => text } as any });
  const r = await filterEntries([f('P/.gitignore', '*.env\nsecrets/\n!keep.env\n'), f('P/a.md'), f('P/x.env'), f('P/keep.env'), f('P/secrets/k.txt'), f('P/node_modules/m.js'), f('P/.idea/w.xml')]);
  assert.deepEqual(r.kept.map((e) => e.path), ['P/a.md', 'P/keep.env']);
  assert.equal(r.excluded, 5);
});

test('폴더를 놓으면 폴더 항목(루트 이름·상대 경로), 낱개 파일은 그대로 낱개', async () => {
  const { entriesFromDataTransfer, entriesFromFileList } = await import('./uploader.ts');
  const file = (name: string) => ({ isFile: true, isDirectory: false, name, file: (res: any) => res({ name, size: 3, lastModified: 1 }) });
  const dir = (name: string, children: any[]) => {
    let given = false;
    return { isFile: false, isDirectory: true, name, createReader: () => ({ readEntries: (res: any) => { res(given ? [] : children); given = true; } }) };
  };
  const es = await entriesFromDataTransfer({ items: [{ webkitGetAsEntry: () => dir('Korean Language', [dir('수업', [file('메모.txt')]), dir('과제', [file('메모.txt')])]) }, { webkitGetAsEntry: () => file('따로.pdf') }], files: [] } as any);
  assert.deepEqual(es.map((e) => [e.folder || null, e.rel || null, e.path]), [
    ['Korean Language', '수업/메모.txt', 'Korean Language/수업/메모.txt'], ['Korean Language', '과제/메모.txt', 'Korean Language/과제/메모.txt'], [null, null, '따로.pdf']]);
  const picked = entriesFromFileList([{ name: '1주차.pdf', webkitRelativePath: 'Korean Language/수업/1주차.pdf' }, { name: 'a.pdf', webkitRelativePath: '' }] as any);
  assert.deepEqual(picked.map((e) => [e.folder || null, e.rel || null]), [['Korean Language', '수업/1주차.pdf'], [null, null]]);
});
