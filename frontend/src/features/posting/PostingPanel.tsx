/**
 * 공고 맞춤(R12): 결과(추천·점수)를 먼저, 요건 근거·미확인 기술·확인 후보는 펼쳐 보기로.
 * 기준점·추천 판정은 모두 서버 값. 결과를 누르면 선택한 소속 통(없으면 선반 순서상 첫 통)의 그 컷으로 간다.
 */
import React, { useEffect, useState } from 'react';
import { Json, newKey } from '../../api/ApiPort';
import { useLoad, useUi } from '../../app/context';
import { ErrorLine, Loc } from '../../ui/parts';
import { RequestCard } from '../requests/RequestCard';
import { AI_LABEL, AiFailure, useAiPick } from '../ai/ChatGpt';
import { ProjectJobs } from './ProjectJobs';

const frac = (s: string) => { const [a, b] = String(s).split('/'); return Number(a) / (b ? Number(b) : 1); };

export function PickRow({ p, threshold }: { p: Json; threshold?: number }) {
  const { openRoll, push, api, toast, refresh } = useUi();
  const [note, setNote] = useState('');
  const [ask, setAsk] = useState(false);
  // 폴더 안 파일(낱개 자료 아님)은 그 폴더 카드의 원래 경로로 연다
  const open = () => (p.entry ? push({ t: 'detail', documentId: p.entry.folder_id, path: p.entry.path })
    : p.roll_ids?.[0] ? openRoll(p.roll_ids[0], p.document_id) : push({ t: 'detail', documentId: p.document_id, versionId: p.version_id }));
  const EvLoc = ({ ev }: { ev: Json }) => (ev?.entry ? <button className="locb" title={ev.quote} onClick={(e) => { e.stopPropagation(); push({ t: 'detail', documentId: ev.entry.folder_id, path: ev.entry.path }); }}>{ev.label || '원문'}</button> : <Loc ev={ev} />);
  return (
    <div className="hit">
      <div className="score" style={{ width: 70 }}>{p.score_display}</div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div className="row">
          <button className="nm2" onClick={open} data-testid="pick-open">{p.entry ? `📁 ${p.entry.location}` : p.title}</button>
          {p.recommended && <span className="tag dark">추천</span>}
          {p.needs_reanalysis && <span className="tag dash">재분석 필요</span>}
          <span className="small muted">기술 {frac(p.skill).toFixed(1)}{p.no_skill_axis ? '(기술 요건 없음)' : ''} + 역할 {p.role}{p.no_role_axis ? '(역할 미기재)' : ''}</span>
        </div>
        {p.line && <div className="small" data-testid="pick-line">{p.line}</div>}
        <details style={{ marginTop: 4 }}><summary>근거 보기</summary>
          <div className="col small">
            <div>자격 · {p.ownership === 'own' ? '내 작업' : p.ownership === 'review' ? '확인 후보' : '참고 자료'} — {p.ownership_reason} {p.ownership_evidence && <EvLoc ev={p.ownership_evidence} />}</div>
            {(p.matched_required || []).map((m: Json) => <div key={m.label}>필수 {m.label} {m.evidence && <EvLoc ev={m.evidence} />} {m.evidence?.quote && <span className="ev">{m.evidence.quote.slice(0, 80)}</span>}</div>)}
            {(p.matched_preferred || []).map((m: Json) => <div key={m.label}>우대 {m.label} {m.evidence && <EvLoc ev={m.evidence} />} {m.evidence?.quote && <span className="ev">{m.evidence.quote.slice(0, 80)}</span>}</div>)}
            {p.matched_role && <div>역할 {p.matched_role} {p.role_evidence && <EvLoc ev={p.role_evidence} />}</div>}
          </div>
        </details>
        {p.ownership === 'review' && p.entry && <div className="small muted">폴더 안 파일은 참여 확인을 붙일 수 없어 확인 후보로 둬요 · 파일을 열어 직접 확인해 주세요</div>}
        {p.ownership === 'review' && !p.entry && (
          <div style={{ marginTop: 6 }}>
            {!ask ? <button className="lnk small" onClick={() => setAsk(true)}>내 참여 확인하기</button> : (
              <div className="row">
                <input className="inp" style={{ flex: 1 }} placeholder="내가 맡은 부분(예: React 화면은 내가 만들었다)" value={note} onChange={(e) => setNote(e.target.value)} />
                <button className="btn sm pri" disabled={!note.trim()} onClick={async () => { await api.portfolioEvidence(p.version_id, { confirmed: true, note }); toast('이 버전만 다시 판정했어요'); refresh(); setAsk(false); }}>확인</button>
              </div>
            )}
          </div>
        )}
        {p.ownership === 'own' && p.by_user && <button className="lnk small" onClick={async () => { await api.portfolioEvidence(p.version_id, { revoke: true }); toast('참여 확인을 철회했어요'); refresh(); }}>참여 확인 철회</button>}
      </div>
    </div>
  );
}

export function PostingResult({ res }: { res: Json }) {
  const rec = (res.picks || []).filter((p: Json) => p.recommended);
  const rest = (res.picks || []).filter((p: Json) => !p.recommended);
  return (
    <div className="col">
      {rec.map((p: Json) => <PickRow key={p.document_id} p={p} threshold={res.threshold} />)}
      {!rec.length && <div className="empty">기준점 {res.threshold}을 넘은 내 작업 자료가 없어요{res.axes?.no_skill_axis ? ' · 기술 요건이 없어 최대 20점이에요' : ''}</div>}
      {rest.length > 0 && <details><summary>일반 결과 {rest.length}개</summary>{rest.map((p: Json) => <PickRow key={p.document_id} p={p} />)}</details>}
      {res.review_candidates?.length > 0 && <details><summary>확인 후보 {res.review_candidates.length}개 · 참여 주체를 확인할 수 없어 추천 수에서 빠져요</summary>{res.review_candidates.map((p: Json) => <PickRow key={p.document_id} p={p} />)}</details>}
      {res.missing_skills?.length > 0 && (
        <details><summary>미확인 기술 {res.missing_skills.length}개</summary>
          {res.missing_skills.map((m: Json) => <div key={m.label} className="small">{m.kind === 'required' ? '필수' : '우대'} {m.label} — {m.note}</div>)}
        </details>
      )}
    </div>
  );
}

const STAGE_KO: Record<string, string> = { fetching: '공고를 가져오는 중', fetch_failed: '본문을 가져오지 못했어요', processing: '요건을 분석하는 중', partial: '요건 분석 완료 · 내 자료 일부 미평가', complete: '요건 분석 완료', needs_input: '요건 필요', failed: '분석 실패' };

/** 실행 전 안내: 입력 유형·실행 방식·고른 폴더에 따라 실제로 인터넷을 쓰는 단계와 OpenAI로 가는 텍스트를 그대로 적는다(posting/intake·application의 실제 경로와 같게). */
export function TransferNote({ mode, provider, appMode, folders }: { mode: 'url' | 'text' | 'file'; provider: string; appMode: string; folders: number }) {
  const cloud = provider === 'chatgpt';
  const sent: string[] = [];
  if (cloud) sent.push(mode === 'url' ? '공고 페이지에서 읽은 본문·이미지 글자(OCR 결과) 텍스트' : mode === 'file' ? '첨부한 이미지·PDF에서 읽은 글자(OCR 결과) 텍스트' : '붙여 넣은 공고 본문');
  if (folders && appMode === 'chatgpt') sent.push(`고른 폴더 ${folders}개 안 이력서·포트폴리오 후보 파일 중 아직 분석하지 않은 파일의 이름과 추출 텍스트`);
  return (
    <div className="small" data-testid="posting-transfer-note" style={{ lineHeight: 1.6 }}>
      <div>· 인터넷: {mode === 'url' ? '공고 페이지·이미지를 이 맥(Docker)이 받아 와요' : '공고를 가져오는 데는 쓰지 않아요'}{cloud || (folders && appMode === 'chatgpt') ? ' · 요건 분석에 ChatGPT를 써요' : ''}</div>
      <div data-testid="posting-transfer-sent">· OpenAI로 보내는 것: {sent.length ? sent.join(' + ') : '없음(요건 추출·후보 분석 모두 이 맥의 로컬 AI)'}</div>
      <div>· 이 맥에서: {[mode !== 'text' && '글자 읽기(OCR)', !cloud && '요건 추출', folders && appMode !== 'chatgpt' && '폴더 후보 분석', '내 자료 검색', '점수 계산(기술 80+역할 20)', '원문 근거 연결'].filter(Boolean).join('·')}. 공고와 이미지 사본은 1시간 뒤 또는 닫으면 지워져요(‘자료실에도 저장’을 누르면 보관).</div>
    </div>
  );
}

/** 공고 맞춤: ‘링크로 분석’(공고 하나를 직접 넣어 내 자료 찾기)과 ‘내 프로젝트에 맞는 공고’(프로젝트로 공고 찾기). */
export function PostingPanel() {
  const [tab, setTab] = useState<'link' | 'project'>('link');
  return (
    <div>
      <div className="wrap" style={{ paddingBottom: 0 }}>
        <div className="row" role="tablist" aria-label="공고 맞춤 방식">
          {([['link', '링크로 분석'], ['project', '내 프로젝트에 맞는 공고']] as const).map(([k, l]) => (
            <button key={k} role="tab" aria-selected={tab === k} className={`btn${tab === k ? ' pri' : ''}`} onClick={() => setTab(k)} data-testid={`posting-tab-${k}`}>{l}</button>
          ))}
        </div>
      </div>
      {tab === 'link' ? <LinkPosting /> : <ProjectJobs />}
    </div>
  );
}

function LinkPosting() {
  const ui = useUi();
  const { api, postingId, setPostingId, setHighlightRolls, toast } = ui;
  const [mode, setMode] = useState<'url' | 'text' | 'file'>('url');
  const [url, setUrl] = useState('');
  const [text, setText] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [provider, aiPick, appMode] = useAiPick('공고');  // 이번 분석의 방식(시작할 때 서버에 기록)
  const [scope, setScope] = useState<string[]>([]);
  const [res, setRes] = useState<Json | null>(null);
  const [err, setErr] = useState<Json | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [ev, setEv] = useState<Json | null>(null); // 공고 쪽 근거 보기(문단·이미지 영역)
  const [th, setTh] = useState<string>(''); // 입력 중인 기준점(적용 전)
  const [applying, setApplying] = useState(false); // 새 기준으로 추천을 다시 불러오는 중
  const folders = useLoad(() => api.documents('active'), []);
  const folderList: Json[] = (folders.data?.items || []).filter((d: Json) => d.kind === 'folder');

  useEffect(() => {
    if (!postingId) return;
    let alive = true;
    const tick = async () => {
      try {
        const r = await api.posting(postingId, undefined);
        if (!alive) return;
        setRes(r);
        setApplying(false);
        setHighlightRolls(new Set(r.recommended_rolls || []));
        if (['fetching', 'processing'].includes(r.status) || (r.status === 'partial' && r.coverage?.folders?.waiting?.length)) window.setTimeout(tick, 1500);
      } catch (e: any) { if (alive) { setErr(e?.body); if (e?.status === 410) setPostingId(null); } }
    };
    tick();
    return () => { alive = false; };
  }, [postingId, api, ui.refreshKey]);

  const analyze = async () => {
    setErr(null); setRes(null);
    try {
      const m = mode === 'url' ? await api.postingFromUrl(newKey(), url.trim(), scope, provider)
        : mode === 'file' ? await api.postingFromFile(newKey(), file!, scope, provider)
          : await api.analyzePosting(newKey(), text, undefined, scope, provider);
      setPostingId(m.match_id);
    } catch (e: any) { setErr(e?.body || { message: String(e) }); }
  };
  const attach = async (f: File | null) => {
    if (!f || !postingId) return;
    try { await api.attachPosting(postingId, f); toast('첨부를 읽어 같은 분석을 이어가요'); ui.refresh(); } catch (e: any) { toast(e?.body?.message || '첨부를 읽지 못했어요'); }
  };
  const close = async () => {
    if (postingId) await api.closePosting(postingId);
    setPostingId(null); setRes(null); setHighlightRolls(new Set());
    toast('공고 분석을 닫았어요 · 원문은 저장되지 않았어요');
  };
  const fetchInfo = res?.fetch || {};
  // 세 상태를 따로: 본문 확보(근거 있는 부분 확인만) · OCR 확인 필요 항목 · 요건 분석
  const hasReq = ['req', 'pref', 'role'].some((k) => (res?.[k] || []).length > 0);
  const partialWhy: Json[] = (fetchInfo.partial || []).filter((r: Json) => !(r.kind === 'no_conditions' && hasReq));
  // 낮은 신뢰도로 읽은 줄: 요건과 이어졌는지와 상관없이 센다(한 글자 조각은 잡음이 많아 뺌)
  const unsureLines: Json[] = (fetchInfo.unsure || []).filter((x: Json) => (x.words || []).join('').length >= 2);
  const unsureN = Math.max(unsureLines.length, [...(res?.req || []), ...(res?.pref || [])].filter((x: Json) => x.unsure).length);
  const bodyTag = res?.status === 'fetching' ? '본문 가져오는 중' : res?.status === 'fetch_failed' ? '본문 못 가져옴' : partialWhy.length ? '본문 부분 확인' : '본문 확보';
  // 기준점: 0~100 정수만. 입력했지만 아직 적용 안 된 값·적용 중에는 모으기를 막는다(이전 추천으로 시작하지 않게)
  const thErr = th !== '' && !(/^\d+$/.test(th.trim()) && Number(th) <= 100) ? '기준점은 0~100 사이 정수만 쓸 수 있어요' : '';
  const collectBlocked = !res?.recommended_count || th !== '' || applying;
  const canGo = mode === 'url' ? /^https?:\/\//.test(url.trim()) : mode === 'file' ? !!file : !!text.trim();

  return (
    <div className="wrap" data-testid="posting-panel">
      {!postingId && (
        <div className="card col">
          <div className="row" role="tablist">
            {([['url', '공고 링크 붙여넣기'], ['text', '본문 붙여넣기'], ['file', '이미지·PDF 첨부']] as const).map(([k, l]) => (
              <button key={k} role="tab" aria-selected={mode === k} className={`btn sm${mode === k ? ' pri' : ''}`} onClick={() => setMode(k)} data-testid={`posting-mode-${k}`}>{l}</button>
            ))}
          </div>
          {mode === 'url' && <input className="inp" data-testid="posting-url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://… 채용 공고 주소" onKeyDown={(e) => { if (e.key === 'Enter' && canGo) analyze(); }} />}
          {mode === 'text' && <textarea className="inp" rows={8} value={text} onChange={(e) => setText(e.target.value)} placeholder="채용·지원 공고 본문" />}
          {mode === 'file' && <input type="file" accept="image/*,application/pdf" data-testid="posting-file" onChange={(e) => setFile(e.target.files?.[0] || null)} />}
          {folderList.length > 0 && (
            <details data-testid="posting-scope"><summary className="small">추천 범위에 폴더 안 자료도 넣기 {scope.length ? `· ${scope.length}개 고름` : ''}</summary>
              <div className="small muted">고른 폴더에서 이력서·포트폴리오로 보이는 파일만 찾아 읽어요(낱개 자료로 등록하지 않아요).</div>
              <div className="row" style={{ flexWrap: 'wrap' }}>{folderList.map((f) => (
                <label key={f.document_id} className="small"><input type="checkbox" checked={scope.includes(f.document_id)} onChange={(e) => setScope((s) => e.target.checked ? [...s, f.document_id] : s.filter((x) => x !== f.document_id))} /> 📁 {f.title}</label>
              ))}</div>
            </details>
          )}
          {aiPick}
          <TransferNote mode={mode} provider={provider} appMode={appMode} folders={scope.length} />
          <div className="row"><button className="btn pri" disabled={!canGo} onClick={analyze} data-testid="posting-analyze">분석</button></div>
        </div>
      )}
      <ErrorLine error={err} />
      {res && (
        <>
          <div className="card col" style={{ gap: 6 }} data-testid="posting-progress">
            <div className="row" style={{ justifyContent: 'space-between' }}>
              <div className="row">
                <span className={`tag${partialWhy.length || res.status === 'fetch_failed' ? '' : ' dash'}`} data-testid="posting-body-status">{bodyTag}</span>
                {unsureN > 0 && <span className="tag" style={{ background: '#fff4e0' }} data-testid="posting-ocr-status" title={unsureLines.map((x: Json) => `${x.text} — ${(x.words || []).join(', ')}`).join('\n')}>OCR 확인 필요 {unsureN}개</span>}
                {!['fetching', 'fetch_failed'].includes(res.status) && <span className="tag" data-testid="posting-status">{STAGE_KO[res.status] || res.status}</span>}
                <span className="tag dash small" data-testid="posting-ai" title="요건 추출을 실행한 방식(시작할 때 고정)">{AI_LABEL(res.ai_provider, res.ai_model)}</span>
                <b>{res.info?.company || fetchInfo.title || (res.source?.kind === 'url' ? res.source.url : '공고')}</b>{res.info?.position && <span>· {res.info.position}</span>}
              </div>
              <div className="row">
                <label className="small">기준점 <input className="inp" style={{ width: 60 }} inputMode="numeric" aria-invalid={!!thErr} aria-describedby="thErr" data-testid="posting-threshold"
                  value={th || String(res.threshold ?? '')} onChange={(e) => { setTh(e.target.value); setRunId(null); /* 기준점 편집을 시작하면 이전 추천 카드·열린 확인창을 닫는다 */ }}
                  onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
                  onBlur={async () => {
                    if (!th || thErr) return;
                    if (Number(th) === res.threshold) { setTh(''); return; }
                    setApplying(true);
                    try { await api.setThreshold(Number(th)); setTh(''); ui.refresh(); } catch (e: any) { setApplying(false); toast(e?.body?.message || '기준점은 0~100 사이 정수여야 해요'); }
                  }} /></label>
                <button className="btn sm" data-testid="posting-collect" disabled={collectBlocked} title={thErr || (th ? '기준점을 적용한 뒤 모을 수 있어요' : applying ? '새 기준으로 추천을 불러오는 중' : undefined)}
                  onClick={async () => {
                    if (collectBlocked) return; // 잘못된 기준점·적용 전·불러오는 중에는 요청을 시작하지 않음
                    const r = await api.startRun({ request_key: newKey(), text: '이 공고에 맞는 내 작업물', conditions: { intent: 'match', ownership: 'own' }, posting_session_id: postingId }); setRunId(r.run_id);
                  }}>{applying ? '추천 다시 불러오는 중…' : `추천 ${res.recommended_count || 0}개 모으기…`}</button>
                {thErr && <span id="thErr" role="alert" className="small" style={{ color: 'var(--danger, #b3261e)' }} data-testid="posting-threshold-error">{thErr}</span>}
                <button className="btn sm" disabled={!res.req?.length && !res.pref?.length && res.status !== 'complete'} onClick={async () => { const s = await api.savePosting(postingId!, `posting-save-${postingId}`); toast(s.status === 'existing' ? '이미 저장한 공고예요' : `공고 원문${s.assets_saved ? `과 이미지 ${s.assets_saved}개` : ''}를 자료실에 저장했어요`); }}>자료실에도 저장</button>
                <button className="btn sm" onClick={close}>닫기</button>
              </div>
            </div>
            <div className="small muted">
              {res.status === 'fetching' ? (fetchInfo.detail || '공고 페이지를 받는 중') : res.status === 'processing' ? (res.waiting_reason || '요건을 분석하는 중') : ''}
              {fetchInfo.segments ? ` · 공고 구간 ${fetchInfo.segments}개${fetchInfo.images ? ` · 이미지 ${fetchInfo.images}장 OCR` : ''}` : ''}
              {res.coverage?.analyzed !== undefined && res.status !== 'processing' ? ` · 내 자료 평가 ${res.coverage.analyzed}/${res.coverage.total}개` : ''}
            </div>
            {res.status === 'failed' && (
              <AiFailure error={res.ai_error || { kind: 'other', message: res.coverage?.reason || '요건을 분석하지 못했어요' }}
                onRetry={async () => { try { await api.retryPosting(postingId!); ui.refresh(); } catch (e: any) { toast(e?.body?.message || '다시 시도하지 못했어요'); } }}
                onLocal={async () => { try { await api.retryPosting(postingId!, 'local'); ui.refresh(); } catch (e: any) { toast(e?.body?.message || '로컬 AI로 실행하지 못했어요'); } }} />
            )}
            {(fetchInfo.notes || []).length > 0 && <details className="small"><summary>가져오기 기록 {fetchInfo.notes.length}건</summary>{fetchInfo.notes.map((n: string, i: number) => <div key={i}>· {n}</div>)}</details>}
            {unsureLines.length > 0 && <details className="small" data-testid="posting-ocr-lines"><summary>흐리게 읽힌 줄 {unsureLines.length}개 · 원본 이미지와 대조해 주세요</summary>{unsureLines.map((x: Json) => <div key={x.id}>· {x.text} <span className="muted">(확실하지 않은 글자: {(x.words || []).join(', ')})</span></div>)}</details>}
            {(res.status === 'fetch_failed' || partialWhy.length > 0) && (
              <div className="row" data-testid="posting-attach" style={{ background: 'rgba(179,38,30,.06)', padding: 8, borderRadius: 8 }}>
                <span className="small">{res.status === 'fetch_failed' ? '본문을 가져오지 못했어요.' : <>{partialWhy.map((r: Json, i: number) => <span key={i} data-testid="posting-partial-reason" style={{ display: 'block' }}>· {r.text}</span>)}</>} 공고 화면의 <b>스크린샷 또는 PDF 첨부</b>로 빠진 부분을 보완할 수 있어요.</span>
                <label className="btn sm pri">스크린샷 또는 PDF 첨부<input type="file" accept="image/*,application/pdf" style={{ display: 'none' }} data-testid="posting-attach-input" onChange={(e) => { attach(e.target.files?.[0] || null); e.target.value = ''; }} /></label>
              </div>
            )}
            {res.coverage?.folders && (
              <div className="small" data-testid="posting-folder-cov">폴더 안 자료: 파일 {res.coverage.folders.files}개 중 이력서·포트폴리오 후보 {res.coverage.folders.candidates}개 · 분석 {res.coverage.folders.analyzed}개
                {res.coverage.folders.waiting?.length ? ` · 아직 읽는 중 ${res.coverage.folders.waiting.length}개` : ''}{res.coverage.folders.not_candidates ? ` · 후보가 아니라 읽지 않은 파일 ${res.coverage.folders.not_candidates}개` : ''}
                {res.coverage.folders.failed?.length ? ` · 읽지 못한 파일 ${res.coverage.folders.failed.length}개` : ''}</div>
            )}
          </div>
          {runId && <RequestCard runId={runId} />}
          {res.status === 'needs_input' && <div className="empty">역할이나 기술 요건이 없어 점수를 낼 수 없어요. 아래에서 요건을 추가해 주세요.</div>}
          {!['processing', 'fetching', 'fetch_failed'].includes(res.status) && <PostingResult res={res} />}
          {(res.req?.length > 0 || res.pref?.length > 0 || res.other_required?.length > 0) && (
            <details data-testid="posting-reqs"><summary>공고에서 읽은 조건과 원문 위치</summary>
              <div className="col small" style={{ gap: 3 }}>
                {[['필수', res.req], ['우대', res.pref], ['역할', res.role], ['필수(점수 제외)', res.other_required], ['우대(점수 제외)', res.other_preferred]].map(([lbl, items]: any) => (items || []).map((x: Json) => (
                  <div key={lbl + x.name} data-testid="posting-req">{lbl} <b>{x.name}</b> — {x.source ? <button className="locb" data-testid="posting-req-source" onClick={() => setEv({ ...x.source, name: x.name })}>{x.source.loc?.kind === 'image' ? '공고 이미지 영역' : x.source.loc?.kind === 'page' ? `첨부 p.${x.source.loc.page || 1}` : `본문 ${x.source.loc?.n || ''}번째 줄`}</button> : <span className="muted">원문 위치를 확인하지 못했어요</span>} <span className="ev">{(x.source?.text || x.evidence || '').slice(0, 90)}</span>
                    {x.derived === 'listed' && <span className="tag dash" title="모델이 빠뜨린 기술을 같은 원문 줄의 나열에서 나눴어요">같은 줄 나열</span>}
                    {x.user && <span className="tag dark">사용자 수정</span>}
                    {x.unsure && lbl !== '역할' && <FixUnsure x={x} onFix={(name) => { const all: Json = { required: res.req, preferred: res.pref, roles: res.role }; const k = lbl === '필수' ? 'required' : 'preferred'; all[k] = all[k].map((y: Json) => y === x ? { name, evidence: x.evidence, source: x.source, user: true } : y); api.editPosting(postingId!, all).then(() => ui.refresh()); }} />}
                  </div>
                )))}
              </div>
            </details>
          )}
          <details open={res.status === 'needs_input'}><summary>요건 고치기</summary>
            <RequirementEditor key={JSON.stringify(['req', 'pref', 'role'].map((k) => (res[k] || []).map((x: Json) => x.name)))} res={res} onSave={async (req) => { await api.editPosting(postingId!, req); ui.refresh(); }} />
          </details>
          {ev && <PostingEvidence mid={postingId!} ev={ev} onClose={() => setEv(null)} />}
        </>
      )}
    </div>
  );
}

/** 공고 쪽 근거: 이미지면 그 영역을 표시한 이미지(해당 위치로 스크롤), 글이면 그 줄. */
function PostingEvidence({ mid, ev, onClose }: { mid: string; ev: Json; onClose: () => void }) {
  const { api } = useUi();
  const box = React.useRef<HTMLDivElement>(null);
  const loc = ev.loc || {};
  const rect = loc.rect as number[] | undefined;
  return (
    <div role="dialog" aria-label="공고 원문 위치" data-testid="posting-evidence" style={{ position: 'fixed', inset: 0, background: 'rgba(32,33,36,.4)', display: 'grid', placeItems: 'center', zIndex: 210 }} onClick={onClose}>
      <div className="card col" style={{ width: 'min(860px, 92vw)', maxHeight: '86vh', gap: 8 }} onClick={(e) => e.stopPropagation()}>
        <div className="row" style={{ justifyContent: 'space-between' }}><b>‘{ev.name}’의 공고 원문 위치</b><button className="btn sm" onClick={onClose}>닫기</button></div>
        <div className="small ev">{ev.text}</div>
        {loc.kind === 'page' && loc.asset ? <a className="btn sm" href={api.postingAssetUrl(mid, loc.asset)} target="_blank" rel="noreferrer">첨부 PDF 열기(p.{loc.page || 1})</a>
          : loc.kind === 'image' && loc.asset ? (
          <div ref={box} style={{ overflow: 'auto', maxHeight: '70vh', position: 'relative' }}>
            <div style={{ position: 'relative', display: 'inline-block', width: '100%' }}>
              <img src={api.postingAssetUrl(mid, loc.asset)} alt="공고 이미지" style={{ width: '100%', display: 'block' }}
                onLoad={(e) => { if (rect && box.current) box.current.scrollTop = Math.max(0, rect[1] * (e.target as HTMLImageElement).height - 120); }} />
              {rect && <div data-testid="posting-evidence-rect" style={{ position: 'absolute', left: `${rect[0] * 100}%`, top: `${rect[1] * 100}%`, width: `${(rect[2] - rect[0]) * 100}%`, height: `${Math.max(0.4, (rect[3] - rect[1]) * 100)}%`, outline: '3px solid #E8710A', background: 'rgba(232,113,10,.15)' }} />}
            </div>
          </div>
        ) : <div className="small muted">공고 본문 {loc.n ? `${loc.n}번째 줄` : ''}에서 읽었어요.</div>}
      </div>
    </div>
  );
}

/** OCR이 흐리게 읽은 기술: 원문 위치는 그대로 두고 이름만 사용자가 확인·수정 → 점수 다시 계산. */
function FixUnsure({ x, onFix }: { x: Json; onFix: (name: string) => void }) {
  const [v, setV] = useState(x.name);
  return (
    <span className="row" style={{ display: 'inline-flex', gap: 4 }} data-testid="posting-req-unsure">
      <span className="tag" style={{ background: '#fff4e0' }}>OCR 확인 필요 · ‘{x.unsure.join(' ')}’</span>
      <input className="inp" style={{ width: 160, padding: '2px 6px' }} value={v} onChange={(e) => setV(e.target.value)} aria-label={`${x.name} 고친 이름`} />
      <button className="btn sm" onClick={() => onFix(v.trim() || x.name)}>{v.trim() === x.name ? '이대로 확정' : '고쳐서 다시 계산'}</button>
    </span>
  );
}

function RequirementEditor({ res, onSave }: { res: Json; onSave: (r: Json) => void }) {
  const [req, setReq] = useState((res.req || []).map((x: Json) => x.name).join(', '));
  const [pref, setPref] = useState((res.pref || []).map((x: Json) => x.name).join(', '));
  const [role, setRole] = useState((res.role || []).map((x: Json) => x.name).join(', '));
  // 그대로 둔 항목은 원문 위치·표시를 유지하고, 새로 적은 항목만 ‘사용자 수정’
  const list = (s: string, was: Json[] = []) => s.split(',').map((x) => x.trim()).filter(Boolean).map((name) => was.find((w) => w.name === name) || { name, evidence: '', user: true });
  return (
    <div className="col small">
      {(['req', 'pref', 'role'] as const).map((k) => (res[k] || []).map((x: Json) => <div key={k + x.name}>{k === 'req' ? '필수' : k === 'pref' ? '우대' : '역할'} {x.name} — <span className="ev">{x.evidence || (x.user ? '사용자 수정' : '근거 문장 없음')}</span></div>))}
      <label>필수 기술 <input className="inp" style={{ width: '100%' }} value={req} onChange={(e) => setReq(e.target.value)} /></label>
      <label>우대 기술 <input className="inp" style={{ width: '100%' }} value={pref} onChange={(e) => setPref(e.target.value)} /></label>
      <label>역할 <input className="inp" style={{ width: '100%' }} value={role} onChange={(e) => setRole(e.target.value)} /></label>
      <button className="btn sm" style={{ alignSelf: 'flex-start' }} onClick={() => onSave({ required: list(req, res.req), preferred: list(pref, res.pref), roles: list(role, res.role) })}>요건 고쳐서 다시 계산</button>
    </div>
  );
}
