/**
 * ApiPort — 화면 컴포넌트는 fetch를 직접 부르지 않고 이 인터페이스만 쓴다(설계서 원칙 11, §8.2).
 * 실제 구현은 HttpApi(같은 출처 /api/v1), 시험·예시 체험용은 FakeApi.
 */
export type Json = any; // 서버 응답(SRS §4 계약)은 서버가 판정한 값을 그대로 그린다

export interface Locator { kind: string; page?: number; rect?: number[]; slide?: number; para?: number; heading?: string[]; sheet?: string; range?: string; line_start?: number; line_end?: number; t_start?: number; t_end?: number; name?: string }
export interface Evidence { segment_id?: string; version_id: string; quote: string; locator: Locator; label: string }

export interface ApiPort {
  capture(clientRequestId: string, files: File[], items: Json[], keys?: string[], documentId?: string, paths?: string[]): Promise<Json>;
  reanalyze(documentId: string, what: 'summary' | 'classify' | 'category'): Promise<Json>;
  reclassifyAll(): Promise<Json>;
  jobs(status?: string): Promise<Json>;
  retryJob(id: string): Promise<Json>;
  documents(scope: 'active' | 'trash', cursor?: string): Promise<Json>;
  document(id: string, boost?: boolean): Promise<Json>;
  patchDocument(id: string, body: Json): Promise<Json>;
  trash(id: string): Promise<Json>;
  restore(id: string): Promise<Json>;
  purge(id: string): Promise<Json>;
  emptyTrash(): Promise<Json>;
  // 폴더 카드(폴더 하나 = 자료 한 건). 안의 파일은 낱개 자료가 아니라 폴더 항목
  trashRoll(rollId: string): Promise<Json>;
  untrashRoll(rollId: string, documentIds: string[]): Promise<Json>;
  createFolder(clientRequestId: string, name: string): Promise<Json>;
  addFolderFiles(folderId: string, files: File[], paths: string[], lastModified: string[]): Promise<Json>;
  folderEntries(folderId: string, dir?: string, q?: string): Promise<Json>;
  folderFileUrl(folderId: string, path: string, download?: boolean): string;
  mergeCandidates(): Promise<Json>;
  mergeFolder(root: string, requestIds: string[]): Promise<Json>;
  unfoldFolder(folderId: string): Promise<Json>;
  setCardPosition(id: string, x: number, y: number): Promise<Json>;
  segments(versionId: string): Promise<Json>;
  originalUrl(versionId: string, download?: boolean): string;
  pageUrl(versionId: string, page: number): string;
  override(versionId: string, segmentId: string, value: string, expectedRevision?: number | null): Promise<Json>;
  annotate(versionId: string, body: string, segmentId?: string): Promise<Json>;
  editAnnotation(id: string, body: string, expectedRevision: number): Promise<Json>;
  addAlias(documentId: string, term: string): Promise<Json>;
  deleteAlias(id: string): Promise<Json>;
  search(query: string, filters?: Json[] | null, cursor?: string): Promise<Json>;
  answer(query: string): Promise<Json>;
  createQueryInput(file: File | null, text?: string): Promise<Json>;
  searchQueryInput(id: string): Promise<Json>;
  closeQueryInput(id: string): Promise<Json>;
  promoteQueryInput(id: string, key: string): Promise<Json>;
  versionCandidates(documentIds?: string[]): Promise<Json>;
  versionCandidate(id: string): Promise<Json>; // 후보 한 건 + 변경점(compare.changes·unverified)
  decideCandidate(id: string, decision: string, expectedOldVersionId?: string, token?: string): Promise<Json>; // accept_keep·accept_trash_old·separate·defer
  addRevision(documentId: string, file: File): Promise<Json>; // 자료 상세 ‘수정본 추가’: 새 자료로 보관 + 이 문서와의 수정본 후보
  trashVersion(versionId: string): Promise<Json>; // 이 버전만 휴지통(문서는 그대로)
  detach(versionId: string): Promise<Json>;
  compare(left: string, right: string): Promise<Json>;
  graph(params: Record<string, string | undefined>): Promise<Json>;
  relation(id: string): Promise<Json>;
  reviewRelation(id: string, action: string): Promise<Json>;
  rolls(scope: 'recent' | 'all' | 'targets'): Promise<Json>;
  frames(rollId: string, documentId?: string): Promise<Json>;
  renameRoll(id: string, name: string, expectedRevision: number): Promise<Json>;
  setMember(rollId: string, documentId: string, state: 'confirmed' | 'excluded'): Promise<Json>;
  createRoll(name: string): Promise<Json>;
  // 직접 정리: 지금 위치(통·폴더)에서 빼서 옮기기(move) 또는 그대로 두고 추가로 담기(add). 되돌리기는 받은 undo를 그대로 보낸다
  places(documentId: string): Promise<Json>;
  folders(): Promise<Json>; // 담을 수 있는 폴더 카드 목록
  place(documentId: string, to: { kind: 'roll' | 'folder'; id: string }, from: { kind: 'roll' | 'folder'; id: string } | null, mode: 'move' | 'add'): Promise<Json>;
  undoPlace(documentId: string, undo: string): Promise<Json>;
  sameTopic(rollId: string, otherRollId: string): Promise<Json>; // 두 통을 같은 주제 색으로(파일 구성은 그대로)
  analyzePosting(key: string, text: string, requirements?: Json, scope?: string[], provider?: AiProvider): Promise<Json>;
  postingFromUrl(key: string, url: string, scope?: string[], provider?: AiProvider): Promise<Json>;
  postingFromFile(key: string, file: File, scope?: string[], provider?: AiProvider): Promise<Json>;
  retryPosting(id: string, provider?: AiProvider): Promise<Json>;
  attachPosting(id: string, file: File): Promise<Json>;
  postingAssetUrl(id: string, assetId: string): string;
  setPostingScope(id: string, scope: string[]): Promise<Json>;
  posting(id: string, cursor?: string, roleFocus?: string): Promise<Json>;
  editPosting(id: string, requirements: Json): Promise<Json>;
  closePosting(id: string): Promise<Json>;
  savePosting(id: string, key: string): Promise<Json>;
  // 내 프로젝트에 맞는 공고(R15)
  jobProjects(): Promise<Json>;
  jobAuto(): Promise<Json>;
  saveJobAuto(body: Json): Promise<Json>;
  runJobAuto(): Promise<Json>;
  jobRecs(rollId: string, showHidden?: boolean): Promise<Json>;
  saveJobProfile(rollId: string, body: Json): Promise<Json>;
  runJobRecs(rollId: string): Promise<Json>;
  retryJobRun(runId: string): Promise<Json>;
  jobPosting(postingId: string): Promise<Json>;
  markJob(rollId: string, postingId: string, mark: 'none' | 'saved' | 'hidden'): Promise<Json>;
  setWork24Key(key: string | null): Promise<Json>;
  recSettings(): Promise<Json>;
  setThreshold(t: number): Promise<Json>;
  portfolioEvidence(versionId: string, body: Json): Promise<Json>;
  startRun(body: Json): Promise<Json>;
  run(id: string): Promise<Json>;
  resolveRun(id: string, choice: string, value?: string): Promise<Json>;
  cancelRun(id: string): Promise<Json>;
  undoRun(id: string): Promise<Json>;
  retryRun(id: string, provider?: AiProvider): Promise<Json>;
  linkRevision(originalId: string, revisionId: string): Promise<Json>;
  categoryConversion(): Promise<Json>;
  prepareConversion(): Promise<Json>;
  applyConversion(signature?: string): Promise<Json>; // 이미 올린 자료를 수정본 후보로 잇기(재업로드 없음)
  savedRequests(): Promise<Json>;
  saveRequest(runId: string, name: string): Promise<Json>;
  updateSavedRequest(id: string, body: Json): Promise<Json>;
  deleteSavedRequest(id: string): Promise<Json>;
  health(): Promise<Json>;
  aiStatus(): Promise<Json>;
  aiPause(): Promise<Json>;
  aiResume(): Promise<Json>;
  // ChatGPT 구독 연동(Sign in with ChatGPT). 토큰은 서버에만 있고 화면 응답에는 상태만 온다
  chatgpt(): Promise<Json>;
  chatgptConnect(origin: string): Promise<Json>;
  chatgptModels(): Promise<Json>;
  chatgptSetModel(model: string): Promise<Json>;
  chatgptDisconnect(): Promise<Json>;
  setAiProvider(provider: AiProvider): Promise<Json>;
  setAiMode(mode: AiProvider, confirm: boolean): Promise<Json>;
  requeueSwitched(): Promise<Json>;
  aiRetryNow(): Promise<Json>;
}

export type AiProvider = 'local' | 'chatgpt';

export class ApiError extends Error {
  constructor(public status: number, public body: Json) {
    super(body?.message || `HTTP ${status}`);
  }
}

export function newKey(): string {
  // 멱등키: 명시적 클릭 하나 = 키 하나(더블클릭·재전송은 같은 키)
  const c: any = (globalThis as any).crypto;
  return c?.randomUUID ? c.randomUUID() : `k-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}
