/**
 * ‘AI에게 요청’: 사용자가 자기 말로 원하는 결과를 쓰면, 서버가 모델 계획(단계)을 기존 기능으로 이어 실행한다(request-runs, mode='plan').
 * 결과 카드: 실제로 한 작업(단계별) · 부족한 정보 · 바뀐 내용(통·휴지통·버튼, 되돌리기) · 버전 비교 · 공고 추천 · 열 수 있는 자료.
 * 사용처: main.tsx(Panel 'agent'), 상단 메뉴 ‘AI에게 요청’(Home.tsx).
 */
import React, { useEffect, useRef, useState } from 'react';
import { Json, newKey } from '../../api/ApiPort';
import { useUi } from '../../app/context';
import { ErrorLine, Loc, rollRef } from '../../ui/parts';
import { useRun } from '../requests/RequestCard';
import { AI_LABEL, AiFailure, useAiPick } from '../ai/ChatGpt';

const KEY = 'inkwell.agent.runs';
const loadIds = (): string[] => { try { return JSON.parse(localStorage.getItem(KEY) || '[]'); } catch { return []; } };
const saveIds = (ids: string[]) => { try { localStorage.setItem(KEY, JSON.stringify(ids.slice(0, 20))); } catch { /* 저장 못 해도 이번 화면은 그대로 */ } };

export function AgentPanel() {
  const { api, postingId } = useUi();
  const [text, setText] = useState('');
  const [ids, setIds] = useState<string[]>(loadIds);
  const [err, setErr] = useState<Json | null>(null);
  const [provider, aiPick] = useAiPick('요청');
  const send = async () => {
    const t = text.trim();
    if (!t) return;
    setErr(null);
    try {
      const r = await api.startRun({ request_key: newKey(), text: t, mode: 'plan', posting_session_id: postingId || undefined, provider });
      const next = [r.run_id, ...ids.filter((x) => x !== r.run_id)];
      setIds(next); saveIds(next); setText('');
    } catch (e: any) { setErr(e?.body || { message: String(e) }); }
  };
  return (
    <div className="wrap" data-testid="agent-panel">
      <div className="card col" style={{ gap: 8 }}>
        <div className="small muted">원하는 결과를 평소 말로 써 주세요. AI가 관련 자료를 찾고, 필요한 자료실 기능(찾기·버전 비교·통에 담기·공고 맞춤·버튼 저장)을 순서대로 실행해요. ‘담아줘·모아줘’처럼 바꾸라고 할 때만 자료실을 바꾸고, 바꾼 것은 되돌릴 수 있어요.</div>
        <form className="row" onSubmit={(e) => { e.preventDefault(); send(); }}>
          <textarea className="inp" data-testid="agent-input" style={{ flex: 1, minHeight: 56, resize: 'vertical' }} value={text} placeholder="예: 작년에 만든 웹 프로젝트 중 발표자료가 있는 것만 ‘발표용 프로젝트’에 모아줘"
            onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }} aria-label="AI에게 요청" />
          <button className="btn pri" type="submit" disabled={!text.trim()} data-testid="agent-send">요청</button>
        </form>
        {aiPick}
        {postingId && <div className="small muted">지금 열린 공고를 기준으로 공고 맞춤을 해요.</div>}
        <ErrorLine error={err} />
      </div>
      {ids.map((id) => <PlanCard key={id} runId={id} onRemove={() => { const n = ids.filter((x) => x !== id); setIds(n); saveIds(n); }} />)}
    </div>
  );
}

export function PlanCard({ runId, onRemove }: { runId: string; onRemove?: () => void }) {
  const { api, push, openRoll, toast, refresh } = useUi();
  const [run, setRun] = useRun(runId);
  const [val, setVal] = useState('');
  const [saveName, setSaveName] = useState<string | null>(null);
  const [undone, setUndone] = useState<Json | null>(null);
  const opened = useRef(false);
  const live = useRef(false); // 이 화면을 연 동안 실행이 끝났는가(예전 카드를 다시 그릴 때는 자동으로 열지 않는다)
  useEffect(() => { // 바꾼 요청이 끝나면 메인 화면·선반을 새로, ‘열어줘’면 자료 하나를 바로 연다
    if (run && ['queued', 'running', 'needs_input'].includes(run.status)) live.current = true;
    if (run?.status !== 'succeeded' || !live.current) return;
    if (run.result?.changed) refresh();
    if (run.result?.open && !opened.current) { opened.current = true; push({ t: 'detail', documentId: run.result.open }); }
  }, [run?.status]);
  if (!run) return <div className="card small muted">요청을 보내는 중…</div>;
  const res = run.result || {};
  const ch = res.changes || {};
  const resolve = async (id: string, value?: string) => {
    if (id === 'open_posting') push({ t: 'posting' });
    try { setRun(await api.resolveRun(run.run_id, id, value)); } catch (e: any) { toast(e?.body?.message || '선택을 반영하지 못했어요'); }
  };
  const undo = async () => {
    try { const u = await api.undoRun(run.run_id); setUndone(u); refresh(); toast('되돌렸어요'); } catch (e: any) { toast(e?.body?.message || '되돌리지 못했어요'); }
  };
  return (
    <div className="card col" data-testid="plan-card" data-status={run.status} style={{ gap: 8 }}>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <b>“{run.text}”</b>
        <div className="row">
          {run.intent === 'plan' && <span className="tag dash small" data-testid="plan-ai">{AI_LABEL(run.ai_provider, run.ai_model)}</span>}
          <span className="tag" data-testid="plan-status">{({ queued: run.waiting || '해석 대기', running: '실행 중', needs_input: '선택 필요', succeeded: '완료', failed: '실패', cancelled: '취소됨' } as Json)[run.status] || run.status}</span>
          {['queued', 'running', 'needs_input'].includes(run.status) && <button className="lnk small" onClick={async () => setRun(await api.cancelRun(run.run_id))}>취소</button>}
          {onRemove && !['queued', 'running'].includes(run.status) && <button className="lnk small" aria-label="이 카드 닫기" onClick={onRemove}>×</button>}
        </div>
      </div>
      {res.summary && <div className="small muted">AI 해석: {res.summary}</div>}
      {run.status === 'failed' && !run.ai_error && <div className="small" style={{ color: 'var(--danger, #B3261E)' }}>{run.error}</div>}
      {run.status === 'failed' && (
        <AiFailure error={run.ai_error}
          onRetry={async () => { try { setRun(await api.retryRun(run.run_id)); } catch (e: any) { toast(e?.body?.message || '다시 시도하지 못했어요'); } }}
          onLocal={async () => { try { setRun(await api.retryRun(run.run_id, 'local')); } catch (e: any) { toast(e?.body?.message || '로컬 AI로 실행하지 못했어요'); } }} />
      )}
      {run.status === 'needs_input' && run.needs && (
        <div className="col" style={{ gap: 6 }} data-testid="plan-needs">
          <div>{run.needs.message}</div>
          <div className="row" style={{ flexWrap: 'wrap' }}>
            {run.needs.options.some((o: Json) => o.input) && <input className="inp" value={val} onChange={(e) => setVal(e.target.value)} placeholder="이름" />}
            {run.needs.options.map((o: Json) => (
              <button key={o.id} className={`btn sm${o.id === 'cancel' ? '' : ' pri'}`} disabled={o.input && !val.trim()} data-testid="plan-option"
                onClick={() => resolve(o.id, o.input ? val : undefined)}>{o.label}</button>
            ))}
          </div>
          {run.needs.options.filter((o: Json) => o.document_id).length > 0 && <div className="small muted">후보를 먼저 보려면: {run.needs.options.filter((o: Json) => o.document_id).map((o: Json) => <button key={o.id} className="lnk small" onClick={() => push({ t: 'detail', documentId: o.document_id })}>{o.label.split(' · ')[0]} 열기</button>)}</div>}
        </div>
      )}
      {run.status === 'succeeded' && (
        <>
          <div className="col" style={{ gap: 2 }} data-testid="plan-steps">
            <div className="lbl">실제로 한 작업</div>
            {(res.steps || []).map((s: Json, i: number) => <div key={i} className="small">{i + 1}. <b>{s.label}</b> · {s.detail}</div>)}
          </div>
          {(res.missing || []).length > 0 && <div className="col small" data-testid="plan-missing" style={{ gap: 2 }}>{res.missing.map((m: string, i: number) => <div key={i}>⚠ {m}</div>)}</div>}
          {res.changed && (
            <div className="row" data-testid="plan-changes" style={{ justifyContent: 'space-between', background: 'rgba(32,33,36,.05)', padding: '8px 10px', borderRadius: 8 }}>
              <div className="small">
                {ch.roll && <div>바뀜: <button className="lnk small" onClick={() => openRoll(ch.roll.roll_id)}>{rollRef(ch.roll.name)}</button>{ch.roll.created ? '(새로 만듦)' : ''}에 {ch.roll.added.length}개 추가</div>}
                {ch.trashed && <div>바뀜: {ch.trashed.length}개를 휴지통으로 <button className="lnk small" onClick={() => push({ t: 'trash' })}>휴지통 열기</button></div>}
                {ch.saved && <div>바뀜: ‘{ch.saved.name}’ 버튼 저장(상단 검색창 아래에서 눌러 다시 실행)</div>}
                {undone && <div data-testid="plan-undone">되돌림: 통에서 {undone.removed_count}개 뺌{undone.roll_cleaned ? ' · 새로 만든 통 정리' : ''}{undone.restored_count ? ` · ${undone.restored_count}개 복원` : ''}{undone.saved_removed ? ' · 버튼 지움' : ''}</div>}
              </div>
              {!undone && !run.undo && <button className="btn sm" data-testid="plan-undo" onClick={undo}>되돌리기</button>}
            </div>
          )}
          {(res.comparisons || []).map((c: Json) => (
            <div key={c.document_id} className="col" style={{ gap: 4 }} data-testid="plan-compare">
              <div className="row" style={{ justifyContent: 'space-between' }}><b className="small">{c.title} · 바뀐 곳 {c.items.length}곳</b>
                <button className="btn sm" onClick={() => push({ t: 'compare', left: c.left_version_id, right: c.right_version_id })}>두 버전 나란히 보기</button></div>
              {c.items.map((it: Json, i: number) => (
                <div key={i} className="small">· {it.where ? `[${it.where}] ` : ''}{it.item ? `${it.item}: ` : ''}{it.before !== undefined ? <><s style={{ opacity: .6 }}>{it.before || '(없음)'}</s> → <b>{it.after || '(삭제)'}</b></> : Object.entries(it.deltas || {}).map(([k, v]: any) => `${k} ${v.left ?? v.before ?? ''}→${v.right ?? v.after ?? ''}`).join(', ')}</div>
              ))}
            </div>
          ))}
          {res.posting && (
            <div className="col small" data-testid="plan-posting" style={{ gap: 2 }}>
              <div className="lbl">열린 공고 기준 비교</div>
              {res.posting.picks.map((p: Json) => <div key={p.document_id}>· <b>{p.title}</b> [{p.tier}{p.score ? ` · ${p.score}` : ''}] — {p.reasons.join(', ') || '요건과 맞는 점'}{p.tier === '참여 확인 필요' && p.ownership_reason ? ` (${p.ownership_reason})` : ''}</div>)}
              {res.posting.missing_skills?.length > 0 && <div className="muted">‘내 작업’으로 확인된 자료에서는 근거를 찾지 못한 요건: {res.posting.missing_skills.join(', ')}</div>}
            </div>
          )}
          {(res.documents || []).length > 0 && (
            <div className="col" style={{ gap: 2 }} data-testid="plan-docs">
              <div className="lbl">열 수 있는 자료 {res.total > res.documents.length ? `(${res.documents.length}/${res.total})` : `${res.total}개`}</div>
              {res.documents.map((d: Json) => (
                <button key={d.document_id} className="row folder-row" style={{ justifyContent: 'space-between', textAlign: 'left' }} data-testid="plan-doc" onClick={() => push({ t: 'detail', documentId: d.document_id })}>
                  <span>{d.kind === 'folder' ? '📁' : '📄'} {d.title}{d.kind === 'folder' && d.folder ? <span className="small muted"> · 파일 {d.folder.files}개</span> : null}</span>
                  <span className="small muted" style={{ textAlign: 'right' }}>{(d.why || []).join(' · ')}{d.matched_files?.length ? ` · ${d.matched_files.slice(0, 2).join(', ')}` : ''}</span>
                </button>
              ))}
            </div>
          )}
          {(res.documents || []).some((d: Json) => d.evidence?.length) && <details className="small"><summary>근거 위치</summary>{res.documents.filter((d: Json) => d.evidence?.length).map((d: Json) => <div key={d.document_id}>{d.title}: {d.evidence.map((e: Json, i: number) => <Loc key={i} ev={e} />)}</div>)}</details>}
          <div className="row">
            {saveName === null ? <button className="lnk small" onClick={() => setSaveName('')}>이 요청을 버튼으로 저장</button> : (
              <form className="row" onSubmit={async (e) => { e.preventDefault(); try { await api.saveRequest(run.run_id, saveName); toast(`‘${saveName}’ 버튼으로 저장했어요`); setSaveName(null); refresh(); } catch (er: any) { toast(er?.body?.message || '저장하지 못했어요'); } }}>
                <input className="inp" value={saveName} onChange={(e) => setSaveName(e.target.value)} placeholder="버튼 이름" /><button className="btn sm" disabled={!saveName.trim()}>저장</button>
              </form>
            )}
          </div>
        </>
      )}
    </div>
  );
}
