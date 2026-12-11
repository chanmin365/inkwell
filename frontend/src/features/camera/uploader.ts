/**
 * 여러 파일·폴더 업로드: 안전한 크기로 나눠 보내고 항목별 결과를 모은다(R01).
 * - 한 요청에 최대 10개 · 합계 80MB. 80MB보다 큰 파일은 혼자 보낸다(한 파일 실패가 나머지를 막지 않음).
 * - 같은 묶음 안의 항목 키는 상대 경로+크기+수정 시각이라, 재시도해도 이미 저장된 항목은 같은 Capture(중복 없음).
 * - 서버 저장 한도(기본 200MB)를 넘는 파일은 413으로 그 파일만 실패한다.
 */
import { type IgnoreRule, ignoredBy, parseGitignore, skipByName } from './ignore';

// folder: 폴더째 올린 항목이면 루트 폴더 이름(→ 폴더 카드 하나), rel: 루트 아래 상대 경로. 없으면 낱개 자료.
export interface UploadEntry { file: File; path: string; error?: string; folder?: string; rel?: string } // path: 폴더 업로드의 상대 경로(없으면 파일 이름). error: 읽지 못한 항목(보내지 않고 실패로 표시)
export interface UploadItem { key: string; name: string; path: string; size: number; status: 'waiting' | 'sending' | 'saved' | 'failed'; message?: string; documentId?: string; existing?: boolean }

export const MAX_FILES_PER_REQUEST = 10;
export const MAX_BYTES_PER_REQUEST = 80 * 1024 * 1024;

export function keyOf(e: UploadEntry): string {
  return `${e.path}:${e.file.size}:${e.file.lastModified}`;
}

/** 순서를 지키며 요청 묶음으로 나눈다. */
export function planBatches(entries: UploadEntry[], maxFiles = MAX_FILES_PER_REQUEST, maxBytes = MAX_BYTES_PER_REQUEST): UploadEntry[][] {
  const out: UploadEntry[][] = [];
  let cur: UploadEntry[] = [];
  let size = 0;
  for (const e of entries) {
    if (e.file.size > maxBytes) { // 큰 파일은 혼자
      if (cur.length) { out.push(cur); cur = []; size = 0; }
      out.push([e]);
      continue;
    }
    if (cur.length >= maxFiles || size + e.file.size > maxBytes) { out.push(cur); cur = []; size = 0; }
    cur.push(e);
    size += e.file.size;
  }
  if (cur.length) out.push(cur);
  return out;
}

export function summarize(items: UploadItem[]) {
  const saved = items.filter((i) => i.status === 'saved').length;
  const failed = items.filter((i) => i.status === 'failed').length;
  return { total: items.length, saved, failed, pending: items.length - saved - failed };
}

/** 폴더를 끌어다 놓은 경우: 하위 폴더까지 읽어 상대 경로를 붙인다(webkitGetAsEntry). */
export async function entriesFromDataTransfer(dt: DataTransfer, skipped?: { n: number }): Promise<UploadEntry[]> {
  const items = Array.from(dt.items || []);
  const roots = items.map((it) => (it as any).webkitGetAsEntry?.()).filter(Boolean);
  if (!roots.length) return Array.from(dt.files || []).map((f) => ({ file: f, path: f.name }));
  const out: UploadEntry[] = [];
  const rules: IgnoreRule[] = []; // 걷는 동안 만난 .gitignore 규칙(그 폴더 아래에만 적용)
  const skip = () => { if (skipped) skipped.n += 1; };
  const walk = async (entry: any, prefix: string): Promise<void> => {
    if (entry.isFile) {
      try {
        const file: File = await new Promise((res, rej) => entry.file(res, rej));
        out.push({ file, path: prefix + entry.name });
      } catch { // 읽을 수 없는 파일 하나 때문에 나머지를 멈추지 않는다
        out.push({ file: new File([], entry.name), path: prefix + entry.name, error: '파일을 읽지 못했어요(권한이나 위치를 확인해 주세요)' });
      }
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      const here = prefix + entry.name + '/';
      const children: any[] = [];
      for (;;) { // readEntries는 한 번에 일부만 준다 → 빈 배열이 나올 때까지
        let batch: any[];
        try { batch = await new Promise((res, rej) => reader.readEntries(res, rej)); } catch {
          out.push({ file: new File([], entry.name), path: here, error: '폴더를 읽지 못했어요(권한을 확인해 주세요)' });
          break;
        }
        if (!batch.length) break;
        children.push(...batch);
      }
      const gi = children.find((c) => c.isFile && c.name === '.gitignore');
      if (gi) { // 이 폴더의 .gitignore를 먼저 읽어 아래 항목에 적용
        try { const f: File = await new Promise((res, rej) => gi.file(res, rej)); rules.push(...parseGitignore(await f.text(), here)); } catch { /* 규칙 없이 진행 */ }
      }
      for (const child of children) {
        // 숨김·빌드 폴더·gitignore 대상은 폴더째 건너뛴다(안을 읽지도 않음 → 큰 폴더도 빠르다). 건너뛴 폴더는 1개로 센다.
        if (skipByName(child.name, child.isDirectory) || ignoredBy(here + child.name, child.isDirectory, rules)) { skip(); continue; }
        await walk(child, here);
      }
    }
  };
  for (const r of roots) {
    const start = out.length;
    await walk(r, '');
    if (r.isDirectory) for (let i = start; i < out.length; i++) asFolderItem(out[i], r.name); // 놓은 것이 폴더면 그 폴더 카드의 항목
  }
  return out;
}

/** 루트 폴더 이름을 떼어 폴더 항목으로 표시한다(path는 루트 포함 그대로 → 결과 목록·같은 이름 구분에 씀). */
function asFolderItem(e: UploadEntry, root: string) {
  e.folder = root;
  e.rel = e.path.startsWith(root + '/') ? e.path.slice(root.length + 1) : e.path;
}

/** <input webkitdirectory>나 여러 파일 선택: webkitRelativePath가 있으면 그것이 상대 경로. */
export function entriesFromFileList(files: FileList | File[]): UploadEntry[] {
  return Array.from(files).map((f) => {
    const rel = (f as any).webkitRelativePath as string | undefined;
    const e: UploadEntry = { file: f, path: rel || f.name };
    if (rel && rel.includes('/')) asFolderItem(e, rel.split('/')[0]); // 폴더 고르기: 루트 폴더 카드 하나로
    return e;
  });
}
