/**
 * FakeApi — 예시 셔터 체험(R11)과 화면 시험용. 실제 서버에 쓰지 않으므로 체험을 끝내면 개인 자료 수·검색·추천이 그대로다(T25).
 * 기획안의 18개 예시: 졸업프로젝트 4, 제주 4, 취업 3, 개발 3, 자료구조 3, 단독 스크린샷 1.
 */
import { ApiError, ApiPort, Json } from './ApiPort';

const EX: [string, string, string[]][] = [
  ['졸업프로젝트', 'r-grad', ['캡스톤 주간 회의록', '졸업작품 API 설계서', '중간 발표 슬라이드', '데모 영상 촬영 계획']],
  ['제주 여행', 'r-jeju', ['제주 항공권 캡처', '렌터카 예약 확인', '성산 일출 맛집 링크', '숙소 체크인 안내']],
  ['취업 준비', 'r-job', ['자기소개서 초안', '프론트엔드 공고 캡처', '면접 질문 메모']],
  ['개발 공부', 'r-dev', ['React 훅 정리', 'Docker 명령어 모음', 'Git 브랜치 전략']],
  ['자료구조', 'r-ds', ['힙 정렬 강의노트', '그래프 탐색 과제', '중간고사 기출']],
];
const SOLO = '전시회 포스터 스크린샷';

export class FakeApi implements Partial<ApiPort> {
  private docs: Json[] = [];
  private rollsList: Json[] = [];
  constructor() {
    let n = 0;
    const now = Date.now();
    for (const [name, id, titles] of EX) {
      this.rollsList.push({ roll_id: id, name, kind: 'topic', reason: `${titles.length}개 예시 자료의 본문에서 ‘${name}’ 주제가 확인됐어요`, tags: [name], count: titles.length, last_captured_at: new Date(now - n * 3.6e6).toISOString(), revision: 1 });
      for (const t of titles) this.docs.push({ document_id: `ex-${++n}`, current_version_id: `exv-${n}`, version_id: `exv-${n}`, title: t, format: 'text', ext: '.md', roll: id, summary: `${t} — 예시 자료예요`, preview: [{ segment_id: `s${n}`, text: `${t} 본문 예시`, label: '블록 1' }], text_status: 'succeeded', ai_status: 'succeeded', last_captured_at: new Date(now - n * 3.6e6).toISOString() });
    }
    this.docs.push({ document_id: 'ex-18', current_version_id: 'exv-18', version_id: 'exv-18', title: SOLO, format: 'text', ext: '.png', roll: 'roll_unsorted', summary: '단독 스크린샷 예시', preview: [{ segment_id: 's18', text: '전시회 포스터', label: '이미지' }], text_status: 'succeeded', ai_status: 'succeeded' });
    this.rollsList.push({ roll_id: 'roll_unsorted', name: '미분류', kind: 'system', reason: '아직 묶이지 않은 예시', tags: [], count: 1, last_captured_at: null, revision: 1 });
  }
  get size() { return this.docs.length; }
  private no(): Promise<never> { return Promise.reject(new ApiError(409, { message: '예시 체험 중에는 쓸 수 없어요 · 체험을 끝내면 내 자료실로 돌아가요' })); }
  rolls(scope: 'recent' | 'all') { const xs = this.rollsList.filter((r) => r.count); return Promise.resolve({ items: scope === 'recent' ? xs.slice(0, 5) : xs, total_rolls: xs.length, total_documents: this.docs.length, more: Math.max(0, xs.length - 5) }); }
  frames(rollId: string) { const r = this.rollsList.find((x) => x.roll_id === rollId); return Promise.resolve({ roll: r, frames: this.docs.filter((d) => d.roll === rollId).map((d) => ({ ...d, membership: { state: 'auto', origin: 'classifier' }, annotations: [], rolls: [{ id: rollId, name: r?.name, state: 'auto' }] })), position: null }); }
  documents() { return Promise.resolve({ items: this.docs.slice(0, 6), total: this.docs.length }); }
  aiStatus() { return Promise.resolve({ status: 'ready', label: '예시', semantic_search: true }); }
  chatgpt() { return Promise.resolve({ connected: false, state: 'disconnected', default_provider: 'local' }); }
  savedRequests() { return Promise.resolve({ items: [] }); }
  document(id: string) { const d = this.docs.find((x) => x.document_id === id); return d ? Promise.resolve({ ...d, versions: [], captures: [], aliases: [], rolls: [], revision: 1, kind: 'file' }) : this.no(); }
  segments(v: string) { const d = this.docs.find((x) => x.current_version_id === v); return Promise.resolve({ version: { format: 'text', coverage: {} }, segments: (d?.preview || []).map((p: Json) => ({ ...p, locator: { kind: 'block', para: 1 } })), annotations: [] }); }
  originalUrl() { return 'data:text/plain,example'; }
  pageUrl() { return 'data:text/plain,example'; }
  capture() { return this.no(); }
  search() { return this.no(); }
  jobs() { return Promise.resolve({ items: [] }); }
  health() { return Promise.resolve({}); }
  recSettings() { return Promise.resolve({ threshold: 50, revision: 1 }); }
  versionCandidates() { return Promise.resolve({ items: [] }); }
  graph() { return Promise.resolve({ nodes: [], edges: [] }); }
}

/** FakeApi에 없는 메서드는 모두 ‘체험 중에는 쓸 수 없어요’로 막는다. */
export function demoApi(): ApiPort {
  const f = new FakeApi() as any;
  return new Proxy(f, { get: (t, k) => (k in t ? t[k] : () => Promise.reject(new ApiError(409, { message: '예시 체험 중에는 쓸 수 없어요' }))) }) as ApiPort;
}
