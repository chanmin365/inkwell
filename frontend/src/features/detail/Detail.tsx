/** 자료 상세 · 원문 보기(형식별 위치 강조) · 버전 비교. 원문 보기는 근거가 가리키는 그 버전을 연다. */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { Json } from '../../api/ApiPort';
import { STATUS_KO, fmtDate, useLoad, useUi } from '../../app/context';
import { CLASSIFY_LABEL, CoverageNote, ErrorLine, Loc, SummaryBlock } from '../../ui/parts';
import { FolderView } from './FolderView';

export function Detail({ documentId, versionId, path }: { documentId: string; versionId?: string; path?: string }) {
  const ui = useUi();
  const { api, toast, refresh, pop, openOriginal, push, openRoll } = ui;
  const d = useLoad(() => api.document(documentId, true), [documentId]); // 열어 둔 자료의 요약을 먼저(boost)
  useEffect(() => { // 요약·분석이 끝날 때까지 2초마다 다시 읽기
    const busy = d.data && (['queued', 'running'].includes(d.data.summary_state) || d.data.analysis_pending);
    if (!busy) return;
    const t = window.setTimeout(d.reload, 2000);
    return () => window.clearTimeout(t);
  }, [d.data]);
  const [title, setTitle] = useState<string | null>(null);
  const [alias, setAlias] = useState('');
  const [memo, setMemo] = useState<string | null>(null);
  const [part, setPart] = useState('');
  const [pickRev, setPickRev] = useState(false); // ‘이미 올린 자료 선택’ 패널
  const revRef = useRef<HTMLInputElement>(null);
  if (d.error) return <div className="wrap"><ErrorLine error={d.error} /></div>;
  const doc = d.data;
  if (!doc) return null;
  if (doc.kind === 'folder') return <FolderView doc={doc} path={path} />; // 폴더 카드: 원래 구조로 탐색
  const vid = versionId || doc.current_version_id;
  const p = doc.profile;
  // ‘수정본 추가’: 새 파일을 이 문서와 비교할 후보로 보관하고 바로 변경점 화면을 연다(같은 바이트면 기존 중복 처리)
  const addRevision = async (file: File) => {
    try {
      const r = (await api.addRevision(documentId, file)).items?.[0];
      if (!r || r.status === 'failed') { toast(r?.message || '수정본을 올리지 못했어요'); return; }
      if (r.status === 'existing' || !r.version_id || r.document_id === documentId) { toast(r.document_id === documentId ? '이 문서에 이미 있는 같은 파일이에요(중복)' : '같은 파일이 이미 다른 자료로 있어요'); if (r.document_id !== documentId) push({ t: 'detail', documentId: r.document_id }); return; }
      const c = (await api.versionCandidates([r.document_id])).items.find((x: Json) => x.new.version_id === r.version_id && x.old.document_id === documentId);
      if (c) push({ t: 'revision', cid: c.id }); else toast('새 파일로 보관했어요');
    } catch (e: any) { toast(e?.body?.message || '수정본을 올리지 못했어요'); }
  };
  const pickRevision = async (otherId: string) => {
    try { const r = await api.linkRevision(documentId, otherId); setPickRev(false); push({ t: 'revision', cid: r.id }); }
    catch (e: any) { toast(e?.body?.message || '수정본으로 잇지 못했어요'); }
  };
  const save = async (body: Json) => {
    try { await api.patchDocument(documentId, { expected_revision: doc.revision, ...body }); d.reload(); refresh(); }
    catch (e: any) { toast(e?.body?.message || '저장하지 못했어요'); if (e?.status === 409) d.reload(); }
  };
  return (
    <div className="wrap">
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <div>
          {title === null ? <div className="row"><span style={{ fontSize: 22, fontWeight: 600 }}>{doc.title}</span><button className="lnk small" onClick={() => setTitle(doc.title)}>제목 고치기</button></div>
            : <div className="row"><input className="inp" value={title} onChange={(e) => setTitle(e.target.value)} /><button className="btn sm pri" onClick={() => { save({ title }); setTitle(null); }}>저장</button><button className="btn sm" onClick={() => setTitle(null)}>취소</button></div>}
          <div className="small muted" data-testid="doc-extract-status">원본 보관됨 · {doc.text_status === 'unsupported' ? (/지원 범위 밖|지원하지 않는 형식/.test(doc.coverage?.reason || '') ? '지원 범위 밖 형식' : '본문 추출 불가') : `본문 ${STATUS_KO[doc.text_status] || doc.text_status}`}{doc.text_status === 'unsupported' ? ' · AI 분석 없음(본문 없음)' : ` · AI ${STATUS_KO[doc.ai_status] || doc.ai_status}`}{doc.coverage?.reason ? ` · ${doc.coverage.reason}` : ''}</div>
          <CoverageNote cov={doc.coverage} />
        </div>
        <div className="row">
          <button className="btn pri" onClick={() => openOriginal(vid, undefined, doc.title)}>원문 열기</button>
          <a className="btn" href={api.originalUrl(vid, true)}>원본 내려받기</a>
          <button className="btn" onClick={() => revRef.current?.click()}>수정본 추가</button>
          <button className="btn" data-testid="rev-pick-open" onClick={() => setPickRev((x) => !x)}>이미 올린 자료 선택</button>
          <input ref={revRef} type="file" style={{ display: 'none' }} aria-label="수정본 파일 고르기" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; if (f) addRevision(f); }} />
          <button className="btn" onClick={() => push({ t: 'map', root: documentId })}>지도에서 보기</button>
          <button className="btn" onClick={async () => { await api.trash(documentId); toast('휴지통으로 옮겼어요', { label: '복원', run: async () => { await api.restore(documentId); refresh(); } }); refresh(); pop(); }}>휴지통</button>
        </div>
      </div>
      {pickRev && <RevisionPicker currentId={documentId} onPick={pickRevision} onClose={() => setPickRev(false)} />}
      {(doc.version_candidates || []).length > 0 && <div className="card row" data-testid="rev-cands">수정본 후보 {doc.version_candidates.length}개 · {doc.version_candidates.map((c: Json) => <button key={c.id} className="btn sm pri" onClick={() => push({ t: 'revision', cid: c.id })}>변경점 보고 결정</button>)}</div>}
      {versionId && versionId !== doc.current_version_id && <div className="empty">옛 버전을 보고 있어요 · <button className="lnk" onClick={() => push({ t: 'detail', documentId })}>최신본으로</button></div>}
      <div className="card col">
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <div className="lbl">요약</div>
          <div className="row">
            {doc.category && (doc.category.roll_id || doc.category.decision?.status !== 'failed' || doc.category.decision?.reason) && <span className="tag" data-testid="doc-category" title={doc.category.decision?.reason || ''}>기본 위치 · {doc.category.name}{doc.category.by_user ? '(직접 정함)' : doc.category.roll_id ? '(자동)' : ''}</span>}
            {doc.category?.decision?.reason && !doc.category.by_user && <span className="small muted" data-testid="doc-category-reason">{doc.category.decision.reason}</span>}
            {(() => {
              // 재분류 상태(2026-12-10 CAT20-02): 연결 대기 / 재시도 예정 / 재시도 종료. 실패해도 마지막 성공 판단·근거·자동 소속은 유지
              const dc = doc.category?.decision;
              if (!dc || (!dc.retry_kind && !dc.refreshing)) return null;
              const kept = dc.status !== 'failed' ? ' · 이전 판단 유지' : '';
              const text = dc.retry_kind === 'waiting' ? `${dc.retry_error || '연결 대기'}${kept}`
                : dc.retry_kind === 'retrying' ? `다시 분류 재시도 예정(${dc.retry_attempts}/${dc.max_tries}회 실패) · ${dc.retry_error}${kept}`
                : dc.retry_kind === 'failed' ? `${kept ? '다시 분류 실패' : '분류 실패'} · ${dc.retry_error}${kept}`
                : `다시 분류 대기${kept}`;
              return <>
                <span className="tag dash" data-testid="doc-category-retry" data-kind={dc.retry_kind || 'refreshing'} title="새 판단이 성공할 때까지 지금 위치와 근거를 그대로 둬요">{text}</span>
                {dc.retry_kind === 'failed' && <button className="btn sm" data-testid="category-retry" onClick={async () => { await api.reanalyze(documentId, 'category'); toast('이 자료의 분류만 다시 판단할게요 · 직접 담은 위치와 뺀 소속은 그대로예요'); d.reload(); }}>이 자료만 다시 분류</button>}
              </>;
            })()}
            {doc.classify_state !== 'sorted' && <span className="tag dash" data-testid="classify-state">{CLASSIFY_LABEL[doc.classify_state]}</span>}
            {['unsorted', 'failed'].includes(doc.classify_state) && <button className="btn sm" onClick={async () => { await api.reanalyze(documentId, 'classify'); toast('다시 분석해 분류할게요 · 직접 확정하거나 뺀 소속은 그대로예요'); d.reload(); }}>{doc.classify_state === 'failed' ? '재시도' : '다시 분류'}</button>}
            <button className="btn sm" onClick={async () => { await api.reanalyze(documentId, 'summary'); toast('요약을 다시 만들게요'); d.reload(); }}>요약 다시 만들기</button>
          </div>
        </div>
        <SummaryBlock d={doc} />
        {p?.summary_evidence?.filter(Boolean).length > 0 && <div className="row small">근거 {p.summary_evidence.filter(Boolean).map((e: Json, i: number) => <Loc key={i} ev={e} />)}</div>}
        <div className="row">{(doc.rolls || []).map((r: Json) => <button key={r.id} className="chip" onClick={() => openRoll(r.id, documentId)}>{r.name}{r.state === 'confirmed' ? ' · 확정' : ''}</button>)}</div>
        {/* 대표 주제 하나(필름통 기준) + 세부 주제 태그(통을 만들지 않고 검색어로 씀). 태그를 누르면 그 낱말로 검색 */}
        {p?.topics?.length > 0 && (() => {
          const main = p.topics.find((t: Json) => t.main);
          const rest = p.topics.filter((t: Json) => !t.main);
          return (
            <div className="row small" data-testid="doc-topics">
              {main && <span className="row" style={{ gap: 6, minWidth: 0 }} data-testid="main-topic"><span className="tag">대표 주제 · {main.name}</span>{main.evidence && <span className="muted topic-ev">원문 근거 <Loc ev={main.evidence} /></span>}</span>}
              {rest.map((t: Json, i: number) => <button key={i} className="chip" title="이 세부 주제로 검색" onClick={() => push({ t: 'search', query: t.name })}>#{t.name}</button>)}
            </div>
          );
        })()}
      </div>
      <div className="grid2">
        <div className="card col">
          <div className="sec">내 참여</div>
          <div className="small">판정: {p ? ({ own: '내 작업', review: '확인 후보', reference: '참고 자료' } as Json)[p.ownership] : '분석 대기'} {p?.ownership_evidence && <Loc ev={p.ownership_evidence} />}</div>
          {doc.participation && !doc.participation.revoked && <div className="small">내 확인: {doc.participation.confirmed ? '참여함' : '내 작업 아님'} · {doc.participation.note} <button className="lnk small" onClick={async () => { await api.portfolioEvidence(doc.current_version_id, { revoke: true }); d.reload(); refresh(); }}>철회</button></div>}
          <div className="row"><input className="inp" style={{ flex: 1 }} placeholder="내가 맡은 부분(근거 메모)" value={part} onChange={(e) => setPart(e.target.value)} />
            <button className="btn sm" disabled={!part.trim()} onClick={async () => { await api.portfolioEvidence(doc.current_version_id, { confirmed: true, note: part }); setPart(''); d.reload(); refresh(); }}>참여 확인</button>
            <button className="btn sm" onClick={async () => { await api.portfolioEvidence(doc.current_version_id, { confirmed: false, note: '내 작업 아님' }); d.reload(); refresh(); }}>내 작업 아님</button></div>
          {p && <details><summary>추출한 기술·역할·주제</summary>
            {p.skills.map((s: Json, i: number) => <div key={i} className="small">{s.name} · {s.status === 'used' ? '사용' : s.status === 'considered' ? '도입 검토' : '다른 사람 담당'}{s.mine === false ? ' · 내 담당 아님' : s.mine ? ' · 내 담당' : ''} {s.evidence && <Loc ev={s.evidence} />}</div>)}
            {p.roles.map((r: Json, i: number) => <div key={i} className="small">역할 {r.name} {r.evidence && <Loc ev={r.evidence} />}</div>)}
            {p.topics.map((t: Json, i: number) => <div key={i} className="small">주제 {t.name} {t.evidence && <Loc ev={t.evidence} />}</div>)}
          </details>}
        </div>
        <div className="card col">
          <div className="sec">개인 검색어</div>
          <div className="small muted">이 자료에만 붙어요. 다른 파일로 퍼지지 않아요.</div>
          <div className="row">{(doc.aliases || []).map((a: Json) => <span key={a.id} className="fchip"><button>{a.term}</button><button aria-label={`${a.term} 지우기`} onClick={async () => { await api.deleteAlias(a.id); d.reload(); }}>×</button></span>)}</div>
          <div className="row"><input className="inp" style={{ flex: 1 }} value={alias} onChange={(e) => setAlias(e.target.value)} placeholder="예: 분홍색 상자" /><button className="btn sm" disabled={!alias.trim()} onClick={async () => { await api.addAlias(documentId, alias); setAlias(''); d.reload(); }}>이 표현을 개인 검색어로 저장</button></div>
        </div>
      </div>
      {doc.kind === 'memo' && (
        <div className="card col">
          <div className="sec">자유 메모 본문</div>
          {memo === null ? <button className="btn sm" style={{ alignSelf: 'flex-start' }} onClick={async () => { const s = await api.segments(doc.current_version_id); setMemo(s.body_text || s.segments.map((x: Json) => x.text).join('\n\n')); }}>본문 고치기(새 버전으로 보관)</button>
            : <><textarea className="inp" rows={6} value={memo} onChange={(e) => setMemo(e.target.value)} /><div className="row"><button className="btn sm pri" onClick={() => { save({ body: memo }); setMemo(null); }}>저장</button><button className="btn sm" onClick={() => setMemo(null)}>취소</button></div></>}
        </div>
      )}
      <details className="card" open={doc.versions.length > 1}><summary>버전 {doc.versions.length}개 · 수집 이력 {doc.captures.length}건</summary>
        <table className="tbl"><thead><tr><th>버전</th><th>원래 이름</th><th>만든 때</th><th>발행일</th><th></th></tr></thead><tbody>
          {doc.versions.map((v: Json) => (
            <tr key={v.version_id}><td className="mono small">{v.version_id === doc.current_version_id ? '현재 ' : ''}{v.version_id.slice(-6)}</td><td>{v.original_name || '-'}</td><td>{fmtDate(v.created_at)}</td><td>{v.issued_at || '-'}</td>
              <td className="row"><button className="btn sm" onClick={() => openOriginal(v.version_id, undefined, doc.title)}>이 버전 원문</button>
                {v.version_id !== doc.current_version_id && <button className="btn sm" onClick={() => push({ t: 'compare', left: v.version_id, right: doc.current_version_id })}>현재와 비교</button>}
                {doc.versions.length > 1 && <button className="btn sm" onClick={async () => { await api.detach(v.version_id); toast('버전을 분리했어요 · 메모와 이력은 그대로예요'); d.reload(); refresh(); }}>분리</button>}
                {v.version_id !== doc.current_version_id && <button className="btn sm" data-testid="trash-version" onClick={async () => {
                  try { const r = await api.trashVersion(v.version_id); toast('이 버전만 휴지통으로 옮겼어요 · 최신본은 그대로예요', { label: '복원', run: async () => { await api.restore(r.trash_document_id); d.reload(); refresh(); } }); d.reload(); refresh(); }
                  catch (e: any) { toast(e?.body?.message || '옮기지 못했어요'); }
                }}>이 버전만 휴지통</button>}</td></tr>
          ))}</tbody></table>
        {doc.captures.map((c: Json) => <div key={c.id} className="small muted">{fmtDate(c.captured_at)} · {c.channel} · {c.source_path || c.original_name || c.url || ''}{c.note ? ` · “${c.note.slice(0, 40)}”` : ''}</div>)}
      </details>
    </div>
  );
}

/** 원문 보기: 형식별 Locator를 강조한다. 메모(Annotation)는 이 버전에 붙는다. */
export function Viewer() {
  const ui = useUi();
  const { api, viewer, closeViewer, toast } = ui;
  const [data, setData] = useState<Json | null>(null);
  const [err, setErr] = useState<Json | null>(null);
  const [page, setPage] = useState(1);
  const [note, setNote] = useState('');
  const [fix, setFix] = useState<{ id: string; value: string; rev?: number } | null>(null);
  const hlRef = useRef<HTMLDivElement>(null);
  const loc = viewer?.locator || {};
  useEffect(() => {
    if (!viewer) return;
    let alive = true; // 다른 버전으로 빨리 바꾸면 늦게 온 이전 응답은 버린다(마지막 선택만 표시)
    setData(null); setErr(null);
    api.segments(viewer.versionId).then((d) => {
      if (!alive) return;
      setData(d);
      const seg = d.segments.find((s: Json) => s.segment_id === loc.segment_id);
      setPage(loc.page || seg?.locator?.page || 1);
    }).catch((e) => { if (alive) setErr(e?.body || { message: '원문을 불러오지 못했어요' }); });
    return () => { alive = false; };
  }, [viewer?.versionId, loc.segment_id, loc.cell]);
  useEffect(() => { hlRef.current?.scrollIntoView({ block: 'center' }); }, [data]);
  if (!viewer) return null;
  // 상태: 불러오는 중 / 실패 / 실제 빈 본문 / 정상 — 응답 전에는 빈 본문 안내를 띄우지 않는다
  const phase = err ? 'error' : !data ? 'loading' : (data.segments || []).length ? 'ok' : 'empty';
  const segs: Json[] = data?.segments || [];
  const fmt = data?.version?.format;
  const target = segs.find((s) => s.segment_id === loc.segment_id) || (loc.range ? segs.find((s) => s.locator?.range === loc.range && s.locator?.sheet === loc.sheet) : null);
  const isHl = (s: Json) => target && s.segment_id === target.segment_id;
  const rect = (loc.rect || target?.locator?.rect) as number[] | undefined;
  const segLine = (s: Json) => (
    <div key={s.segment_id} ref={isHl(s) ? hlRef : undefined} className={isHl(s) ? 'hl' : ''} style={{ padding: '4px 6px', margin: '2px 0' }}>
      <span className="mono small muted" style={{ marginRight: 8 }}>{s.label}</span>
      <span style={{ whiteSpace: 'pre-wrap' }}>{s.corrected ?? s.text}</span>{s.corrected && <span className="tag dash" style={{ marginLeft: 6 }}>교정값 · 원문: {s.text.slice(0, 30)}</span>}
      <button className="lnk small" style={{ marginLeft: 8 }} onClick={() => setFix({ id: s.segment_id, value: s.corrected ?? s.text, rev: s.override_revision })}>교정</button>
    </div>
  );
  let body: React.ReactNode = null;
  if (fmt === 'pdf') {
    const pages = Math.max(1, ...segs.map((s) => s.locator?.page || 1), data?.version?.coverage?.pages || 1);
    const onPage = segs.filter((s) => s.locator?.page === page);
    body = (
      <div className="col">
        <div className="row"><button className="btn sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>이전 쪽</button><span className="mono small">p.{page} / {pages}</span><button className="btn sm" disabled={page >= pages} onClick={() => setPage(page + 1)}>다음 쪽</button></div>
        <div className="pagebox"><img src={api.pageUrl(viewer.versionId, page)} alt={`${page}쪽`} />
          {rect && (target?.locator?.page || loc.page) === page && <div ref={hlRef} className="rect" style={{ left: `${rect[0] * 100}%`, top: `${rect[1] * 100}%`, width: `${(rect[2] - rect[0]) * 100}%`, height: `${(rect[3] - rect[1]) * 100}%` }} />}
        </div>
        <details><summary>이 쪽에서 추출한 글자</summary>{onPage.map(segLine)}</details>
      </div>
    );
  } else if (fmt === 'image') {
    body = (
      <div className="col"><div className="pagebox"><img src={api.originalUrl(viewer.versionId)} alt="원본 이미지" />
        {rect && <div ref={hlRef} className="rect" style={{ left: `${rect[0] * 100}%`, top: `${rect[1] * 100}%`, width: `${(rect[2] - rect[0]) * 100}%`, height: `${(rect[3] - rect[1]) * 100}%` }} />}</div>
        <details open><summary>OCR 글자(교정 가능)</summary>{segs.map(segLine)}</details></div>
    );
  } else if (fmt === 'xlsx' || fmt === 'csv') {
    const sheets = [...new Set(segs.map((s) => s.locator?.sheet))];
    body = sheets.map((sh) => (
      <div key={sh} className="col"><div className="lbl">시트 {sh}</div>
        <table className="tbl"><tbody>{segs.filter((s) => s.locator?.sheet === sh).map((s) => (
          <tr key={s.segment_id} ref={isHl(s) ? (hlRef as any) : undefined} className={isHl(s) ? 'hl' : ''}><td className="mono small muted">{s.label}</td>
            {(s.cells?.cells || s.text.split(' | ').map((t: string) => ({ display: t }))).map((c: Json, i: number) => <td key={i} className={isHl(s) && loc.cell && `${c.col}${s.cells?.row}` === loc.cell ? 'cellhl' : undefined} title={c.formula ? `수식 ${c.raw}` : undefined}>{c.display}</td>)}</tr>
        ))}</tbody></table></div>
    ));
  } else if (fmt === 'code') {
    body = <div className="codeview">{segs.map((s) => <div key={s.segment_id} ref={isHl(s) ? hlRef : undefined} className={isHl(s) ? 'hl' : ''}><span className="ln">{s.locator.line_start}</span>{s.text}</div>)}</div>;
  } else {
    body = (
      <div className="col">
        {fmt === 'url' && <div className="small">저장 시점 사본이에요 · <a className="lnk" href={data?.version?.source_id} target="_blank" rel="noreferrer noopener">현재 외부 페이지 열기</a></div>}
        {segs.map(segLine)}
        {phase === 'empty' && <div className="empty">{data?.version?.coverage?.reason || '추출한 본문이 없어요'} · 원본을 내려받아 확인할 수 있어요</div>}
      </div>
    );
  }
  return (
    <div className="overlay" onClick={(e) => e.target === e.currentTarget && closeViewer()}>
      <div className="viewer" role="dialog" aria-label="원문 보기">
        <header>
          <div><div style={{ fontWeight: 600 }}>{viewer.title || '원문'}</div><div className="small muted mono">버전 {viewer.versionId.slice(-6)}{target ? ` · ${target.label}` : ''}</div></div>
          <div className="row"><a className="btn sm" href={api.originalUrl(viewer.versionId, true)}>원본 내려받기</a><button className="btn sm" onClick={closeViewer}>닫기 · Esc</button></div>
        </header>
        <div className="body">
          {phase === 'loading' && <div className="empty" data-testid="viewer-loading" role="status">원문을 불러오는 중…</div>}
          {phase === 'error' && <div className="empty" data-testid="viewer-error">원문을 불러오지 못했어요 · 닫았다가 다시 열거나 원본을 내려받아 확인해 주세요</div>}
          <ErrorLine error={err} />
          {data?.relocation_needed?.length > 0 && <div className="empty">위치 재확인 필요: 다시 추출한 뒤 예전 교정 {data.relocation_needed.length}건의 자리를 찾지 못했어요 · 예전 발췌 “{data.relocation_needed[0].original?.slice(0, 40)}”</div>}
          {body}
        </div>
        <footer style={{ borderTop: '1px solid var(--rule2)', padding: 12 }} className="col">
          {fix && <div className="row"><input className="inp" style={{ flex: 1 }} value={fix.value} onChange={(e) => setFix({ ...fix, value: e.target.value })} /><button className="btn sm pri" onClick={async () => { try { await api.override(viewer.versionId, fix.id, fix.value, fix.rev ?? null); setFix(null); setData(await api.segments(viewer.versionId)); toast('교정했어요 · 바로 검색돼요'); } catch (e: any) { toast(e?.body?.message || '저장하지 못했어요'); } }}>교정 저장</button><button className="btn sm" onClick={() => setFix(null)}>취소</button></div>}
          <div className="row">{(data?.annotations || []).map((a: Json) => <span key={a.id} className="chip">메모 · {a.body}</span>)}</div>
          <div className="row"><input className="inp" style={{ flex: 1 }} placeholder={target ? `‘${target.label}’에 메모` : '이 버전에 메모'} value={note} onChange={(e) => setNote(e.target.value)} />
            <button className="btn sm" disabled={!note.trim()} onClick={async () => { await api.annotate(viewer.versionId, note, target?.segment_id); setNote(''); setData(await api.segments(viewer.versionId)); }}>메모 남기기</button></div>
        </footer>
      </div>
    </div>
  );
}

const PAGE = 60;
/** 변경점 목록(후보 비교·‘현재와 비교’ 공용): 60개씩 더 보기, 범위·전체 건수 표시. 버전 쌍(resetKey)이 바뀌면 처음 범위로. */
export function ChangeList({ changes, resetKey, leftName, rightName, onLeft, onRight }: { changes: Json[]; resetKey: string; leftName: string; rightName: string; onLeft: (loc: Json) => void; onRight: (loc: Json) => void }) {
  const [shown, setShown] = useState(PAGE);
  useEffect(() => setShown(PAGE), [resetKey]);
  const n = Math.min(shown, changes.length);
  return (
    <div className="col" data-testid="change-list">
      {changes.slice(0, n).map((x: Json, i: number) => (
        <div key={i} className="row" data-testid="change" style={{ justifyContent: 'space-between', borderTop: '1px solid var(--rule2)', paddingTop: 6 }}>
          <span><span className="small muted mono">{i + 1}.</span> <span className="tag" data-kind={x.kind}>{x.kind === 'added' ? `${rightName}에 추가` : x.kind === 'removed' ? `${leftName}에서 삭제` : x.kind === 'moved' ? '이동' : x.moved ? '이동+수정' : '수정'}</span> {x.text}{x.ambiguous && <span className="small" data-testid="change-ambiguous"> <span className="tag dash">대응 모호</span> {x.ambiguous}</span>}</span>
          <span className="row">{x.left && <button className="btn sm" onClick={() => onLeft(x.left)}>{leftName} · {x.left.label}</button>}{x.right && <button className="btn sm" onClick={() => onRight(x.right)}>{rightName} · {x.right.label}</button>}</span>
        </div>
      ))}
      {changes.length > PAGE && (
        <div className="row small" data-testid="change-range">
          <span>{changes.length}개 중 {n}개 표시</span>
          {n < changes.length && <><button className="btn sm" data-testid="change-more" onClick={() => setShown((x) => x + PAGE)}>{Math.min(PAGE, changes.length - n)}개 더 보기</button><button className="lnk small" onClick={() => setShown(changes.length)}>모두 보기</button></>}
        </div>
      )}
    </div>
  );
}

export function Compare({ left, right }: { left: string; right: string }) {
  const { api, openOriginal } = useUi();
  const c = useLoad(() => api.compare(left, right), [left, right]);
  if (c.error) return <div className="wrap"><ErrorLine error={c.error} /></div>;
  const d = c.data;
  if (!d) return null;
  return (
    <div className="wrap">
      <div className="row"><span className="sec">{d.identity}</span><button className="btn sm" onClick={() => openOriginal(left)}>왼쪽 원본</button><button className="btn sm" onClick={() => openOriginal(right)}>오른쪽 원본</button></div>
      {d.mode === 'table' && (
        <table className="tbl"><thead><tr><th>항목</th><th>변화</th><th>왼쪽</th><th>오른쪽</th></tr></thead><tbody>
          {d.rows.map((r: Json, i: number) => (
            <tr key={i}><td>{(r.left || r.right).item}</td><td>{r.kind === 'added' ? '추가' : r.kind === 'removed' ? '삭제' : r.kind === 'ambiguous' ? '모호(양쪽 후보)' : Object.entries(r.deltas).map(([k, v]: [string, any]) => `${k} ${v.before}→${v.after}${v.delta ? ` (${v.delta})` : ''}`).join(' · ')}</td>
              <td className="mono small">{r.left ? `${r.left.sheet}!${r.left.range}` : '-'}</td><td className="mono small">{r.right ? `${r.right.sheet}!${r.right.range}` : '-'}</td></tr>
          ))}</tbody></table>
      )}
      {d.mode === 'table' && <div className="small muted">변하지 않은 행 {d.unchanged}개 · 행 삽입·정렬은 금액 변경으로 세지 않아요</div>}
      {d.mode !== 'table' && (d.changes || []).length > 0 && <><div className="sec" data-testid="compare-count">달라진 점 {d.changes.length}개</div><ChangeList changes={d.changes} resetKey={`${left}|${right}`} leftName="이전" rightName="현재" onLeft={(l) => openOriginal(left, { segment_id: l.segment_id, cell: l.cell })} onRight={(l) => openOriginal(right, { segment_id: l.segment_id, cell: l.cell })} /></>}
      {d.mode === 'text' && !(d.changes || []).length && d.paragraphs.map((p: Json, i: number) => <div key={i} className="card small"><b>{p.kind === 'added' ? '추가' : p.kind === 'removed' ? '삭제' : '변경'}</b> {p.left.map((x: Json) => `[왼쪽 문단 ${x.para}] ${x.text}`).join(' ')} {p.right.map((x: Json) => `[오른쪽 문단 ${x.para}] ${x.text}`).join(' ')}</div>)}
      {d.mode === 'side_by_side' && <div className="grid2"><div className="card">{d.limit}<br /><img src={api.originalUrl(left)} alt="" style={{ maxWidth: '100%' }} /></div><div className="card"><img src={api.originalUrl(right)} alt="" style={{ maxWidth: '100%' }} /></div></div>}
    </div>
  );
}

/** 수정본 확인: 무엇이 달라졌는지 먼저 → 양쪽 위치 열기 → 최신본 지정·이전 버전 처리·별도 유지·나중에.
 *  서버가 한 트랜잭션으로 후보 상태·현재 소속을 확인한다(더블클릭·재전송·두 탭에 같은 결과). 그사이 기존 문서가 바뀌면 409 → 최신 비교로 다시. */
/** ‘이미 올린 자료 선택’: 저장된 자료 중 이 문서의 수정본을 골라 변경점 비교로(재업로드 없음). 고른 쪽이 수정본(새), 지금 문서가 원본(이전). */
export function RevisionPicker({ currentId, onPick, onClose }: { currentId: string; onPick: (id: string) => void; onClose: () => void }) {
  const { api } = useUi();
  const [q, setQ] = useState('');
  const [hits, setHits] = useState<Json[] | null>(null);
  const seq = useRef(0); // 마지막 검색만 반영(늦게 도착한 이전 응답은 버림)
  const [searched, setSearched] = useState('');
  const find = async () => {
    const term = q.trim();
    if (!term) return;
    const my = ++seq.current;
    setHits(null);
    const r = await api.search(term);
    if (my !== seq.current) return;
    setHits((r.hits || []).filter((h: Json) => h.document_id !== currentId));
    setSearched(term);
  };
  return (
    <div className="card col" data-testid="rev-picker" style={{ gap: 6 }}>
      <div className="small">이 문서(<b>원본</b>)의 <b>수정본</b>으로 비교할 자료를 고르세요. 고르기만으로는 바뀌지 않고, 비교 화면에서 ‘최신본으로 지정’을 확정해야 반영돼요.</div>
      <form className="row" onSubmit={(e) => { e.preventDefault(); find(); }}>
        <input className="inp" style={{ flex: 1 }} data-testid="rev-picker-q" value={q} onChange={(e) => { setQ(e.target.value); seq.current++; setHits(null); setSearched(''); /* 검색어가 바뀌면 이전 결과·선택을 바로 비움 */ }} placeholder="제목이나 본문 낱말로 찾기" />
        <button className="btn sm" type="submit">찾기</button><button className="btn sm" type="button" onClick={onClose}>닫기</button>
      </form>
      {hits && !hits.length && <div className="small muted">고를 수 있는 자료가 없어요</div>}
      {hits && searched && <div className="small muted" data-testid="rev-picker-for">‘{searched}’ 검색 결과</div>}
      {(hits || []).slice(0, 10).map((h: Json) => (
        <div key={h.document_id} className="row" style={{ justifyContent: 'space-between', borderTop: '1px solid var(--rule2)', paddingTop: 6 }}>
          <span>{h.title} <span className="mono small muted">{(h.ext || h.format || '').replace('.', '').toUpperCase()}</span></span>
          <button className="btn sm pri" data-testid="rev-picker-pick" onClick={() => onPick(h.document_id)}>이 자료를 수정본으로 비교</button>
        </div>
      ))}
    </div>
  );
}

export function Revision({ cid }: { cid: string }) {
  const { api, openOriginal, toast, refresh, push, pop } = useUi();
  const c = useLoad(() => api.versionCandidate(cid), [cid]);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState<string | null>(null); // 최신본 지정은 한 번 더 확인
  const [stale, setStale] = useState<string | null>(null);
  useEffect(() => { // 글자를 아직 읽는 중이면 곧 다시 비교
    if (c.data?.ready?.state === 'processing') { const t = window.setTimeout(c.reload, 1500); return () => window.clearTimeout(t); }
  }, [c.data]);
  if (c.error) return <div className="wrap"><div className="card col" role="alert" data-testid="rev-gone"><b>이 후보는 더 이상 열 수 없어요</b><div className="small">{c.error.message}</div></div></div>;
  const d = c.data;
  if (!d) return null;
  const cmp = d.compare || {};
  const ready = d.ready?.state === 'ready';
  const open = (side: 'old' | 'new', loc: Json) => loc && openOriginal(d[side].version_id, { segment_id: loc.segment_id, cell: loc.cell }, d[side].title);
  const decide = async (decision: string) => {
    if (busy) return;
    setBusy(true);
    try {
      const r = await api.decideCandidate(cid, decision, d.old.version_id, d.token);
      refresh();
      if (r.state === 'accepted') {
        toast(r.previous === '휴지통' ? '새 파일을 최신본으로 지정했어요 · 이전 버전만 휴지통에 있어요(복원 가능)' : '새 파일을 최신본으로 지정했어요 · 이전 버전도 그대로 열 수 있어요');
        pop(); push({ t: 'detail', documentId: r.document_id });
      } else { toast(r.state === 'separated' ? '별도 자료로 유지해요' : '나중에 결정할게요 · 처리함에서 다시 볼 수 있어요'); pop(); }
    } catch (e: any) {
      toast(e?.body?.message || '처리하지 못했어요');
      if (e?.status === 409 || e?.status === 404) { setStale(e?.body?.message || '상태가 바뀌었어요'); c.reload(); } // 최신 상태로 다시 비교
    } finally { setBusy(false); }
  };
  return (
    <div className="wrap" data-testid="revision">
      <div className="card col">
        <div><b>{d.new.original_name || d.new.title}</b> 이(가) <b>{d.old.title}</b>의 수정본일 수 있어요</div>
        <div className="row small" data-testid="rev-sides" style={{ gap: 16 }}>
          <span><span className="tag">원본(이전)</span> {d.old.original_name || d.old.title}</span>
          <span>→</span>
          <span><span className="tag" style={{ background: 'var(--ink)', color: '#fff' }}>수정본(새)</span> {d.new.original_name || d.new.title}</span>
        </div>
        <div className="row small">{(d.clues || []).map((x: string, i: number) => <span key={i} className="tag dash">{x}</span>)}</div>
      </div>
      <div className="card col">
        {stale && <div className="small" role="alert" data-testid="rev-stale" style={{ background: '#fff4e0', padding: 6, borderRadius: 6 }}>{stale} · 아래는 지금 기준으로 다시 계산한 비교예요</div>}
        <div className="sec" data-testid="rev-ready" data-state={d.ready?.state}>{ready ? `달라진 점 ${cmp.changes?.length || 0}개` : d.ready?.state === 'blocked' ? '확정할 수 없어요' : d.ready?.state === 'failed' ? '비교할 수 없어요' : '달라진 점 · 준비 중'}</div>
        {!ready && <div className="small" role="status">{d.ready?.message}</div>}
        {ready && <ChangeList changes={cmp.changes || []} resetKey={d.token} leftName="원본" rightName="수정본" onLeft={(l) => open('old', l)} onRight={(l) => open('new', l)} />}
        {ready && cmp.changes?.length === 0 && <div className="small muted" data-testid="rev-no-changes">비교를 마쳤어요 · 추출한 글자에서는 달라진 점이 없어요</div>}
        {ready && (cmp.unverified || []).map((u: string, i: number) => <div key={i} className="small" data-testid="unverified"><span className="tag dash">비교하지 못함</span> {u}</div>)}
        <div className="row small"><button className="lnk small" onClick={() => openOriginal(d.old.version_id, undefined, d.old.title)}>이전 원본 열기</button><button className="lnk small" onClick={() => openOriginal(d.new.version_id, undefined, d.new.title)}>새 원본 열기</button></div>
      </div>
      <div className="card col">
        <div className="row">
          <button className="btn pri" disabled={busy || !ready} title={ready ? undefined : d.ready?.message} data-testid="rev-accept" onClick={() => setConfirm('accept_keep')}>최신본으로 지정 · 이전 버전 유지</button>
          <button className="btn" disabled={busy || !ready} title={ready ? undefined : d.ready?.message} onClick={() => setConfirm('accept_trash_old')}>최신본으로 지정 · 이전 버전만 휴지통으로</button>
          <button className="btn" disabled={busy} onClick={() => decide('separate')}>별도 자료로 유지</button>
          <button className="btn" disabled={busy} onClick={() => decide('defer')}>나중에 결정</button>
        </div>
        {!ready && <div className="small" data-testid="rev-accept-why">{d.ready?.state === 'blocked' ? d.ready.message : `최신본 지정은 변경점 비교가 끝난 뒤에 할 수 있어요 · ${d.ready?.message}`}</div>}
        {confirm && ready && (
          <div className="row" role="alertdialog" data-testid="rev-confirm" style={{ background: 'rgba(0,0,0,.04)', padding: 8, borderRadius: 8 }}>
            <span className="small" style={{ flex: 1 }}><b>{d.new.original_name || d.new.title}</b>을(를) 최신본으로 지정하고 <b>{d.old.original_name || d.old.title}</b>은(는) 이전 버전으로 {confirm === 'accept_keep' ? '보존' : '휴지통에 보관'}해요. 확정할까요?</span>
            <button className="btn sm pri" data-testid="rev-confirm-ok" disabled={busy || !ready} onClick={() => { const x = confirm; setConfirm(null); decide(x); }}>확정</button>
            <button className="btn sm" data-testid="rev-confirm-cancel" onClick={() => setConfirm(null)}>취소</button>
          </div>
        )}
        <div className="small muted">휴지통으로 보낸 이전 버전은 검색·문서 열람에서 빠지고, 휴지통에서 복원하면 메모·원문 링크가 다시 열려요. 영구 삭제는 휴지통에서 따로 확인해요.</div>
      </div>
    </div>
  );
}
