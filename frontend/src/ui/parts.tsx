/** 공통 조각: 필름통 그림(프로토타입 canArt), 컷 미리보기, 근거 위치 버튼, 하이라이트. */
import React from 'react';
import type { Evidence, Json } from '../api/ApiPort';
import { useUi } from '../app/context';

export const PALETTE = ['#E9C46A', '#E76F51', '#8AB17D', '#7FA7C9', '#C9A0DC', '#F4A261', '#86C5BB', '#D4A373'];
export const rollColor = (id: string) => PALETTE[[...id].reduce((a, c) => (a * 31 + c.charCodeAt(0)) >>> 0, 7) % PALETTE.length];
/** 통의 주제 색: 서버가 주제마다 저장한 색 번호(같은 주제 = 같은 색). 미분류는 회색, 아직 번호가 없으면 예전처럼 ID로. */
export const colorOf = (r: { kind?: string; color?: number | null; roll_id?: string; id?: string }) =>
  r.kind === 'system' ? '#D9D9DE' : r.color != null ? PALETTE[r.color % PALETTE.length] : rollColor(r.roll_id || r.id || '');

/** 필름통 그림 — em 단위(부모 font-size = 폭/10). 프로토타입 canArt를 JSX로 옮김. */
export function CanArt({ color, count, band, reco, tongue }: { color: string; count: string; band: string; reco: boolean; tongue: boolean }) {
  const ridge = 'repeating-linear-gradient(90deg,rgba(0,0,0,.18) 0 .08em,rgba(255,255,255,.18) .08em .16em),linear-gradient(90deg,#6c6e73,#e6e7e9 30%,#f4f5f6 40%,#a3a5aa 70%,#5d5f64)';
  return (
    <>
      <div style={{ position: 'absolute', left: '.2em', right: '.2em', bottom: '.2em', height: '1.8em', borderRadius: '50%', background: 'radial-gradient(ellipse,rgba(20,20,22,.4),rgba(20,20,22,0) 70%)' }} />
      {tongue && (
        <div style={{ position: 'absolute', left: '-3.4em', top: '4.6em', width: '3.6em', height: '5.4em', background: '#1D1B1A', clipPath: 'polygon(0 34%, 42% 0, 100% 0, 100% 100%, 0 100%)' }}>
          <div style={{ position: 'absolute', left: 0, right: 0, top: '.35em', height: '.55em', background: 'repeating-linear-gradient(90deg,transparent 0 .3em,#F8F8FA .3em .75em,transparent .75em 1.05em)' }} />
          <div style={{ position: 'absolute', left: 0, right: 0, bottom: '.35em', height: '.55em', background: 'repeating-linear-gradient(90deg,transparent 0 .3em,#F8F8FA .3em .75em,transparent .75em 1.05em)' }} />
        </div>
      )}
      <div style={{ position: 'absolute', left: '-.45em', top: '3.6em', bottom: '3.4em', width: '1.3em', borderRadius: '.45em 0 0 .45em', background: 'linear-gradient(90deg,#0c0c0d,#1f1f21 55%,#55575b 85%,#8e9095)' }} />
      <div style={{ position: 'absolute', top: '2.9em', bottom: '2.6em', left: '.55em', right: '.55em', background: color, display: 'flex', flexDirection: 'column', alignItems: 'center', overflow: 'hidden', color: '#1A1B1D', boxShadow: reco ? '0 0 0 .3em #202124' : undefined }}>
        <div style={{ position: 'relative', width: '100%', background: '#151516', color: '#F4F5F6', textAlign: 'center', fontSize: '.78em', letterSpacing: '.32em', padding: '.45em 0' }}>{band}</div>
        <div style={{ position: 'relative', flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: '.15em' }}>
          <div className="mono" style={{ fontSize: '2.6em', fontWeight: 500, lineHeight: 1 }}>{count}</div>
          <div className="mono" style={{ fontSize: '.85em', letterSpacing: '.18em' }}>EXP · 135</div>
        </div>
        <div style={{ position: 'relative', width: '100%', height: '.55em', background: '#151516' }} />
        <div style={{ position: 'absolute', inset: 0, background: 'linear-gradient(90deg,rgba(0,0,0,.5) 0%,rgba(0,0,0,.1) 16%,rgba(255,255,255,.38) 30%,rgba(255,255,255,0) 44%,rgba(0,0,0,.08) 68%,rgba(0,0,0,.55) 100%)' }} />
      </div>
      <div style={{ position: 'absolute', left: '4em', bottom: '.9em', width: '2em', height: '1em', borderRadius: '0 0 50% 50% / 0 0 .45em .45em', background: 'linear-gradient(90deg,#2a2b2e,#6c6e73 45%,#1d1e20)' }} />
      <div style={{ position: 'absolute', left: '.15em', right: '.15em', bottom: '1.5em', height: '1.3em', borderRadius: '0 0 50% 50% / 0 0 .65em .65em', background: ridge }} />
      <div style={{ position: 'absolute', left: '.15em', right: '.15em', top: '2em', height: '1.1em', background: ridge }} />
      <div style={{ position: 'absolute', left: '.15em', right: '.15em', top: '1.3em', height: '1.4em', borderRadius: '50%', background: 'radial-gradient(ellipse at 50% 40%,#f4f5f6,#c3c5c9 55%,#8c8e93 80%)', boxShadow: 'inset 0 0 0 .18em rgba(0,0,0,.12)' }} />
      <div style={{ position: 'absolute', left: '3.7em', top: '-.4em', width: '2.6em', height: '2.3em' }}>
        <div style={{ position: 'absolute', left: 0, right: 0, top: '.45em', bottom: 0, background: 'linear-gradient(90deg,#3a3b3e,#9a9ca1 35%,#d8dadd 45%,#6f7175 80%,#3a3b3e)' }} />
        <div style={{ position: 'absolute', left: 0, top: 0, width: '2.6em', height: '.9em', borderRadius: '50%', background: 'radial-gradient(ellipse at 50% 40%,#e6e7e9,#7d7f84)' }} />
      </div>
    </>
  );
}

const FMT: Record<string, string> = { pdf: 'PDF', image: 'IMAGE', xlsx: 'XLSX', csv: 'CSV', pptx: 'SLIDE', docx: 'DOCX', hwp: 'HWP', hwpx: 'HWPX', text: 'MEMO', folder: 'FOLDER', md: 'MD', code: 'CODE', url: 'LINK', subtitle: 'VTT' };

/** 컷 미리보기: 서버가 준 앞부분 구간을 그린다(이미지는 원본 썸네일). */
export function FramePreview({ f, api }: { f: Json; api: { originalUrl: (v: string) => string } }) {
  if (f.format === 'image' && f.version_id) {
    return (
      <div className="prev" style={{ padding: 0 }}>
        <img src={api.originalUrl(f.version_id)} alt="" style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
        <div className="mono" style={{ position: 'absolute', left: '1em', top: '1em', fontSize: '.85em', background: 'rgba(255,255,255,.8)', padding: '.2em .5em', borderRadius: '.3em' }}>IMAGE</div>
      </div>
    );
  }
  const rows = (f.preview || []).slice(0, 6);
  return (
    <div className="prev">
      <div className="mono" style={{ fontSize: '.9em', color: '#54565D' }}>{FMT[f.format] || (f.ext || '').toUpperCase() || 'FILE'}</div>
      <div className="pt">{f.title}</div>
      {rows.map((p: Json) => <div key={p.segment_id} className="pl">{p.text.slice(0, 90)}</div>)}
      {!rows.length && <div className="pl" style={{ color: '#888' }}>{f.format === 'folder' ? (f.summary || '폴더') : f.text_status === 'unsupported' ? '원본만 보관' : '분석 대기'}</div>}
    </div>
  );
}

/** 근거 위치 버튼: 누르면 그 버전의 그 위치가 열린다. */
export function Loc({ ev, title }: { ev: Evidence | Json; title?: string }) {
  const { openOriginal } = useUi();
  if (!ev) return null;
  return (
    <button className="locb" onClick={(e) => { e.stopPropagation(); openOriginal(ev.version_id, { ...ev.locator, segment_id: ev.segment_id, quote: ev.quote }, title); }} title={ev.quote}>
      {ev.label || ev.locator?.kind}
    </button>
  );
}

export function Highlight({ text, terms }: { text: string; terms: string[] }) {
  const ts = terms.filter((t) => t && t.length > 0).map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  if (!ts.length) return <>{text}</>;
  const re = new RegExp(`(${ts.join('|')})`, 'gi');
  return <>{text.split(re).map((p, i) => (i % 2 ? <mark key={i} className="m">{p}</mark> : <React.Fragment key={i}>{p}</React.Fragment>))}</>;
}

export function ErrorLine({ error }: { error: Json | null }) {
  if (!error) return null;
  return <div className="empty" role="alert">{error.message || '문제가 생겼어요'}</div>;
}

/** 일부만 처리한 범위 표시: 본문 추출(쪽)과 AI 분석(구간) 범위를 따로 보여준다. */
export function CoverageNote({ cov }: { cov: Json }) {
  if (!cov) return null;
  const parts: string[] = [];
  if (cov.failed_pages?.length) parts.push(`본문: ${cov.pages}쪽 중 ${cov.failed_pages.map((p: number) => 'p.' + p).join(', ')} 글자 못 찾음`);
  if (cov.ai_total_segments) parts.push(cov.ai_partial
    ? `AI 분석: 구간 ${cov.ai_segments}/${cov.ai_total_segments}개 (빠진 구간 ${cov.ai_skipped.map((s: Json) => `${s.from}–${s.to}`).join(', ')}) · 검색·답은 전체 본문으로 해요`
    : cov.ai_calls > 1 ? `AI 분석: 전체 ${cov.ai_total_segments}개 구간(${cov.ai_calls}번에 나눠 분석)` : `AI 분석 · 전체 ${cov.ai_total_segments}개 구간 분석 완료`);
  if (!parts.length) return null;
  return <div className="small muted" data-testid="coverage">{parts.join(' · ')}</div>;
}

/** 요약 상태 표시: 대기 중 / 요약 중 / 빠른 요약 · 일부 구간 기준 / 전체 요약. 값은 서버 판정(summary_state). */
export function SummaryBlock({ d, onRedo }: { d: Json; onRedo?: () => void }) {
  const st = d.summary_state;
  if (d.summary) {
    return (
      <div style={{ fontSize: 14, lineHeight: 1.6 }} data-testid="summary">
        {st === 'partial' && <span className="tag dash" style={{ marginRight: 6 }} data-testid="summary-partial">빠른 요약 · 일부 {d.format === 'pptx' ? '슬라이드' : '구간'} 기준</span>}
        {st === 'running' && <span className="tag dash" style={{ marginRight: 6 }}>요약 다시 만드는 중</span>}
        <span className="lbl">AI 요약 · </span>{d.summary}
        {st === 'partial' && d.analysis_pending && <div className="small muted">전체 분석이 끝나면 전체 요약으로 바뀌어요</div>}
      </div>
    );
  }
  const label = st === 'queued' ? '요약 대기 중 · 앞 작업이 끝나면 시작해요' : st === 'running' ? '요약 중…' : st === 'failed' ? '요약을 만들지 못했어요' : '요약 없음';
  return (
    <div className="small" style={{ color: '#54565D' }} data-testid="summary-state">
      {label}{onRedo && (st === 'failed' || st === 'none') && <> · <button className="lnk small" onClick={onRedo}>요약 다시 만들기</button></>}
    </div>
  );
}

export const CLASSIFY_LABEL: Record<string, string> = { summarizing: '요약 중', classifying: '분류 중', unsorted: '근거 부족으로 미분류', unreadable: '본문 추출 불가 · 원본 보관', unsupported: '지원 범위 밖 · 원본만 보관', failed: '분석 실패 · 재시도', waiting: '분류 대기', sorted: '' };

/** 통 이름 표기: 사용자가 쓴 이름은 그대로, 이미 ‘통’으로 끝나면 ‘통’을 덧붙이지 않는다(서버 roll_ref와 같은 규칙). */
export const rollRef = (name: string) => { const n = (name || '').trim(); return n.endsWith('통') ? `‘${n}’` : `‘${n}’ 통`; };
