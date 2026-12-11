/**
 * 요청 카드: RequestRun 상태(queued·running·needs_input·succeeded·failed·cancelled)를 서버 값 그대로 그린다.
 * needs_input의 선택지는 서버가 준 것만 보여준다. 결과를 먼저, 근거·제외 사유는 펼쳐 보기로.
 */
import React, { useEffect, useRef, useState } from 'react';
import { Json, newKey } from '../../api/ApiPort';
import { useLoad, useUi } from '../../app/context';
import { Loc } from '../../ui/parts';
import { PostingResult } from '../posting/PostingPanel';
import { SearchResults } from '../search/SearchResults';
import { PlanCard } from '../agent/AgentPanel';

export function useRun(runId: string | null) {
  const { api, refresh } = useUi();
  const [run, setRunRaw] = useState<Json | null>(null);
  const [kick, setKick] = useState(0); // 끝난 실행을 ‘다시 시도’로 되돌리면 폴링을 다시 시작
  const setRun = (r: Json | null) => { setRunRaw(r); if (r && ['queued', 'running'].includes(r.status)) setKick((k) => k + 1); };
  const done = useRef(false);
  useEffect(() => {
    if (!runId) return;
    let alive = true;
    done.current = false;
    const tick = async () => {
      try {
        const r = await api.run(runId);
        if (!alive) return;
        setRun(r);
        if (['succeeded', 'failed', 'cancelled', 'needs_input'].includes(r.status)) {
          if (!done.current && r.status === 'succeeded' && r.intent === 'collect') refresh();
          done.current = true;
          if (r.status !== 'needs_input') return;
        }
      } catch { /* 다음 주기에 다시 */ }
      if (alive) window.setTimeout(tick, 1200);
    };
    tick();
    return () => { alive = false; };
  }, [runId, api, refresh, kick]);
  return [run, setRun] as const;
}

export function RequestCard({ runId, onClose, compact = false }: { runId: string; onClose?: () => void; compact?: boolean }) {
  const ui = useUi();
  const { api, toast, refresh, openRoll, postingId } = ui;
  const [run, setRun] = useRun(runId);
  const [saveName, setSaveName] = useState<string | null>(null);
  const [collectAsk, setCollectAsk] = useState(false);
  const [paste, setPaste] = useState('');
  const [child, setChild] = useState<string | null>(null);
  const [target, setTarget] = useState('');
  const rec = useLoad(() => api.recSettings(), [runId, ui.refreshKey]);
  if (!run) return <div className="pop"><div className="muted small">요청을 보내는 중…</div></div>;
  if (run.intent === 'plan') return <div className="pop" style={{ maxHeight: '70vh', overflow: 'auto' }}><PlanCard runId={runId} onRemove={onClose} /></div>; // ‘AI에게 요청’을 저장한 버튼
  const res = run.result || {};
  const cancel = async () => { try { setRun(await api.cancelRun(run.run_id)); } catch (e: any) { toast(e?.body?.message || '이미 끝났어요 · 되돌리기를 쓸 수 있어요'); } };
  const resolve = async (choice: string, value?: string) => {
    if (choice === 'paste') return; // 아래 붙여넣기 칸
    setRun(await api.resolveRun(run.run_id, choice, value));
  };
  const head = run.intent === 'collect' ? '모으기' : run.intent === 'match' ? '공고 맞춤' : run.intent === 'find' ? '찾기' : '요청';
  const stale = run.intent === 'match' && rec.data && rec.data.threshold !== run.threshold; // 기준점이 바뀐 예전 추천 결과
  const startCollect = async (mode?: 'all' | 'own') => {
    try {
      const r = await api.startRun({ request_key: newKey(), source_run_id: run.run_id, collect_mode: mode, target_roll_name: target || undefined });
      setChild(r.run_id);
    } catch (e: any) { toast(e?.body?.message || '모으지 못했어요'); rec.reload(); }
    setCollectAsk(false);
  };

  return (
    <div className="pop" role="region" aria-label="요청 결과" aria-live="polite">
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <div className="lbl">{head} · {run.text?.slice(0, 40)}</div>
        {onClose && <button className="lnk small" onClick={onClose}>닫기</button>}
      </div>
      {run.status === 'queued' && (
        <div className="row"><span style={{ fontSize: 15 }}>{run.waiting || '대기 중'}</span><span className="muted small">텍스트 검색과 원문 열기는 계속 돼요</span><button className="btn sm" onClick={cancel}>취소</button></div>
      )}
      {run.status === 'running' && (
        <div className="row"><span style={{ fontSize: 15 }}>{run.cancel_requested ? '취소 중…' : '처리 중…'}</span>{!run.cancel_requested && <button className="btn sm" onClick={cancel}>취소</button>}</div>
      )}
      {run.status === 'cancelled' && <div style={{ fontSize: 15 }}>취소했어요 · 바뀐 것 없음</div>}
      {run.status === 'failed' && <div style={{ fontSize: 15 }}>할 수 없는 요청이에요 · {run.error}</div>}
      {run.status === 'needs_input' && run.needs && (
        <div className="col">
          <div style={{ fontSize: 16, fontWeight: 600 }}>{run.needs.message}</div>
          <div className="row">
            {run.needs.options.map((o: Json) => o.id === 'paste' ? null : (
              <button key={o.id} className={o.id === 'cancel' ? 'btn' : 'btn pri'} onClick={async () => {
                if (!o.id.startsWith('posting_doc:')) return resolve(o.id);
                // 저장한 공고를 고르면 그 원문으로 새 분석 세션을 열고 같은 실행을 이어 간다
                const d = await api.document(o.id.slice(12));
                const segs = await api.segments(d.current_version_id);
                const m = await api.analyzePosting(newKey(), segs.body_text || segs.segments.map((x: Json) => x.text).join('\n'));
                ui.setPostingId(m.match_id);
                await resolve(`posting:${m.match_id}`);
              }}>{o.label}</button>
            ))}
            {run.needs.kind === 'posting_required' && postingId && <button className="btn pri" onClick={() => resolve(`posting:${postingId}`)}>지금 열린 공고로</button>}
          </div>
          {run.needs.kind === 'posting_required' && (
            <div className="col">
              <textarea className="inp" rows={4} placeholder="공고 본문을 붙여 넣어 주세요" value={paste} onChange={(e) => setPaste(e.target.value)} />
              <button className="btn pri" disabled={!paste.trim()} onClick={async () => { const m = await api.analyzePosting(newKey(), paste); ui.setPostingId(m.match_id); await resolve(`posting:${m.match_id}`); }}>이 공고로 계속</button>
            </div>
          )}
        </div>
      )}
      {run.status === 'succeeded' && run.intent === 'collect' && (
        <div className="col">
          <div style={{ fontSize: 17, fontWeight: 600 }}>{res.added_count ? `${res.roll_name}에 ${res.added_count}개 추가` : res.message || '새로 추가할 자료가 없어요'}</div>
          <div className="small muted">추가 {res.added_count}개 · 이미 담김 {res.existing_count}개 · 제외 {res.excluded_count}개{res.unprocessed_count ? ` · 분석 대기 ${res.unprocessed_count}개` : ''}</div>
          {(res.added || []).map((a: Json) => (
            <div key={a.document_id} className="row" style={{ fontSize: 14 }}>
              <b style={{ fontWeight: 600 }}>{a.title}</b>
              {a.topic && <span className="small">주제 근거 · <Loc ev={a.topic} /></span>}
              {a.ownership && <span className="small">참여 근거 · <Loc ev={a.ownership} /></span>}
            </div>
          ))}
          {res.excluded?.length > 0 && (
            <details><summary>제외 {res.excluded_count}개 사유 보기</summary>
              {res.excluded.map((e: Json) => <div key={e.reason} className="small">{e.label} {e.count}개 — {e.documents.map((d: Json) => d.title).join(', ')}</div>)}
            </details>
          )}
          {run.undo ? <div className="small">되돌렸어요 · {run.undo.removed_count}개 뺐어요{run.undo.skipped_count ? ` · 직접 확정·수정한 ${run.undo.skipped_count}개는 그대로` : ''}{run.undo.roll_cleaned ? ' · 비게 된 통도 정리했어요' : ''}</div> : null}
          <div className="row">
            {res.roll_id && <button className="btn pri" onClick={() => openRoll(res.roll_id)}>통 열기</button>}
            {res.added_count > 0 && <button className="btn" onClick={async () => { const u = await api.undoRun(run.run_id); setRun({ ...run, undo: u }); refresh(); }}>되돌리기</button>}
            {!run.source_run_id && <button className="btn" onClick={() => setSaveName(run.text || '')}>이 요청 저장</button>}
          </div>
        </div>
      )}
      {run.status === 'succeeded' && run.intent === 'find' && !compact && (
        <div className="col">
          <div style={{ fontSize: 15 }}>찾은 자료 {res.total}개 · 결과만 보여줘요(통·소속은 바뀌지 않아요)</div>
          <div className="row">
            <button className="btn" onClick={() => setCollectAsk(true)} disabled={!res.total}>검색 결과 모으기</button>
            <button className="btn" onClick={() => setSaveName(run.text || '')}>이 요청 저장</button>
          </div>
        </div>
      )}
      {run.status === 'succeeded' && run.intent === 'find' && compact && <SearchResults res={res} />}
      {run.status === 'succeeded' && run.intent === 'match' && (
        <div className="col">
          <div style={{ fontSize: 15 }}>공고 기준 · 기준점 {run.threshold} · 추천 {res.recommended_count}개{res.role_focus_message ? ` · ${res.role_focus_message}` : ''}</div>
          {compact && <PostingResult res={res} />}
          <div className="row">
            <button className="btn" data-testid="match-collect" disabled={!res.recommended_count || !!stale} title={stale ? '기준점이 바뀌었어요 · 새 결과에서 모아 주세요' : undefined} onClick={() => setCollectAsk(true)}>추천 {res.recommended_count}개 모으기</button>
            {stale && <span className="small" role="alert" data-testid="match-stale">기준점이 {rec.data.threshold}(으)로 바뀌어 이 결과로는 모을 수 없어요</span>}
            <button className="btn" onClick={() => setSaveName(run.text || '')}>이 요청 저장</button>
          </div>
        </div>
      )}
      {collectAsk && !stale && (
        <div className="card col">
          <label className="small">담을 목적 통 이름(비우면 목적에서 짧은 이름을 만들어요)<input className="inp" style={{ width: '100%', marginTop: 4 }} value={target} onChange={(e) => setTarget(e.target.value)} /></label>
          {run.intent === 'find' ? (
            <div className="row">
              <button className="btn pri" onClick={() => startCollect('all')}>검색 결과 전부 {res.collect_preview?.all ?? res.total}개</button>
              <button className="btn" onClick={() => startCollect('own')}>내 작업만 {res.collect_preview?.own ?? '?'}개</button>
              <button className="btn" onClick={() => setCollectAsk(false)}>취소</button>
            </div>
          ) : (
            <div className="row"><button className="btn pri" onClick={() => startCollect()}>추천 {res.recommended_count}개 모으기</button><button className="btn" onClick={() => setCollectAsk(false)}>취소</button></div>
          )}
        </div>
      )}
      {child && <RequestCard runId={child} compact />}
      {saveName !== null && (
        <div className="card col">
          <label className="small">버튼 이름<input className="inp" style={{ width: '100%', marginTop: 4 }} value={saveName} onChange={(e) => setSaveName(e.target.value)} /></label>
          <div className="small muted">요청문과 확정한 조건만 저장해요. 결과·점수·공고 원문은 저장하지 않아요.</div>
          <div className="row"><button className="btn pri" onClick={async () => { await api.saveRequest(run.run_id, saveName); setSaveName(null); toast('검색창 아래에 버튼으로 저장했어요'); refresh(); }}>저장</button><button className="btn" onClick={() => setSaveName(null)}>취소</button></div>
        </div>
      )}
    </div>
  );
}
