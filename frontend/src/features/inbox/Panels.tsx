/** 처리함(작업 상태·수정본 후보·로컬 AI·백업 안내), 휴지통, 전체 선반, 캡처로 검색. 결과·핵심 동작 먼저, 세부는 펼침. */
import React, { useEffect, useState } from 'react';
import { Json, newKey } from '../../api/ApiPort';
import { STATUS_KO, fmtDate, useLoad, useUi } from '../../app/context';
import { CanArt, ErrorLine, Loc, colorOf } from '../../ui/parts';
import { ChatGptCard } from '../ai/ChatGpt';

export function Inbox() {
  const { api, push, toast, refresh } = useUi();
  const jobs = useLoad(() => api.jobs(), []);
  const cands = useLoad(() => api.versionCandidates(), []);
  const [candBusy, setCandBusy] = useState<string | null>(null); // 처리 중인 후보(중복 클릭 막기)
  const decideCand = async (c: Json, decision: 'separate' | 'defer') => {
    if (candBusy) return;
    setCandBusy(c.id);
    try {
      await api.decideCandidate(c.id, decision);
      toast(decision === 'defer' ? '나중에 결정할 수 있도록 처리함에 남겼어요' : '별도 자료로 유지해요');
      cands.reload();
    } catch (e: any) {
      toast(`${decision === 'defer' ? '보류' : '처리'}하지 못했어요 · 다시 눌러 주세요${e?.body?.message ? ` (${e.body.message})` : ''}`);
    } finally { setCandBusy(null); }
  };
  const ai = useLoad(() => api.aiStatus(), []);
  const health = useLoad(() => api.health(), []);
  const items: Json[] = jobs.data?.items || [];
  const attention = items.filter((j) => !['succeeded'].includes(j.status));
  return (
    <div className="wrap">
      <div className="card col">
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <div><div className="sec" data-testid="ai-mode-title">{ai.data?.mode === 'chatgpt' ? 'GPT 판단: ChatGPT 구독' : '로컬 AI(Ollama)'} · {ai.data?.label}</div><div className="sub">{ai.data?.detail || ''} · 의미 검색: {ai.data?.semantic_search ? '켜짐(이 맥의 bge-m3 ONNX)' : ai.data?.semantic_index?.embedder_ready ? `색인 준비 중 ${ai.data.semantic_index.done}/${ai.data.semantic_index.total}` : '로컬 임베더 준비 중'}</div></div>
          <div className="row">
            {ai.data?.paused ? <button className="btn" onClick={async () => { await api.aiResume(); ai.reload(); }}>다시 시작</button> : <button className="btn" onClick={async () => { await api.aiPause(); ai.reload(); }}>일시 중지</button>}
          </div>
        </div>
        <div className="small muted">대기 중 AI 작업 {ai.data?.waiting_jobs ?? 0}개 · 대기 중 요청 {ai.data?.waiting_requests ?? 0}개. 모델이 멈추거나 인터넷이 끊겨도 원본 저장·키워드 검색·준비된 의미 검색·원문 열기·직접 정리는 계속 돼요.</div>
        {ai.data?.mode === 'chatgpt' && ai.data?.status !== 'ready' && <div className="row"><span className="small" role="alert">{ai.data?.detail}</span><button className="btn sm" data-testid="ai-retry-now" onClick={async () => { await api.aiRetryNow().catch(() => null); ai.reload(); jobs.reload(); }}>지금 다시 시도</button></div>}
        {(ai.data?.switched_jobs ?? 0) > 0 && (
          <div className="row" data-testid="ai-switched" style={{ background: 'rgba(0,0,0,.04)', padding: 8, borderRadius: 8 }}>
            <span className="small">방식을 바꾸기 전에 기다리던 AI 작업 {ai.data.switched_jobs}개가 멈춰 있어요(원본·이전 결과는 그대로).</span>
            <button className="btn sm pri" data-testid="ai-switched-requeue" onClick={async () => { await api.requeueSwitched(); ai.reload(); jobs.reload(); }}>{ai.data.mode === 'chatgpt' ? 'ChatGPT로 다시 처리' : '로컬 AI로 다시 처리'}</button>
          </div>
        )}
      </div>
      <ChatGptCard />
      <div className="card col">
        <div className="sec">확인이 필요한 자료 {attention.length}개</div>
        {attention.map((j) => (
          <div key={j.id} className="row" style={{ justifyContent: 'space-between', borderTop: '1px solid var(--rule2)', paddingTop: 8 }}>
            <button className="nm2" style={{ all: 'unset', cursor: 'pointer', fontWeight: 600 }} onClick={() => push({ t: 'detail', documentId: j.document_id })}>{j.title}</button>
            <span className="small">{j.stage} · {STATUS_KO[j.status] || j.status}{j.detail?.reason ? ` · ${j.detail.reason}` : ''}</span>
            {['retryable_error', 'paused'].includes(j.status) && <button className="btn sm" onClick={async () => { await api.retryJob(j.id); jobs.reload(); }}>다시 시도</button>}
          </div>
        ))}
        {!attention.length && <div className="empty">모두 처리됐어요</div>}
      </div>
      {cands.data?.items?.length > 0 && (
        <div className="card col">
          <div className="sec">수정본 후보 {cands.data.items.length}개</div>
          {cands.data.items.map((c: Json) => (
            <div key={c.id} className="col" style={{ borderTop: '1px solid var(--rule2)', paddingTop: 8 }}>
              <div><span data-testid="cand-names">{c.new.original_name || c.new.title} ↔ {c.old.original_name || c.old.title}</span> {c.state === 'deferred' && <span className="tag dash" data-testid="cand-deferred">보류됨</span>} <span className="small muted">단서: {c.clues.join(', ')}</span></div>
              <div className="row">
                <button className="btn sm pri" onClick={() => push({ t: 'revision', cid: c.id })}>변경점 보고 결정</button>
                <button className="btn sm" disabled={!!candBusy} onClick={() => decideCand(c, 'separate')}>별도 자료로 유지</button>
                {c.state !== 'deferred' && <button className="btn sm" disabled={!!candBusy} aria-busy={candBusy === c.id} data-testid="cand-defer" onClick={() => decideCand(c, 'defer')}>{candBusy === c.id ? '보류하는 중…' : '나중에 결정'}</button>}
              </div>
            </div>
          ))}
        </div>
      )}
      <details className="card"><summary>설정 · 백업과 복원</summary>
        <div className="col small" style={{ lineHeight: 1.6 }}>
          <div>상태: DB {health.data?.db} · 원본 볼륨 {health.data?.volume} · 워커 {health.data?.worker} · 남은 디스크 {health.data?.disk ? Math.round(health.data.disk.free_bytes / 1e9) + 'GB' : '-'}</div>
          <div>백업: 터미널에서 <code>./scripts/backup.sh</code> → <code>backups/날짜</code> 폴더에 DB 스냅샷·원본·해시 매니페스트가 생겨요. 임시 검색 입력과 저장하지 않은 공고, 모델 파일은 넣지 않아요.</div>
          <div>복원: <code>./scripts/restore.sh backups/날짜</code> — 빈 별도 폴더에 풀고 해시를 확인한 뒤에만 바꿔요. 실패하면 지금 자료실을 그대로 둬요. 복원 뒤 여기서 로컬 AI 상태를 다시 확인해 주세요.</div>
          <div>휴지통 자료를 영구 삭제해도, 그 전에 만든 백업에는 과거 사본이 남아 있어요.</div>
        </div>
      </details>
    </div>
  );
}

export function Trash() {
  const { api, toast, refresh } = useUi();
  const docs = useLoad(() => api.documents('trash'), []);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [emptyAsk, setEmptyAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const items: Json[] = docs.data?.items || [];
  const n = docs.data?.total ?? items.length;
  const empty = async () => {
    setBusy(true);
    try {
      const r = await api.emptyTrash();
      toast(r.failed ? `${r.purged}개를 영구 삭제했어요 · ${r.failed}개는 지우지 못했어요` : `${r.purged}개를 영구 삭제했어요`);
    } catch (e: any) { toast(e?.body?.message || '휴지통을 비우지 못했어요'); }
    finally { setBusy(false); setEmptyAsk(false); docs.reload(); refresh(); }
  };
  return (
    <div className="wrap">
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <div className="small muted">휴지통의 자료는 목록·검색·지도·추천에서 빠져요. 복원하면 필름통 소속과 메모가 함께 돌아와요.</div>
        <button className="btn sm" data-testid="empty-trash" disabled={!n || busy} onClick={() => setEmptyAsk(true)}>휴지통 비우기</button>
      </div>
      {emptyAsk && (
        <div role="alertdialog" aria-modal="true" aria-label="휴지통 비우기 확인" data-testid="empty-trash-dialog"
          style={{ position: 'fixed', inset: 0, background: 'rgba(32,33,36,.28)', display: 'grid', placeItems: 'center', zIndex: 200 }}>
          <div className="card col" style={{ width: 360, gap: 14 }}>
            <div style={{ fontWeight: 600 }}>휴지통의 파일 {n}개를 영구 삭제합니다. 복원할 수 없습니다.</div>
            <div className="small muted">선반에 있는 자료와, 그 자료가 함께 쓰는 원본 파일은 지우지 않아요.</div>
            <div className="row" style={{ justifyContent: 'flex-end' }}>
              <button className="btn" autoFocus disabled={busy} onClick={() => setEmptyAsk(false)}>취소</button>
              <button className="btn pri" disabled={busy} onClick={empty}>{busy ? '지우는 중…' : '영구 삭제'}</button>
            </div>
          </div>
        </div>
      )}
      {items.map((d) => (
        <div key={d.document_id} className="card row" style={{ justifyContent: 'space-between' }}>
          <div><div style={{ fontWeight: 600 }}>{d.title}</div><div className="small muted">휴지통으로 옮긴 때 {fmtDate(d.trashed_at)}</div></div>
          <div className="row">
            <button className="btn" onClick={async () => { await api.restore(d.document_id); toast('복원했어요 · 필름 소속과 메모도 함께 돌아왔어요'); docs.reload(); refresh(); }}>복원</button>
            {confirm === d.document_id ? (
              <><span className="small">원본·메모·연결을 지우고 되돌릴 수 없어요.</span><button className="btn pri" onClick={async () => { await api.purge(d.document_id); setConfirm(null); docs.reload(); toast('영구 삭제했어요'); }}>영구 삭제</button><button className="btn" onClick={() => setConfirm(null)}>취소</button></>
            ) : <button className="btn" onClick={() => setConfirm(d.document_id)}>영구 삭제…</button>}
          </div>
        </div>
      ))}
      {docs.data && !items.length && <div className="empty">휴지통이 비어 있어요</div>}
    </div>
  );
}

export function AllShelf() {
  const { api, openRoll, highlightRolls, toast, refresh } = useUi();
  const r = useLoad(() => api.rolls('all'), []);
  const items: Json[] = r.data?.items || [];
  const cols: Json[] = r.data?.collections || [];
  const legacy: Json[] = r.data?.legacy || [];
  const [busy, setBusy] = useState(false);
  const can = (c: Json) => (
    <button key={c.roll_id} className="card" data-testid={`shelf-${c.roll_id}`} style={{ cursor: 'pointer', textAlign: 'left', display: 'flex', flexDirection: 'column', gap: 10, alignItems: 'center' }} onClick={() => openRoll(c.roll_id)}>
      <div style={{ position: 'relative', width: 64, height: 96, fontSize: 6.4 }}><CanArt color={colorOf(c)} count={String(c.count).padStart(2, '0')} band={c.kind === 'system' ? '미분류' : 'INKWELL'} reco={highlightRolls.has(c.roll_id)} tongue={false} /></div>
      <div style={{ fontWeight: 600, textAlign: 'center' }}>{c.kind === 'system' ? `미분류 · ${c.count}개` : c.name}</div>
      <div className="small muted">{c.count}컷{c.last_captured_at ? ` · ${fmtDate(c.last_captured_at)}` : ''}</div>
    </button>
  );
  const grid = { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 24 } as const;
  return (
    <div className="wrap">
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <div className="small muted" data-testid="shelf-counts">기본 필름통 {items.filter((x) => x.kind !== 'system').length}개{(r.data?.unsorted_count || 0) > 0 ? ` · 미분류 ${r.data.unsorted_count}개` : ''} · 내 모음 {cols.length}개 · 서로 다른 자료 {r.data?.total_documents ?? 0}개</div>
        {/* 자동 소속만 다시 판단. 직접 옮긴 위치·내 모음·원본·버전·메모는 그대로 */}
        <button className="btn sm" disabled={busy} title="자료마다 사용 목적을 다시 판단해 7개 기본 필름통·미분류에 다시 놓아요. 직접 옮긴 위치와 내 모음, 원본·버전·메모는 바뀌지 않아요."
          onClick={async () => { setBusy(true); try { const x = await api.reclassifyAll(); toast(`자료 ${x.queued}개의 기본 위치를 다시 판단할게요 · 직접 옮긴 위치는 그대로예요`); } finally { setBusy(false); } }}>모든 자료 다시 분류</button>
      </div>
      <div className="sec">기본 필름통</div>
      <div style={grid}>{items.map(can)}</div>
      <div className="sec" style={{ marginTop: 16 }}>내 모음</div>
      {cols.length ? <div style={grid} data-testid="collections">{cols.map(can)}</div> : <div className="small muted">직접 만든 모음이 없어요 · ‘이동…’에서 새 모음을 만들 수 있어요</div>}
      <Conversion legacy={legacy} onDone={() => { r.reload(); refresh(); }} />
      <MergeFolders />
    </div>
  );
}

/** 기존 자료 전환: 예전 세부 주제 통 → 7개 기본 필름통·미분류. 기존 요약·태그·추출문으로 판단만 먼저(미리보기), 확인 후 적용. */
function Conversion({ legacy, onDone }: { legacy: Json[]; onDone: () => void }) {
  const { api, toast } = useUi();
  const p = useLoad(() => api.categoryConversion(), [legacy.length]);
  const [busy, setBusy] = useState(false);
  const d = p.data;
  if (!d || (d.converted && !legacy.length)) return null;
  return (
    <div className="card col" data-testid="conversion" style={{ gap: 8, marginTop: 16 }}>
      <div className="sec">기존 자료 전환 · 예전 자동 통 {d.legacy_rolls}개</div>
      <div className="small muted">예전 통 이름이 아니라 자료마다 기존 요약·태그·본문으로 사용 목적을 판단해요(재업로드·재분석 없음). 원본·버전·메모·직접 담은 소속·저장 요청은 그대로예요.</div>
      {d.pending > 0 && <div className="row"><span className="small">아직 판단하지 않은 자료 {d.pending}개</span><button className="btn sm" disabled={busy} data-testid="conversion-prepare" onClick={async () => { setBusy(true); try { await api.prepareConversion(); toast('기존 자료의 목적을 판단하는 중이에요 · 끝나면 예상 건수가 채워져요'); window.setTimeout(p.reload, 3000); } finally { setBusy(false); } }}>예상 건수 계산</button><button className="lnk small" onClick={p.reload}>새로고침</button></div>}
      <table className="small" data-testid="conversion-table"><tbody>
        {Object.entries(d.by_old_roll || {}).map(([old, m]: [string, any]) => <tr key={old}><td>{old}</td><td>→ {Object.entries(m).map(([k, n]) => `${k} ${n}`).join(' · ')}</td></tr>)}
      </tbody></table>
      <div className="small" data-testid="conversion-base">기본 위치별 자료 수(서로 다른 자료 {d.documents}개): {Object.entries(d.new_totals || {}).filter(([, n]) => (n as number) > 0).map(([k, n]) => `${k} ${n}`).join(' · ')}</div>
      <div className="small" data-testid="conversion-cuts">통별 예상 컷 수(여러 통에 직접 담은 자료는 통마다 1컷): {Object.entries(d.roll_cuts || {}).filter(([, n]) => (n as number) > 0).map(([k, n]) => `${k} ${n}컷`).join(' · ') || '없음'}{d.unsorted_documents ? ` · 미분류 ${d.unsorted_documents}개` : ''}{d.legacy_to_collections?.length ? ` · 직접 담은 자료가 있는 예전 통 ${d.legacy_to_collections.length}개는 내 모음으로 남김` : ''}</div>
      <div className="row"><button className="btn sm pri" disabled={busy || d.pending > 0} data-testid="conversion-apply" onClick={async () => {
        setBusy(true);
        try { const x = await api.applyConversion(d.signature); toast(`전환했어요 · 내 모음으로 남긴 예전 통 ${x.to_collections}개`); onDone(); } catch (e: any) { toast(`${e?.body?.message || '전환하지 못했어요'} · 최신 예상치를 다시 보여드려요`); p.reload(); } finally { setBusy(false); }
      }}>이 예상대로 전환</button></div>
    </div>
  );
}

/**
 * 예전에 폴더째 올려 낱개 자료로 흩어진 것을 폴더 카드 하나로 묶기(업로드 기록으로 확인된 자료만).
 * 묶은 자료는 지우지 않고 숨긴다(원본·메모 보존, 폴더 카드에서 '낱개 자료로 되돌리기' 가능). 확실하지 않은 자료는 이유와 함께 남겨 둔다.
 */
function MergeFolders() {
  const { api, toast, refresh, push } = useUi();
  const c = useLoad(() => api.mergeCandidates(), []);
  const [ask, setAsk] = useState<Json | null>(null);
  const [busy, setBusy] = useState(false);
  const items: Json[] = c.data?.items || [];
  if (!items.length) return null;
  return (
    <div className="card col" data-testid="merge-folders" style={{ gap: 8 }}>
      <div className="sec">폴더째 올렸던 자료 묶기</div>
      <div className="small muted">예전에 폴더를 올려 파일마다 낱개 자료가 된 것을, 업로드 기록(같은 업로드 요청 · 같은 루트 폴더 경로)으로 확인해 폴더 카드 하나로 묶어요. 지우지 않고 숨기는 거라 원본·메모가 그대로이고, 되돌릴 수 있어요.</div>
      {items.map((g) => (
        <div key={g.root} className="col" style={{ gap: 4, borderTop: '1px solid rgba(0,0,0,.06)', paddingTop: 8 }}>
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <div><b>📁 {g.root}</b> <span className="small muted">· 묶을 수 있는 자료 {g.mergeable.toLocaleString()}개(경로 {g.files.toLocaleString()}개) · 업로드 {g.requests.length}번 ({g.requests.map((r: Json) => fmtDate(r.first)).join(', ')}){g.notes ? ` · 메모 ${g.notes}개 보존` : ''}</span></div>
            <button className="btn sm pri" disabled={!g.mergeable || busy} onClick={() => setAsk(g)}>폴더 카드로 묶기</button>
          </div>
          {g.unclear_count > 0 && <details className="small"><summary>묶지 않을 자료 {g.unclear_count}개 · 확인할 정보가 부족해요</summary>
            {g.unclear.map((u: Json) => <div key={u.document_id}><b>{u.title}</b>{u.paths?.length ? ` (${u.paths.join(', ')})` : ''} — {u.reason}</div>)}
            {g.unclear_count > g.unclear.length && <div className="muted">… 외 {g.unclear_count - g.unclear.length}개</div>}
          </details>}
        </div>
      ))}
      {ask && (
        <div role="alertdialog" aria-modal="true" aria-label="폴더로 묶기 확인" data-testid="merge-dialog"
          style={{ position: 'fixed', inset: 0, background: 'rgba(32,33,36,.28)', display: 'grid', placeItems: 'center', zIndex: 200 }}>
          <div className="card col" style={{ width: 400, gap: 14 }}>
            <div style={{ fontWeight: 600 }}>자료 {ask.mergeable.toLocaleString()}개를 폴더 카드 ‘{ask.root}’ 하나로 묶을까요?</div>
            <div className="small muted">자료는 지우지 않고 메인·선반·검색에서 숨겨요. 원본·메모는 그대로이고, 낱개 분석 작업은 멈춰요. 폴더 카드에서 ‘낱개 자료로 되돌리기’로 되돌릴 수 있어요.{ask.unclear_count ? ` 확실하지 않은 ${ask.unclear_count}개는 그대로 둬요.` : ''}</div>
            <div className="row" style={{ justifyContent: 'flex-end' }}>
              <button className="btn" autoFocus disabled={busy} onClick={() => setAsk(null)}>취소</button>
              <button className="btn pri" disabled={busy} onClick={async () => {
                setBusy(true);
                try {
                  const r = await api.mergeFolder(ask.root, ask.requests.map((x: Json) => x.request_id));
                  toast(`폴더 카드 ‘${ask.root}’로 ${r.folded.toLocaleString()}개를 묶었어요`, { label: '열기', run: () => push({ t: 'detail', documentId: r.document_id }) });
                  setAsk(null); c.reload(); refresh();
                } catch (e: any) { toast(e?.body?.message || '묶지 못했어요'); } finally { setBusy(false); }
              }}>{busy ? '묶는 중…' : '묶기'}</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export function CaptureSearch() {
  const { api, push, toast } = useUi();
  const [qid, setQid] = useState<string | null>(null);
  const [res, setRes] = useState<Json | null>(null);
  const [err, setErr] = useState<Json | null>(null);
  const [text, setText] = useState('');
  const [promoteKey] = useState(newKey());
  useEffect(() => () => { if (qid) api.closeQueryInput(qid).catch(() => undefined); }, [qid, api]); // 닫으면 즉시 삭제
  const start = async (file: File | null, t?: string) => {
    setErr(null);
    try {
      const q = await api.createQueryInput(file, t);
      setQid(q.query_input_id);
      setRes(await api.searchQueryInput(q.query_input_id));
    } catch (e: any) { setErr(e?.body); }
  };
  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const f = Array.from(e.clipboardData?.files || [])[0];
      if (f) { e.preventDefault(); start(f); }
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  });
  const sec = (k: string, title: string) => {
    const hs: Json[] = res?.sections?.[k] || [];
    return (
      <div className="card col">
        <div className="sec">{title} <span className="small muted">{hs.length}</span></div>
        {hs.map((h) => (
          <div key={h.document_id + h.version_id} className="row" style={{ borderTop: '1px solid var(--rule2)', paddingTop: 8 }}>
            <button className="nm2" style={{ all: 'unset', cursor: 'pointer', fontWeight: 600 }} onClick={() => push({ t: 'detail', documentId: h.document_id, versionId: h.version_id })}>{h.title}</button>
            {h.old_version && <span className="tag dash">옛 버전 · 최신본은 따로</span>}
            {h.note && <span className="tag">{h.note}</span>}
            {h.evidence?.[0] && <><span className="ev small">{h.evidence[0].quote.slice(0, 80)}</span><Loc ev={h.evidence[0]} title={h.title} /></>}
            {h.identity && <span className="small">업체 확인: {h.identity.entity} ({h.identity.basis}) {h.identity.documents.map((d: Json) => <button key={d.document_id} className="lnk small" onClick={() => push({ t: 'detail', documentId: d.document_id })}>{d.title}</button>)}</span>}
            {k === 'visual' && !h.identity && <span className="small muted">시각적으로 비슷할 뿐 같은 업체인지는 확인하지 못했어요</span>}
          </div>
        ))}
        {!hs.length && <div className="small muted">후보 없음</div>}
      </div>
    );
  };
  return (
    <div className="wrap">
      <div className="card col">
        <div className="sec">캡처·표 일부로 찾기 — 저장되지 않아요</div>
        <div className="small muted">이미지를 붙여넣거나(⌘V) 파일을 고르거나, 표 한 줄을 붙여넣으세요. 닫으면 바로 지우고, 늦어도 1시간 뒤 정리해요.</div>
        <div className="row"><input type="file" onChange={(e) => e.target.files?.[0] && start(e.target.files[0])} /></div>
        <textarea className="inp" rows={3} placeholder="예: 무선 마이크 대여	2대	350,000원" value={text} onChange={(e) => setText(e.target.value)} />
        <div className="row"><button className="btn pri" disabled={!text.trim()} onClick={() => start(null, text)}>표 조각으로 찾기</button>
          {qid && <button className="btn" onClick={async () => { try { const r = await api.promoteQueryInput(qid, promoteKey); toast(r.status === 'existing' ? '이미 저장했어요' : '자료실에 저장했어요'); } catch (e: any) { toast(e?.body?.message || '다시 첨부해 주세요'); } }}>자료실에도 저장</button>}
        </div>
      </div>
      <ErrorLine error={err} />
      {res && <>{sec('source_candidate', '동일 파일·원본 후보')}{sec('related', '내용이 관련된 자료')}{sec('visual', '시각적으로 유사')}</>}
    </div>
  );
}
