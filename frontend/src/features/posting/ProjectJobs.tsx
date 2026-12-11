/**
 * 내 프로젝트에 맞는 공고(R15): 프로젝트(내 모음) 선택 → 희망 조건·출처 저장 → 지금 공고 찾기(워커) → 추천 결과 → 공고 원문·내 작업 근거.
 * 점수·추천·지원 조건 판정은 모두 서버 값(공고 맞춤과 같은 80·20 점수식, 기준점 초과). 이 화면은 보여 주기만 한다.
 */
import React, { useEffect, useRef, useState } from 'react';
import { Json } from '../../api/ApiPort';
import { useLoad, useUi } from '../../app/context';
import { ErrorLine, Loc } from '../../ui/parts';

const ROLES = ['프론트엔드', '백엔드', '풀스택', '모바일', '데이터', '디자인', '기획'];
const AUTO: Record<string, string> = { off: '자동 갱신 안 함', daily: '매일 자동으로 찾기', weekly: '매주 자동으로 찾기' };
const split = (s: string) => s.split(',').map((x) => x.trim()).filter(Boolean);
const frac = (s: unknown) => { const [a, b = '1'] = String(s ?? '0').split('/'); return Number(a) / Number(b); };

export function ProjectJobs() {
  const { api, toast } = useUi();
  const projects = useLoad(() => api.jobProjects(), []);
  const [roll, setRoll] = useState<string>('');
  const items: Json[] = projects.data?.items || [];
  useEffect(() => { if (!roll && items.length) setRoll((items.find((p) => p.has_profile) || items[0]).roll_id); }, [items.length]); // eslint-disable-line react-hooks/exhaustive-deps

  if (projects.loading && !projects.data) return <div className="wrap small muted">프로젝트를 불러오는 중…</div>;
  return (
    <div className="wrap" data-testid="project-jobs">
      <ErrorLine error={projects.error} />
      <AutoRecs onChanged={projects.reload} />
      <div className="card col">
        <b>1. 프로젝트 하나 골라 직접 보기</b>
        {!items.length ? <div className="empty">‘내 작업’이 확인된 통이 아직 없어요. 자료를 열어 내 참여를 확인하거나 프로젝트 자료를 ‘내 모음’에 담으면 여기 나타나요.</div> : (
          <div className="row" style={{ flexWrap: 'wrap' }} role="radiogroup" aria-label="프로젝트">
            {items.map((p) => (
              <button key={p.roll_id} role="radio" aria-checked={roll === p.roll_id} className={`btn sm${roll === p.roll_id ? ' pri' : ''}`} onClick={() => setRoll(p.roll_id)} data-testid="job-project">
                {p.name} <span className="small">· {p.kind === 'topic' ? '주제 통' : '내 모음'} · 자료 {p.documents} · 내 작업 {p.own}</span>
              </button>
            ))}
          </div>
        )}
        <div className="small muted">점수는 고른 프로젝트 안에서 ‘내 작업’으로 확인된 자료의 내 담당 기술·역할로만 계산해요. 다른 프로젝트나 팀원이 맡은 부분은 넣지 않아요.</div>
      </div>
      {roll && <ProjectView key={roll} rollId={roll} work24={projects.data?.work24} onWork24={projects.reload} toast={toast} />}
    </div>
  );
}

function ProjectView({ rollId, work24, onWork24, toast }: { rollId: string; work24: Json; onWork24: () => void; toast: (s: string) => void }) {
  const { api } = useUi();
  const [v, setV] = useState<Json | null>(null);
  const [err, setErr] = useState<Json | null>(null);
  const [showHidden, setShowHidden] = useState(false);
  const [orig, setOrig] = useState<{ id: string; line?: number } | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const load = async () => {
    try {
      const r = await api.jobRecs(rollId, showHidden);
      setV(r);
      window.clearTimeout(timer.current);
      if (['queued', 'running'].includes(r.run?.status)) timer.current = window.setTimeout(load, 1500);
    } catch (e: any) { setErr(e?.body || { message: String(e) }); }
  };
  useEffect(() => { load(); return () => window.clearTimeout(timer.current); }, [rollId, showHidden]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!v) return <ErrorLine error={err} />;
  const run = v.run;
  const busy = ['queued', 'running'].includes(run?.status);
  const mark = async (pid: string, m: 'none' | 'saved' | 'hidden') => { await api.markJob(rollId, pid, m); toast(m === 'saved' ? '공고를 저장했어요' : m === 'hidden' ? '공고를 숨겼어요 · 다시 찾아도 숨긴 채로 둬요' : '표시를 풀었어요'); load(); };
  const card = (it: Json) => <JobCard key={it.posting_id} it={it} onOpen={(line) => setOrig({ id: it.posting_id, line })} onMark={(m) => mark(it.posting_id, m)} />;
  return (
    <>
      <Evidence ev={v.evidence} />
      <Conditions v={v} work24={work24} onWork24={onWork24} onSaved={(r) => { setV(r); toast('희망 조건을 저장했어요'); }} />
      <div className="card col" data-testid="job-run">
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <b>3. 공고 찾기</b>
          <button className="btn pri" disabled={!v.profile || busy} data-testid="job-run-now"
            onClick={async () => { try { await api.runJobRecs(rollId); load(); } catch (e: any) { toast(e?.body?.message || '공고 찾기를 시작하지 못했어요'); } }}>
            {busy ? '공고를 읽는 중…' : '지금 공고 찾기'}
          </button>
        </div>
        {!v.profile && <div className="small muted">희망 조건과 공고 출처를 먼저 저장해 주세요.</div>}
        {run && <RunLine run={run} onRetry={async () => { try { await api.retryJobRun(run.id); load(); } catch (e: any) { toast(e?.body?.message || '다시 시도하지 못했어요'); } }} />}
      </div>
      {run && (
        <div className="col" data-testid="job-results">
          <b>4. 추천 공고 {v.recommended.length}개 <span className="small muted">· 기준점 {v.threshold} 초과 + 지원 조건 확인</span></b>
          {v.recommended.map(card)}
          {!v.recommended.length && run.status === 'done' && <div className="empty" data-testid="job-none">기준점 {v.threshold}을 넘고 지원 조건에 걸리지 않는 공고가 없어요 · 읽은 공고 {run.summary?.read ?? 0}건</div>}
          {v.stale?.length > 0 && <details open data-testid="job-stale"><summary>이전 조건으로 계산한 공고 {v.stale.length}개 · 바뀐 조건으로 다시 평가하는 중(추천에서 뺌)</summary>{v.stale.map(card)}</details>}
          {v.saved.length > 0 && <details open><summary>저장한 공고 {v.saved.length}개</summary>{v.saved.map(card)}</details>}
          {v.excluded.length > 0 && <details data-testid="job-excluded"><summary>조건에 맞지 않아 뺀 공고 {v.excluded.length}개 · 마감·경력·지역·직무</summary>{v.excluded.map(card)}</details>}
          {v.other.length > 0 && <details><summary>기준점 이하 공고 {v.other.length}개</summary>{v.other.map(card)}</details>}
          {v.talent_pool.length > 0 && <details data-testid="job-talent"><summary>인재풀 {v.talent_pool.length}개 · 실제 모집 공고가 아니라 추천에서 빼요</summary>{v.talent_pool.map(card)}</details>}
          {(v.hidden_count > 0 || showHidden) && <label className="small"><input type="checkbox" checked={showHidden} onChange={(e) => setShowHidden(e.target.checked)} /> 숨긴 공고 {v.hidden_count}개 보기</label>}
          {showHidden && v.hidden.map(card)}
        </div>
      )}
      {orig && <Original postingId={orig.id} line={orig.line} onClose={() => setOrig(null)} />}
    </>
  );
}

function Evidence({ ev }: { ev: Json }) {
  return (
    <div className="card col small" data-testid="job-evidence">
      <b style={{ fontSize: 15 }}>이 프로젝트에서 확인된 내 작업</b>
      <div>내 작업 자료 {ev.own.length}개{ev.review.length ? ` · 참여 확인이 필요한 자료 ${ev.review.length}개(점수에 안 넣음)` : ''}{ev.reference.length ? ` · 참고 자료 ${ev.reference.length}개(점수에 안 넣음)` : ''}{ev.waiting.length ? ` · 아직 분석 중 ${ev.waiting.length}개` : ''}</div>
      <div className="row" style={{ flexWrap: 'wrap', gap: 4 }}>
        {ev.skills.map((s: Json) => <span key={s.name} className="tag" title={`${s.title} · ${s.evidence?.quote || ''}`}>{s.name}</span>)}
        {ev.roles.map((r: Json) => <span key={r.name} className="tag dark" title={`${r.title} · ${r.evidence?.quote || ''}`}>역할 {r.name}</span>)}
        {!ev.skills.length && !ev.roles.length && <span className="muted">아직 점수에 쓸 기술·역할 근거가 없어요 · 자료를 열어 내 참여를 확인해 주세요</span>}
      </div>
    </div>
  );
}

function Conditions({ v, work24, onWork24, onSaved }: { v: Json; work24: Json; onWork24: () => void; onSaved: (r: Json) => void }) {
  const { api } = useUi();
  const p = v.profile || {};
  const c = p.conditions || {};
  const [roles, setRoles] = useState<string[]>(c.roles || []);
  const [years, setYears] = useState<string>(c.career_years == null ? '' : String(c.career_years));
  const [locs, setLocs] = useState<string>((c.locations || []).join(', '));
  const [boards, setBoards] = useState<string>((p.sources || []).filter((s: Json) => s.kind === 'greenhouse').map((s: Json) => s.board).join(', '));
  const w = (p.sources || []).find((s: Json) => s.kind === 'work24');
  const [useW, setUseW] = useState<boolean>(!!w);
  const [kw, setKw] = useState<string>(w?.keyword || '');
  const [auto, setAuto] = useState<string>(p.auto_refresh || 'off');
  const [err, setErr] = useState<Json | null>(null);
  const yErr = years !== '' && !(/^\d+$/.test(years) && Number(years) <= 40) ? '경력은 0~40 사이 정수(년)예요 · 신입이면 0' : '';
  const save = async () => {
    setErr(null);
    const sources = [...split(boards).map((b) => ({ kind: 'greenhouse', board: b.replace(/^https?:\/\/[^/]*greenhouse\.io\//, '').split(/[/?#]/)[0] })), ...(useW ? [{ kind: 'work24', keyword: kw }] : [])];
    try { onSaved(await api.saveJobProfile(v.roll_id, { conditions: { roles, career_years: years === '' ? null : Number(years), locations: split(locs) }, sources, auto_refresh: auto })); }
    catch (e: any) { setErr(e?.body || { message: String(e) }); }
  };
  return (
    <details className="card" open={!v.profile} data-testid="job-conditions">
      <summary><b>2. 희망 조건과 공고 출처</b> {v.profile && <span className="small muted">· {(c.roles || []).join('/') || '직무 무관'} · {c.career_years == null ? '경력 미입력' : c.career_years === 0 ? '신입' : `경력 ${c.career_years}년`} · {AUTO[p.auto_refresh]}</span>}</summary>
      <div className="col small" style={{ marginTop: 8 }}>
        <div>희망 직무 <span className="muted">(고르면 공고 제목의 직무가 다를 때 추천에서 빼요)</span></div>
        <div className="row" style={{ flexWrap: 'wrap' }}>{ROLES.map((r) => (
          <label key={r}><input type="checkbox" checked={roles.includes(r)} onChange={(e) => setRoles((s) => e.target.checked ? [...s, r] : s.filter((x) => x !== r))} /> {r}</label>
        ))}</div>
        <label>내 경력(년, 신입 0) <input className="inp" style={{ width: 70 }} inputMode="numeric" value={years} onChange={(e) => setYears(e.target.value)} aria-invalid={!!yErr} data-testid="job-years" /></label>
        {yErr && <span role="alert" style={{ color: 'var(--danger, #b3261e)' }}>{yErr}</span>}
        <label>희망 지역(쉼표로, 원격 가능하면 ‘원격’) <input className="inp" style={{ width: '100%' }} value={locs} onChange={(e) => setLocs(e.target.value)} placeholder="서울, Seoul, 원격" /></label>
        <label>Greenhouse 채용판(쉼표로) <input className="inp" style={{ width: '100%' }} value={boards} onChange={(e) => setBoards(e.target.value)} placeholder="boards.greenhouse.io/ 뒤의 이름 · 예: 회사이름" data-testid="job-boards" /></label>
        <div className="muted">Greenhouse 공개 채용판은 키 없이 읽어요. 공고 목록은 이 맥(Docker)이 받아 오고, 점수는 이 맥에서 계산해요.</div>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <label><input type="checkbox" checked={useW} disabled={!work24?.configured} onChange={(e) => setUseW(e.target.checked)} /> 고용24 채용정보</label>
          {useW && <input className="inp" value={kw} onChange={(e) => setKw(e.target.value)} placeholder="검색어(예: 프론트엔드)" />}
          <span className="tag dash">{work24?.configured ? '인증키 있음 · 실연결 미검증' : '인증키 없음'}</span>
        </div>
        <Work24Key configured={!!work24?.configured} onChange={(on) => { if (!on) setUseW(false); onWork24(); }} />
        <label>자동 갱신 <select className="inp" value={auto} onChange={(e) => setAuto(e.target.value)} data-testid="job-auto">{Object.entries(AUTO).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
        <ErrorLine error={err} />
        <button className="btn pri" style={{ alignSelf: 'flex-start' }} disabled={!!yErr || (!split(boards).length && !useW)} onClick={save} data-testid="job-save">희망 조건 저장</button>
      </div>
    </details>
  );
}

function RunLine({ run, onRetry }: { run: Json; onRetry: () => void }) {
  const s = run.summary || {};
  const when = (run.finished_at || run.created_at || '').replace('T', ' ').slice(0, 16);
  return (
    <div className="small col" style={{ gap: 3 }} data-testid="job-run-status">
      {run.status === 'queued' && <div>대기 중 · 워커가 곧 공고를 읽어요</div>}
      {run.status === 'running' && <div>출처에서 공고를 읽고 평가하는 중…</div>}
      {run.status === 'cancelled' && <div className="muted" data-testid="job-run-cancelled">{run.error || '취소됨'} · 이전 결과를 보여 줘요</div>}
      {run.status === 'done' && <div>{when} {run.trigger === 'auto' ? '자동 갱신' : run.trigger === 'retry' ? '다시 시도' : '찾기'} 완료 · 읽은 공고 <b>{s.read}</b>건(새 공고 {s.new}건, 바뀐 공고 {s.changed}건) · 평가 {s.evaluated}건 · 추천 <b>{s.recommended}</b>건{s.new_recommended ? `(새 추천 ${s.new_recommended})` : ''}</div>}
      {(s.notes || []).map((n: string, i: number) => <div key={i} className="muted">· {n}</div>)}
      {(s.source_errors || []).map((n: string, i: number) => <div key={`e${i}`} style={{ color: 'var(--danger, #b3261e)' }}>· {n}</div>)}
      {run.status === 'failed' && (
        <div className="row" style={{ background: 'rgba(179,38,30,.06)', padding: 8, borderRadius: 8 }} data-testid="job-run-failed">
          <span>공고를 가져오지 못했어요 · {run.error}</span>
          <button className="btn sm pri" onClick={onRetry} data-testid="job-retry">다시 시도</button>
        </div>
      )}
    </div>
  );
}

function JobCard({ it, onOpen, onMark }: { it: Json; onOpen: (line?: number) => void; onMark: (m: 'none' | 'saved' | 'hidden') => void }) {
  const fails = (it.checks || []).filter((c: Json) => c.ok === false);
  return (
    <div className="hit" data-testid="job-card">
      <div className="score" style={{ width: 70 }} title={`기술 ${frac(it.skill).toFixed(1)} + 역할 ${it.role || 0}`}>{it.no_requirements ? '—' : it.score_display}</div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <button className="nm2" onClick={() => onOpen()} data-testid="job-open">{it.title}</button>
          {it.recommended && <span className="tag dark">추천</span>}
          {it.new && <span className="tag">새 추천</span>}
          {it.mark === 'saved' && <span className="tag">저장함</span>}
          {it.mark === 'saved' && !it.recommended && !it.stale && <span className="tag dash">현재 추천 아님</span>}
          {it.stale && <span className="tag dash" data-testid="job-stale-tag">이전 조건 결과</span>}
          {it.gone && <span className="tag dash">출처에서 내려감</span>}
          <span className="tag dash" data-testid="job-source">{it.source_label}</span>
          <span className="tag dash" data-testid="job-kind">{it.kind === 'talent_pool' ? '인재풀' : '모집 공고'}</span>
          <span className="tag dash" title="요건을 읽은 방식">{it.extraction?.startsWith('ai:') ? 'AI 요건 분석' : '사전 추출'}</span>
        </div>
        <div className="small muted">{[it.company, it.location].filter(Boolean).join(' · ')}</div>
        {it.stale && it.evaluated_for && <div className="small muted" data-testid="job-evaluated-for">
          이전 조건으로 계산했어요 · 기준점 {it.evaluated_for.threshold}{it.evaluated_for.locations?.length ? ` · 지역 ${it.evaluated_for.locations.join(', ')}` : ''}
          {it.evaluated_for.roles?.length ? ` · 직무 ${it.evaluated_for.roles.join(', ')}` : ''}{it.evaluated_for.career_years != null ? ` · 경력 ${it.evaluated_for.career_years}년` : ''} · 지금 조건과 맞는지는 다시 평가 후 표시</div>}
        <div className="row small" style={{ flexWrap: 'wrap', gap: 4, marginTop: 4, opacity: it.stale ? 0.5 : 1 }} data-testid="job-checks">
          {(it.checks || []).map((c: Json) => <span key={c.key} className="tag" title={c.detail}
            style={{ background: c.ok === false ? 'rgba(179,38,30,.12)' : c.ok ? 'rgba(30,140,60,.12)' : '#f1f1f1' }}>{c.ok === false ? '✕' : c.ok ? '✓' : '?'} {c.label}</span>)}
        </div>
        {!it.stale && <div className="small" data-testid="job-why">{fails.length ? fails.map((c: Json) => c.detail).join(' · ') : it.why}</div>}
        <details style={{ marginTop: 4 }} data-testid="job-evidence-detail"><summary>근거 보기 · 맞은 요건 {it.matched?.length || 0}개 / 근거 없는 요건 {it.missing?.length || 0}개</summary>
          <div className="col small" style={{ gap: 3 }}>
            {(it.matched || []).map((m: Json) => (
              <div key={m.kind + m.label} data-testid="job-matched">{m.kind === 'required' ? '필수' : '우대'} <b>{m.label}</b>
                {' — 공고 '}<button className="locb" onClick={() => onOpen(m.line)}>{m.line ? `${m.line}번째 줄` : '원문'}</button>
                {' · 내 작업 '}{m.mine?.evidence ? <Loc ev={m.mine.evidence} title={m.mine.title} /> : null} <span className="muted">{m.mine?.title}</span>
                {m.mine?.evidence?.quote && <span className="ev">{m.mine.evidence.quote.slice(0, 80)}</span>}
              </div>
            ))}
            {it.matched_role && <div>역할 <b>{it.matched_role}</b> — 내 작업 {it.role_mine?.evidence && <Loc ev={it.role_mine.evidence} title={it.role_mine.title} />} <span className="muted">{it.role_mine?.title}</span></div>}
            {(it.missing || []).map((m: Json) => <div key={'x' + m.kind + m.label} className="muted">{m.kind === 'required' ? '필수' : '우대'} {m.label} — {m.check ? <b>확인 필요 · </b> : null}이 프로젝트의 내 작업에서 근거를 찾지 못했어요{m.note ? ` (${m.note})` : ''} {m.line ? <button className="locb" onClick={() => onOpen(m.line)}>공고 {m.line}번째 줄</button> : null}</div>)}
            {it.no_requirements && <div className="muted">{it.why}</div>}
          </div>
        </details>
        <div className="row" style={{ marginTop: 4 }}>
          <button className="btn sm" onClick={() => onOpen()} data-testid="job-original">공고 원문</button>
          {it.url && <a className="btn sm" href={it.url} target="_blank" rel="noreferrer noopener">출처에서 열기 ↗</a>}
          {it.mark === 'saved' ? <button className="btn sm" onClick={() => onMark('none')}>저장 취소</button> : <button className="btn sm" onClick={() => onMark('saved')} data-testid="job-save-mark">저장</button>}
          {it.mark === 'hidden' ? <button className="btn sm" onClick={() => onMark('none')}>숨김 해제</button> : <button className="btn sm" onClick={() => onMark('hidden')}>숨기기</button>}
        </div>
      </div>
    </div>
  );
}

function Original({ postingId, line, onClose }: { postingId: string; line?: number; onClose: () => void }) {
  const { api } = useUi();
  const p = useLoad(() => api.jobPosting(postingId), [postingId]);
  const box = useRef<HTMLDivElement>(null);
  const d: Json | null = p.data;
  const reqLines = new Set<number>(d ? ['required', 'preferred'].flatMap((k) => (d.requirements?.[k] || []).map((x: Json) => x.line)).filter(Boolean) : []);
  useEffect(() => { if (d && line) box.current?.querySelector(`[data-line="${line}"]`)?.scrollIntoView({ block: 'center' }); }, [d, line]);
  return (
    <div role="dialog" aria-label="공고 원문" data-testid="job-original-dialog" style={{ position: 'fixed', inset: 0, background: 'rgba(32,33,36,.4)', display: 'grid', placeItems: 'center', zIndex: 210 }} onClick={onClose}>
      <div className="card col" style={{ width: 'min(860px, 94vw)', maxHeight: '88vh', gap: 6 }} onClick={(e) => e.stopPropagation()}>
        {!d ? <div className="small muted">불러오는 중…<ErrorLine error={p.error} /></div> : (
          <>
            <div className="row" style={{ justifyContent: 'space-between' }}>
              <div><b>{d.title}</b> <span className="small muted">{[d.company, d.location].filter(Boolean).join(' · ')}</span></div>
              <button className="btn sm" onClick={onClose}>닫기</button>
            </div>
            <div className="row small" style={{ flexWrap: 'wrap' }}>
              <span className="tag dash">{d.source_label}</span><span className="tag dash">{d.kind === 'talent_pool' ? '인재풀' : '모집 공고'}</span>
              <span className="muted">처음 읽음 {d.first_seen?.slice(0, 10)} · 마지막 확인 {d.last_seen?.slice(0, 10)}</span>
              {d.url && <a className="btn sm" href={d.url} target="_blank" rel="noreferrer noopener" data-testid="job-source-link">출처 원문 열기 ↗</a>}
            </div>
            <div className="small muted">출처에서 읽은 본문이에요. 굵은 줄은 요건을 읽은 줄{line ? `, 표시한 줄은 ${line}번째 줄` : ''}이에요.</div>
            <div ref={box} style={{ overflow: 'auto', maxHeight: '64vh', fontSize: 13, lineHeight: 1.55 }}>
              {(d.lines || []).map((t: string, i: number) => (
                <div key={i} data-line={i + 1} style={{ display: 'flex', gap: 8, background: i + 1 === line ? 'rgba(232,113,10,.18)' : undefined, fontWeight: reqLines.has(i + 1) ? 600 : 400 }}>
                  <span className="muted" style={{ width: 32, textAlign: 'right', flexShrink: 0 }}>{i + 1}</span><span>{t}</span>
                </div>
              ))}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function Work24Key({ configured, onChange }: { configured: boolean; onChange: (on: boolean) => void }) {
  const { api, toast } = useUi();
  const [key, setKey] = useState('');
  return (
    <div className="row" style={{ flexWrap: 'wrap' }}>
      <input className="inp" type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder="고용24 Open API 인증키(직접 발급)" aria-label="고용24 인증키" />
      <button className="btn sm" disabled={!key.trim()} onClick={async () => { try { await api.setWork24Key(key.trim()); setKey(''); toast('고용24 인증키를 이 맥의 비밀 폴더에 저장했어요(백업·화면에 나오지 않아요)'); onChange(true); } catch (e: any) { toast(e?.body?.message || '인증키를 저장하지 못했어요'); } }}>인증키 저장</button>
      {configured && <button className="btn sm" onClick={async () => { await api.setWork24Key(null); toast('고용24 인증키를 지웠어요'); onChange(false); }}>인증키 지우기</button>}
    </div>
  );
}

/** 자동 추천: 내 작업이 확인된 통(내 모음·주제 통)을 프로젝트로 자동 등록해 통마다 따로 평가하고, 추천만 한곳에 모은다. */
function AutoRecs({ onChanged }: { onChanged: () => void }) {
  const { api, toast } = useUi();
  const [o, setO] = useState<Json | null>(null);
  const [orig, setOrig] = useState<{ id: string; line?: number } | null>(null);
  const [edit, setEdit] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const load = async () => {
    try {
      const r = await api.jobAuto();
      setO(r);
      window.clearTimeout(timer.current);
      if (r.auto.enabled && (r.runs.some((x: Json) => ['queued', 'running'].includes(x.status)) || r.candidates.some((c: Json) => !c.origin))) timer.current = window.setTimeout(load, 2000);
    } catch { /* 아래 화면이 오류를 보여 줌 */ }
  };
  useEffect(() => { load(); return () => window.clearTimeout(timer.current); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  if (!o) return null;
  const a = o.auto;
  const busy = o.runs.filter((x: Json) => ['queued', 'running'].includes(x.status)).length;
  const failed = o.runs.filter((x: Json) => x.status === 'failed' && x.origin === 'auto'); // 직접 설정한 프로젝트의 실패는 그 프로젝트 화면에서
  return (
    <div className="card col" data-testid="job-auto-recs">
      <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
        <b>내 프로젝트로 자동 추천 {a.enabled ? <span className="tag dark">켜짐</span> : <span className="tag dash">꺼짐</span>}</b>
        <div className="row">
          {a.enabled && <button className="btn sm pri" disabled={busy > 0} data-testid="job-auto-run" onClick={async () => { try { await api.runJobAuto(); load(); } catch (e: any) { toast(e?.body?.message || '자동 추천을 시작하지 못했어요'); } }}>{busy ? `공고 읽는 중… (${busy})` : '지금 자동 추천'}</button>}
          <button className="btn sm" onClick={() => setEdit((x) => !x)} data-testid="job-auto-edit">{a.enabled ? '설정' : '자동 추천 켜기'}</button>
        </div>
      </div>
      <div className="small muted">‘내 작업’으로 확인된 자료가 있는 통을 프로젝트로 잡아요(직접 만들 필요 없음). 통마다 따로 평가해 다른 통의 근거를 섞지 않고, 희망 직무와 고용24 검색어는 그 프로젝트의 내 역할·기술로 정해요.</div>
      {edit && <AutoForm o={o} onSaved={(r) => { setO(r); setEdit(false); toast(r.auto.enabled ? '자동 추천을 켰어요 · 곧 공고를 찾아요' : '자동 추천을 껐어요'); onChanged(); load(); }} onKey={load} />}
      <div className="small" data-testid="job-auto-projects">
        자동 프로젝트 {o.candidates.length}개{o.candidates.length ? ': ' : ''}
        {o.candidates.map((c: Json) => <span key={c.roll_id} className="tag" style={{ marginRight: 4 }} title={[...c.skills, ...c.roles.map((r: string) => `역할 ${r}`)].join(', ')}>{c.name} · 내 작업 {c.own}{c.origin === 'manual' ? ' · 직접 설정' : ''}</span>)}
        {!o.candidates.length && <div className="muted">아직 ‘내 작업’으로 확인된 자료가 없어요. 자료를 열어 내 참여를 확인하면 그 통이 자동으로 프로젝트가 돼요.</div>}
      </div>
      {a.enabled && o.runs.length > 0 && <div className="small muted" data-testid="job-auto-status">프로젝트 {o.runs.length}개 · 출처 공고 {o.postings}건 · 추천 {o.recommended.length}건{a.synced_at ? ` · 마지막 확인 ${String(a.synced_at).replace('T', ' ').slice(0, 16)}` : ''}</div>}
      {failed.map((f: Json) => (
        <div key={f.id} className="row small" style={{ background: 'rgba(179,38,30,.06)', padding: 6, borderRadius: 8 }} data-testid="job-auto-failed">
          <span>{f.name}: {f.error}</span>
          <button className="btn sm" onClick={async () => { try { await api.retryJobRun(f.id); load(); } catch (e: any) { toast(e?.body?.message || '다시 시도하지 못했어요'); } }}>다시 시도</button>
        </div>
      ))}
      {a.enabled && o.recommended.map((it: Json) => (
        <div key={it.posting_id}>
          <div className="small muted" style={{ marginTop: 6 }}>맞은 프로젝트: {it.projects.map((p: Json) => p.name).join(', ')}</div>
          <JobCard it={it} onOpen={(line) => setOrig({ id: it.posting_id, line })}
            onMark={async (m) => { await api.markJob(it.project.roll_id, it.posting_id, m); toast(m === 'hidden' ? '공고를 숨겼어요' : m === 'saved' ? '공고를 저장했어요' : '표시를 풀었어요'); load(); }} />
        </div>
      ))}
      {a.enabled && !busy && o.runs.length > 0 && !o.recommended.length && <div className="empty">기준점을 넘고 지원 조건에 맞는 공고가 아직 없어요 · 아래에서 프로젝트별 결과와 뺀 이유를 볼 수 있어요</div>}
      {orig && <Original postingId={orig.id} line={orig.line} onClose={() => setOrig(null)} />}
    </div>
  );
}

function AutoForm({ o, onSaved, onKey }: { o: Json; onSaved: (r: Json) => void; onKey: () => void }) {
  const { api } = useUi();
  const a = o.auto;
  const [on, setOn] = useState<boolean>(true); // 설정을 여는 건 켜거나 고치려는 것
  const [w24, setW24] = useState<boolean>(!!a.work24);
  const [boards, setBoards] = useState<string>((a.greenhouse || []).join(', '));
  const [years, setYears] = useState<string>(a.career_years == null ? '' : String(a.career_years));
  const [locs, setLocs] = useState<string>((a.locations || []).join(', '));
  const [refresh, setRefresh] = useState<string>(a.auto_refresh || 'daily');
  const [err, setErr] = useState<Json | null>(null);
  const yErr = years !== '' && !(/^\d+$/.test(years) && Number(years) <= 40);
  return (
    <div className="col small" style={{ borderTop: '1px solid #eee', paddingTop: 8 }} data-testid="job-auto-form">
      <label><input type="checkbox" checked={on} onChange={(e) => setOn(e.target.checked)} /> 자동 추천 사용</label>
      <div><b>국내 공고 · 고용24</b> <span className="tag dash">{o.work24.configured ? '인증키 있음 · 실연결 미검증' : '인증키 없음'}</span></div>
      <label><input type="checkbox" checked={w24} disabled={!o.work24.configured} onChange={(e) => setW24(e.target.checked)} /> 고용24 채용정보에서 찾기(검색어는 프로젝트마다 내 역할·기술로 자동)</label>
      <Work24Key configured={!!o.work24.configured} onChange={(k) => { if (!k) setW24(false); onKey(); }} />
      <div className="muted">고용24 Open API 인증키는 고용24에 가입해 신청하면 심사 후 발급돼요. 키는 이 맥의 비밀 폴더에만 두고 화면·백업에 나오지 않아요.</div>
      <label><b>해외 공고 · Greenhouse 채용판</b>(쉼표로, 선택) <input className="inp" style={{ width: '100%' }} value={boards} onChange={(e) => setBoards(e.target.value)} placeholder="예: figma, gitlab" /></label>
      <label>내 경력(년, 신입 0) <input className="inp" style={{ width: 70 }} inputMode="numeric" value={years} onChange={(e) => setYears(e.target.value)} aria-invalid={yErr} /></label>
      {yErr && <span role="alert" style={{ color: 'var(--danger, #b3261e)' }}>경력은 0~40 사이 정수(년)예요 · 신입이면 0</span>}
      <label>희망 지역(쉼표로, 비우면 무관) <input className="inp" style={{ width: '100%' }} value={locs} onChange={(e) => setLocs(e.target.value)} placeholder="서울, Seoul, 원격" /></label>
      <label>갱신 <select className="inp" value={refresh} onChange={(e) => setRefresh(e.target.value)}><option value="daily">매일</option><option value="weekly">매주</option></select></label>
      <ErrorLine error={err} />
      <button className="btn pri" style={{ alignSelf: 'flex-start' }} disabled={yErr} data-testid="job-auto-save" onClick={async () => {
        setErr(null);
        try { onSaved(await api.saveJobAuto({ enabled: on, work24: w24, greenhouse: split(boards).map((b) => b.replace(/^https?:\/\/[^/]*greenhouse\.io\//, '').split(/[/?#]/)[0]), career_years: years === '' ? null : Number(years), locations: split(locs), auto_refresh: refresh })); }
        catch (e: any) { setErr(e?.body || { message: String(e) }); }
      }}>저장</button>
    </div>
  );
}
