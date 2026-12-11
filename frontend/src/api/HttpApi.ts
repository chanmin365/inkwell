/** HttpApi — ApiPort의 실제 구현. 같은 출처 /api/v1만 부르고, 상태 변경에는 CSRF 헤더를 붙인다. */
import { AiProvider, ApiError, ApiPort, Json } from './ApiPort';

const BASE = '/api/v1';

async function call(method: string, path: string, body?: Json, form?: FormData): Promise<Json> {
  const headers: Record<string, string> = { 'X-Inkwell-CSRF': '1' };
  let payload: BodyInit | undefined;
  if (form) payload = form;
  else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  const r = await fetch(BASE + path, { method, headers, body: payload, credentials: 'same-origin' });
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') ? await r.json() : await r.text();
  if (!r.ok && r.status !== 207) throw new ApiError(r.status, data);
  return data;
}

const qs = (p: Record<string, string | undefined>) => {
  const s = Object.entries(p).filter(([, v]) => v !== undefined && v !== '').map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v as string)}`).join('&');
  return s ? `?${s}` : '';
};

export class HttpApi implements ApiPort {
  capture(clientRequestId: string, files: File[], items: Json[], keys?: string[], documentId?: string, paths?: string[]) {
    if (!files.length) return call('POST', '/captures', { client_request_id: clientRequestId, items });
    const f = new FormData();
    const ks = keys || files.map((x, i) => `${i}:${x.name}:${x.size}`);
    f.append('meta', JSON.stringify({ client_request_id: clientRequestId, keys: ks, paths: paths || [], items: [...items, ...(documentId ? ks.map((k) => ({ key: k, document_id: documentId })) : [])] }));
    files.forEach((x) => f.append('files', x, x.name));
    return call('POST', '/captures', undefined, f);
  }
  jobs(status?: string) { return call('GET', '/jobs' + qs({ status })); }
  retryJob(id: string) { return call('POST', `/jobs/${id}/retry`, {}); }
  documents(scope: 'active' | 'trash', cursor?: string) { return call('GET', '/documents' + qs({ scope, cursor })); }
  document(id: string, boost = false) { return call('GET', `/documents/${id}` + (boost ? '?boost=1' : '')); }
  reanalyze(documentId: string, what: 'summary' | 'classify' | 'category') { return call('POST', `/documents/${documentId}/reanalyze`, { what }); }
  reclassifyAll() { return call('POST', '/rolls/reclassify', {}); }
  patchDocument(id: string, body: Json) { return call('PATCH', `/documents/${id}`, body); }
  trash(id: string) { return call('DELETE', `/documents/${id}`, {}); }
  restore(id: string) { return call('POST', `/documents/${id}/restore`, {}); }
  purge(id: string) { return call('POST', `/documents/${id}/purge`, { confirm: true }); }
  trashRoll(rollId: string) { return call('POST', `/rolls/${rollId}/trash`, {}); }
  untrashRoll(rollId: string, documentIds: string[]) { return call('POST', `/rolls/${rollId}/untrash`, { document_ids: documentIds }); }
  createFolder(clientRequestId: string, name: string) { return call('POST', '/folders', { client_request_id: clientRequestId, name }); }
  addFolderFiles(folderId: string, files: File[], paths: string[], lastModified: string[]) {
    const f = new FormData();
    f.append('meta', JSON.stringify({ paths, last_modified: lastModified }));
    files.forEach((x) => f.append('files', x, x.name));
    return call('POST', `/folders/${folderId}/files`, undefined, f);
  }
  folderEntries(folderId: string, dir = '', q = '') { return call('GET', `/folders/${folderId}/entries` + qs({ dir: dir || undefined, q: q || undefined })); }
  folderFileUrl(folderId: string, path: string, download = false) { return `${BASE}/folders/${folderId}/file?path=${encodeURIComponent(path)}${download ? '&download=1' : ''}`; }
  mergeCandidates() { return call('GET', '/folders/merge-candidates'); }
  mergeFolder(root: string, requestIds: string[]) { return call('POST', '/folders/merge', { root, request_ids: requestIds, confirm: true }); }
  unfoldFolder(folderId: string) { return call('POST', `/folders/${folderId}/unfold`, { confirm: true }); }
  emptyTrash() { return call('POST', '/trash/empty', { confirm: true }); }
  setCardPosition(id: string, x: number, y: number) { return call('PUT', `/documents/${id}/card-position`, { x, y }); }
  segments(versionId: string) { return call('GET', `/versions/${versionId}/segments`); }
  originalUrl(versionId: string, download = false) { return `${BASE}/versions/${versionId}/original${download ? '?download=1' : ''}`; }
  pageUrl(versionId: string, page: number) { return `${BASE}/versions/${versionId}/pages/${page}`; }
  override(versionId: string, segmentId: string, value: string, expectedRevision?: number | null) { return call('POST', `/versions/${versionId}/overrides`, { segment_id: segmentId, value, expected_revision: expectedRevision ?? null }); }
  annotate(versionId: string, body: string, segmentId?: string) { return call('POST', '/annotations', { version_id: versionId, body, segment_id: segmentId }); }
  editAnnotation(id: string, body: string, expectedRevision: number) { return call('PATCH', `/annotations/${id}`, { body, expected_revision: expectedRevision }); }
  addAlias(documentId: string, term: string) { return call('POST', `/documents/${documentId}/aliases`, { term }); }
  deleteAlias(id: string) { return call('DELETE', `/aliases/${id}`, {}); }
  search(query: string, filters?: Json[] | null, cursor?: string) { return call('POST', '/search', { query, filters: filters ?? undefined, cursor }); }
  answer(query: string) { return call('POST', '/answers', { query }); }
  createQueryInput(file: File | null, text?: string) {
    if (!file) return call('POST', '/query-inputs', { kind: 'table', text });
    const f = new FormData();
    f.append('file', file, file.name || 'capture.png');
    return call('POST', '/query-inputs', undefined, f);
  }
  searchQueryInput(id: string) { return call('POST', '/search', { query_input_id: id }); }
  closeQueryInput(id: string) { return call('DELETE', `/query-inputs/${id}`, {}); }
  promoteQueryInput(id: string, key: string) { return call('POST', `/query-inputs/${id}/save`, { promote_key: key }); }
  versionCandidates(documentIds?: string[]) { return call('GET', '/version-candidates' + qs({ document_ids: documentIds?.join(',') })); }
  versionCandidate(id: string) { return call('GET', `/version-candidates/${id}`); }
  decideCandidate(id: string, decision: string, expectedOldVersionId?: string, token?: string) { return call('POST', `/version-candidates/${id}/decision`, { decision, expected_old_version_id: expectedOldVersionId, token }); }
  addRevision(documentId: string, file: File) {
    const f = new FormData();
    const key = `rev:${file.name}:${file.size}:${file.lastModified}`;
    f.append('meta', JSON.stringify({ client_request_id: `rev-${documentId}-${key}`, keys: [key], items: [{ key, revision_of: documentId }] }));
    f.append('files', file, file.name);
    return call('POST', '/captures', undefined, f);
  }
  trashVersion(versionId: string) { return call('POST', `/versions/${versionId}/trash`, {}); }
  detach(versionId: string) { return call('POST', `/versions/${versionId}/detach`, {}); }
  compare(left: string, right: string) { return call('POST', '/compare', { left_version_id: left, right_version_id: right }); }
  graph(params: Record<string, string | undefined>) { return call('GET', '/graph' + qs(params)); }
  relation(id: string) { return call('GET', `/relations/${id}`); }
  reviewRelation(id: string, action: string) { return call('PATCH', `/relations/${id}`, { action }); }
  rolls(scope: 'recent' | 'all' | 'targets') { return call('GET', '/rolls' + qs({ scope })); }
  frames(rollId: string, documentId?: string) { return call('GET', `/rolls/${rollId}/frames` + qs({ document_id: documentId })); }
  renameRoll(id: string, name: string, expectedRevision: number) { return call('PATCH', `/rolls/${id}`, { name, expected_revision: expectedRevision }); }
  setMember(rollId: string, documentId: string, state: 'confirmed' | 'excluded') { return call('PUT', `/rolls/${rollId}/members/${documentId}`, { state }); }
  createRoll(name: string) { return call('POST', '/rolls', { name }); }
  folders() { return call('GET', '/folders'); }
  places(documentId: string) { return call('GET', `/documents/${documentId}/places`); }
  place(documentId: string, to: Json, from: Json | null, mode: 'move' | 'add') { return call('POST', `/documents/${documentId}/place`, { to, from, mode }); }
  undoPlace(documentId: string, undo: string) { return call('POST', `/documents/${documentId}/place/undo`, { undo }); }
  sameTopic(rollId: string, otherRollId: string) { return call('POST', `/rolls/${rollId}/same-topic`, { roll_id: otherRollId }); }
  analyzePosting(key: string, text: string, requirements?: Json, scope?: string[], provider?: AiProvider) { return call('POST', '/posting-matches', { request_key: key, text, requirements, scope, provider }); }
  postingFromUrl(key: string, url: string, scope?: string[], provider?: AiProvider) { return call('POST', '/posting-matches', { request_key: key, url, scope, provider }); }
  retryPosting(id: string, provider?: AiProvider) { return call('POST', `/posting-matches/${id}/retry`, { provider }); }
  postingFromFile(key: string, file: File, scope?: string[], provider?: AiProvider) {
    const f = new FormData(); f.append('request_key', key); f.append('scope', JSON.stringify(scope || [])); if (provider) f.append('provider', provider); f.append('file', file, file.name);
    return call('POST', '/posting-matches/upload', undefined, f);
  }
  attachPosting(id: string, file: File) { const f = new FormData(); f.append('file', file, file.name); return call('POST', `/posting-matches/${id}/attach`, undefined, f); }
  postingAssetUrl(id: string, assetId: string) { return `${BASE}/posting-matches/${id}/assets/${assetId}`; }
  setPostingScope(id: string, scope: string[]) { return call('PUT', `/posting-matches/${id}/scope`, { scope }); }
  posting(id: string, cursor?: string, roleFocus?: string) { return call('GET', `/posting-matches/${id}` + qs({ cursor, role_focus: roleFocus })); }
  editPosting(id: string, requirements: Json) { return call('PATCH', `/posting-matches/${id}`, { requirements }); }
  closePosting(id: string) { return call('DELETE', `/posting-matches/${id}`, {}); }
  savePosting(id: string, key: string) { return call('POST', `/posting-matches/${id}/save`, { request_key: key }); }
  jobProjects() { return call('GET', '/job-recs/projects'); }
  jobAuto() { return call('GET', '/job-recs/auto'); }
  saveJobAuto(body: Json) { return call('PUT', '/job-recs/auto', body); }
  runJobAuto() { return call('POST', '/job-recs/auto/run', {}); }
  jobRecs(rollId: string, showHidden?: boolean) { return call('GET', `/job-recs/${encodeURIComponent(rollId)}` + qs({ hidden: showHidden ? '1' : undefined })); }
  saveJobProfile(rollId: string, body: Json) { return call('PUT', `/job-recs/${encodeURIComponent(rollId)}`, body); }
  runJobRecs(rollId: string) { return call('POST', `/job-recs/${encodeURIComponent(rollId)}/run`, {}); }
  retryJobRun(runId: string) { return call('POST', `/job-recs/runs/${runId}/retry`, {}); }
  jobPosting(postingId: string) { return call('GET', `/job-recs/postings/${postingId}`); }
  markJob(rollId: string, postingId: string, mark: 'none' | 'saved' | 'hidden') { return call('POST', `/job-recs/${encodeURIComponent(rollId)}/postings/${postingId}/mark`, { mark }); }
  setWork24Key(key: string | null) { return call('PUT', '/job-recs/work24-key', { key }); }
  recSettings() { return call('GET', '/settings/recommendations'); }
  setThreshold(t: number) { return call('PATCH', '/settings/recommendations', { threshold: t }); }
  portfolioEvidence(versionId: string, body: Json) { return call('PUT', `/versions/${versionId}/portfolio-evidence`, body); }
  startRun(body: Json) { return call('POST', '/request-runs', body); }
  run(id: string) { return call('GET', `/request-runs/${id}`); }
  resolveRun(id: string, choice: string, value?: string) { return call('POST', `/request-runs/${id}/resolve`, { choice, value }); }
  cancelRun(id: string) { return call('POST', `/request-runs/${id}/cancel`, {}); }
  undoRun(id: string) { return call('POST', `/request-runs/${id}/undo`, {}); }
  categoryConversion() { return call('GET', '/categories/conversion'); }
  prepareConversion() { return call('POST', '/categories/conversion/prepare', {}); }
  applyConversion(signature?: string) { return call('POST', '/categories/conversion/apply', { signature }); }
  linkRevision(originalId: string, revisionId: string) { return call('POST', `/documents/${originalId}/revision-link`, { document_id: revisionId }); }
  retryRun(id: string, provider?: AiProvider) { return call('POST', `/request-runs/${id}/retry`, { provider }); }
  savedRequests() { return call('GET', '/saved-requests'); }
  saveRequest(runId: string, name: string) { return call('POST', '/saved-requests', { run_id: runId, name }); }
  updateSavedRequest(id: string, body: Json) { return call('PATCH', `/saved-requests/${id}`, body); }
  deleteSavedRequest(id: string) { return call('DELETE', `/saved-requests/${id}`, {}); }
  health() { return call('GET', '/health'); }
  aiStatus() { return call('GET', '/ai/status'); }
  aiPause() { return call('POST', '/ai/pause', {}); }
  aiResume() { return call('POST', '/ai/resume', {}); }
  chatgpt() { return call('GET', '/chatgpt'); }
  chatgptConnect(origin: string) { return call('POST', '/chatgpt/connect', { origin }); }
  chatgptModels() { return call('GET', '/chatgpt/models'); }
  chatgptSetModel(model: string) { return call('PUT', '/chatgpt/model', { model }); }
  chatgptDisconnect() { return call('POST', '/chatgpt/disconnect', {}); }
  setAiProvider(provider: AiProvider) { return call('PUT', '/ai/provider', { provider }); }
  setAiMode(mode: AiProvider, confirm: boolean) { return call('PUT', '/ai/mode', { mode, confirm }); }
  requeueSwitched() { return call('POST', '/ai/switched/requeue', {}); }
  aiRetryNow() { return call('POST', '/ai/retry-now', {}); }
}
