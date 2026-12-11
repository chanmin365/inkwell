/**
 * 폴더 가져오기에서 "자료가 아닌 파일"을 거른다(업로드 전, 브라우저에서).
 * 실측(12-07): 안드로이드 프로젝트 폴더를 통째로 놓자 build/·.git/ 등 2만 2천 개가 올라가 서버가 감당하지 못했다.
 * 그래서 세 가지를 뺀다.
 *  1) 숨김 파일·폴더(이름이 '.'으로 시작: .git, .gradle, .idea, .env, .DS_Store …)
 *  2) 흔한 빌드·의존성 폴더(build, node_modules, dist …) — 다시 만들 수 있는 산출물이라 자료가 아니다
 *  3) 폴더 안 .gitignore 규칙(프로젝트가 스스로 "버전 관리에서 뺀다"고 적은 파일 — 비밀 키 파일 *.env 등도 여기서 빠진다)
 * 사용처: entriesFromDataTransfer(끌어다 놓기, 걷는 중에 폴더째 건너뜀), filterEntries(폴더 고르기 결과).
 */
import type { UploadEntry } from './uploader';

export const SKIP_DIRS = new Set(['build', 'node_modules', 'dist', 'out', 'target', '__pycache__', 'venv', 'Pods', 'DerivedData', 'bower_components']);

/** 이름만 보고 건너뛸 항목인가. isDir: 폴더 여부(빌드 폴더 이름은 폴더일 때만 뺀다). */
export function skipByName(name: string, isDir: boolean): boolean {
  // build-xcode, cmake-build-debug, CMakeFiles처럼 이름이 조금 다른 빌드 폴더도 뺀다(실측: opencv-test/build-xcode)
  return name.startsWith('.') || (isDir && (SKIP_DIRS.has(name) || /^build[-_]|^cmake-build|^CMakeFiles$/i.test(name)));
}

/** gitignore 규칙 하나. base: 그 .gitignore가 있는 폴더의 상대 경로(끝에 '/'). */
export interface IgnoreRule { re: RegExp; dirOnly: boolean; negate: boolean }

function globToRe(glob: string): string {
  let out = '';
  for (let i = 0; i < glob.length; i++) {
    const c = glob[i];
    if (c === '*') {
      if (glob[i + 1] === '*') { // '**'
        if (glob[i + 2] === '/') { out += '(?:.*/)?'; i += 2; } else { out += '.*'; i += 1; }
      } else out += '[^/]*';
    } else if (c === '?') out += '[^/]';
    else if (c === '\\' && i + 1 < glob.length) { out += glob[++i].replace(/[.*+?^${}()|[\]\\/]/g, '\\$&'); }
    else out += c.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&');
  }
  return out;
}

/** .gitignore 본문을 규칙 목록으로. 지원: 주석, !부정, 끝 '/'(폴더만), 앞 '/'·중간 '/'(기준 폴더에 고정), *, **, ?. 문자 집합 [..]은 단순화해 그대로 둔다. */
export function parseGitignore(text: string, base: string): IgnoreRule[] {
  const esc = base.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&');
  const rules: IgnoreRule[] = [];
  for (let raw of text.split(/\r?\n/)) {
    raw = raw.replace(/(?<!\\)\s+$/, '');
    if (!raw || raw.startsWith('#')) continue;
    let negate = false;
    if (raw.startsWith('!')) { negate = true; raw = raw.slice(1); }
    let dirOnly = false;
    if (raw.endsWith('/')) { dirOnly = true; raw = raw.slice(0, -1); }
    if (!raw) continue;
    const anchored = raw.includes('/');
    if (raw.startsWith('/')) raw = raw.slice(1);
    const body = globToRe(raw);
    rules.push({ re: new RegExp('^' + esc + (anchored ? '' : '(?:.*/)?') + body + '$'), dirOnly, negate });
  }
  return rules;
}

/** 경로(또는 그 상위 폴더 중 하나)가 규칙에 걸리면 true. 마지막에 맞은 규칙이 이긴다(gitignore와 같음). */
export function ignoredBy(path: string, isDir: boolean, rules: IgnoreRule[]): boolean {
  if (!rules.length) return false;
  const parts = path.split('/').filter(Boolean);
  for (let i = 1; i <= parts.length; i++) {
    const p = parts.slice(0, i).join('/');
    const dir = i < parts.length || isDir;
    let hit = false;
    for (const r of rules) if ((!r.dirOnly || dir) && r.re.test(p)) hit = !r.negate;
    if (hit) return true; // 상위 폴더가 빠지면 그 안도 모두 빠진다
  }
  return false;
}

/** 폴더 고르기(webkitdirectory) 결과처럼 이미 다 모인 목록을 거른다. 반환: 남길 항목과 뺀 개수. */
export async function filterEntries(entries: UploadEntry[]): Promise<{ kept: UploadEntry[]; excluded: number }> {
  const rules: IgnoreRule[] = [];
  for (const e of entries) {
    const name = e.path.split('/').pop() || '';
    if (name === '.gitignore' && !e.error) {
      try { rules.push(...parseGitignore(await e.file.text(), e.path.slice(0, -name.length))); } catch { /* 못 읽으면 규칙 없이 */ }
    }
  }
  const kept = entries.filter((e) => {
    const parts = e.path.split('/');
    if (parts.some((p, i) => skipByName(p, i < parts.length - 1))) return false;
    return !ignoredBy(e.path, false, rules);
  });
  return { kept, excluded: entries.length - kept.length };
}
