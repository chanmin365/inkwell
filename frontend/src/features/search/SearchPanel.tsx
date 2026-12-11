/**
 * 검색 화면: 결과와 핵심 동작을 먼저, 근거·조건은 펼쳐 보기로.
 * 텍스트 검색(R03)은 모델 없이 바로 실행하고, 같은 문장을 요청 실행(R13)으로도 보내 찾기/모으기/공고를 로컬 AI가 해석한다.
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Json, newKey } from '../../api/ApiPort';
import { useUi } from '../../app/context';
import { ErrorLine, Loc } from '../../ui/parts';
import { RequestCard } from '../requests/RequestCard';
import { SearchResults } from './SearchResults';

export function SearchPanel({ query }: { query: string }) {
  const { api, postingId } = useUi();
  const [q, setQ] = useState(query);
  const [res, setRes] = useState<Json | null>(null);
  const [filters, setFilters] = useState<Json[] | null>(null);
  const [answer, setAnswer] = useState<Json | null>(null);
  const [err, setErr] = useState<Json | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [relaxed, setRelaxed] = useState<Json | null>(null);

  const seq = useRef(0); // 가장 최근 검색만 화면에 반영(늦게 온 이전 응답은 버림)
  const run = async (text: string, f: Json[] | null, withCard = false) => {
    const my = ++seq.current;
    setErr(null);
    if (withCard) { // 조건을 바꾸면 요약 카드·모으기도 같은 조건 칩으로 다시(문장 재해석 없음)
      setRunId(null);
      api.startRun({ request_key: newKey(), text, conditions: { intent: 'find', query: text, filters: f ?? undefined } })
        .then((r) => { if (my === seq.current) setRunId(r.run_id); }).catch(() => undefined);
    }
    try {
      const r = await api.search(text, f);
      if (my !== seq.current) return;
      setRes(r);
      if (r.question) api.answer(text).then(setAnswer).catch(() => setAnswer(null));
      else setAnswer(null);
    } catch (e: any) { if (my === seq.current) setErr(e?.body || { message: String(e) }); }
  };
  useEffect(() => {
    setQ(query);
    setFilters(null);
    setRelaxed(null);
    setRunId(null);
    run(query, null);
    const my = seq.current;
    api.startRun({ request_key: newKey(), text: query, posting_session_id: postingId || undefined }).then((r) => { if (my === seq.current) setRunId(r.run_id); }).catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query]);

  const chips: Json[] = (filters ?? res?.applied_filters) || [];
  const removeChip = (i: number) => {
    const next = chips.filter((_, j) => j !== i);
    setFilters(next);
    run(q, next, true);
  };

  return (
    <div className="wrap">
      <form className="row" onSubmit={(e) => { e.preventDefault(); setFilters(null); setRelaxed(null); run(q, null, true); }}>
        <input className="inp" style={{ flex: 1, minWidth: 280 }} value={q} onChange={(e) => setQ(e.target.value)} aria-label="검색어" />
        <button className="btn pri">검색</button>
      </form>
      <div className="row">
        {chips.map((c, i) => (
          <span key={i} className={`fchip${filters ? ' chg' : ''}`}><button title={c.kind}>{c.label}</button>{c.relaxable !== false && <button aria-label={`${c.label} 조건 빼기`} onClick={() => removeChip(i)}>×</button>}</span>
        ))}
        {res && <span className="small muted">{res.total}개 자료{res.semantic === 'paused' ? ' · 의미 검색 일시 중지(정확 검색만)' : res.semantic === 'indexing' ? ' · 의미 색인 준비 중(정확 검색만)' : ''}</span>}
        {relaxed && <span className="tag dark">완화 검색 · {relaxed.changes.join(' + ')}</span>}
      </div>
      {runId && <RequestCard runId={runId} />}
      {answer && <AnswerCard a={answer} />}
      <ErrorLine error={err} />
      {res && <SearchResults res={res} onRelax={(r) => { setRelaxed(r); setFilters(r.conditions); run(q, r.conditions, true); }} />}
    </div>
  );
}

export function AnswerCard({ a }: { a: Json }) {
  if (!a || (a.status === 'insufficient' && !a.candidates?.length)) return <div className="card small">근거가 있는 답을 찾지 못했어요 · 미확인</div>;
  const v = (f: Json) => f && <span className="score">{f.raw || f.value}</span>;
  return (
    <div className="card col">
      <div className="lbl">답 · {a.status === 'resolved' ? '적용값' : a.status === 'conflict' ? '적용값 미확인(양쪽 값)' : '미확인'}</div>
      {a.applied && <div className="row" style={{ alignItems: 'baseline' }}>{v(a.applied)}<span>{a.applied.title}</span><Loc ev={a.applied.evidence} title={a.applied.title} />{a.applied.entity_evidence && <span className="small">업체 근거 <Loc ev={a.applied.entity_evidence} /></span>}</div>}
      <div className="small">{a.reason}</div>
      <details open={a.status === 'conflict'}><summary>비교표 {a.candidates?.length || 0}건</summary>
        <table className="tbl"><thead><tr><th>값</th><th>자료</th><th>게시일</th><th>저장</th><th>원문</th></tr></thead>
          <tbody>{(a.candidates || []).map((f: Json, i: number) => (
            <tr key={i}><td>{f.raw}{f.kind ? ` (${f.kind === 'extension' ? '연장' : f.kind === 'correction' ? '정정' : '변경'})` : ''}{f.qualifier ? ` · ${f.qualifier}` : ''}</td><td>{f.title}{f.official ? '' : ' · 비공식'}</td><td>{f.issued_at || '-'}</td><td>{(f.captured_at || '').slice(0, 10)}</td><td><span className="ev small">{f.evidence.quote.slice(0, 60)}</span> <Loc ev={f.evidence} /></td></tr>
          ))}</tbody></table>
      </details>
      {(a.groups || []).map((g: Json, i: number) => <div key={i} className="small">별도 · {g.label}: {g.applied ? g.applied.raw : '적용값 미확인'} {g.applied && <Loc ev={g.applied.evidence} />}</div>)}
    </div>
  );
}
