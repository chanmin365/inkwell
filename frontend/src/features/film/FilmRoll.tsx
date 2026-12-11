/**
 * 필름 롤: 카메라 슬롯에서 내려오는 세로 필름(프로토타입 모양). 조작은 SRS R11 + 설계서 §10 제스처 표.
 * 왼쪽 드래그 = 펼침(다음 컷으로), 오른쪽 드래그 = 감기(이전 컷으로). 드래그를 끝낸 동작은 절대 파일 열기가 아니다.
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { Json } from '../../api/ApiPort';
import { STATUS_KO, fmtDate, useLoad, useUi } from '../../app/context';
import { CLASSIFY_LABEL, CoverageNote, FramePreview, Loc, SummaryBlock, colorOf } from '../../ui/parts';
import { placeDocument } from '../move/MovePicker';
import { PointerTrack, classifyPointer, clampIndex, cutsMoved, startPointer, trackPointer } from './gesture';

const TRASH = '__trash'; // 끌기 목적지 선반의 휴지통

export function vgeom(L: { k: number; camS: number; camX: number; camY: number; H: number }) {
  const sc = L.k * L.camS;
  const slotX = L.camX + (211 - 220) * sc, slotY = L.camY + (381 - 235) * sc;
  const fw = 196 * L.k, fh = (fw * 4) / 3, band = 36 * L.k, ch = fh + 24 * L.k, sw = fw + band * 2;
  const visH = L.H - slotY, lead = Math.max(30 * L.k, visH * 0.42 - ch / 2);
  return { sc, slotX, slotY, fw, fh, band, ch, sw, left: slotX - sw / 2, visH, lead, tail: 90 * L.k };
}

const MEMB: Record<string, string> = { confirmed: '내가 확정', auto: 'AI 자동 분류' };

export function FilmRoll({ L, g, rollId, focusDocument }: { L: Json; g: ReturnType<typeof vgeom>; rollId: string; focusDocument?: string }) {
  const ui = useUi();
  const { api, push, toast, refresh, openOriginal } = ui;
  const data = useLoad(() => api.frames(rollId, focusDocument), [rollId, focusDocument]);
  const frames: Json[] = data.data?.frames || [];
  const roll: Json = data.data?.roll;
  const [idx, setIdx] = useState(0);
  const [hover, setHover] = useState<number | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState('');
  const track = useRef<PointerTrack | null>(null);
  const [dragDy, setDragDy] = useState(0);
  const stripRef = useRef<HTMLDivElement>(null);
  const opened = useRef(0); // 시험용: 원문 열기 호출 수(X04)
  // 컷 손잡이로 끌어 다른 필름통에 놓기(필름 좌우 끌기와 따로): 끄는 동안 카드가 포인터를 따라오고 아래에 목적지 선반이 보인다
  const [cutDrag, setCutDrag] = useState<{ f: Json; x: number; y: number; over: string | null } | null>(null);
  const cutPress = useRef<{ f: Json; sx: number; sy: number; moved: boolean } | null>(null);
  const [allRolls, setAllRolls] = useState<Json[]>([]);
  const [sameOpen, setSameOpen] = useState(false);
  const color = roll ? colorOf(roll) : '#D9D9DE';
  const loadRolls = () => api.rolls('targets').then((r: Json) => setAllRolls((r.items || []).filter((x: Json) => x.kind !== 'system'))).catch(() => {});
  const dropTarget = (x: number, y: number): string | null => {
    const el = (document.elementFromPoint(x, y) as HTMLElement | null)?.closest('[data-drop-roll],[data-roll]') as HTMLElement | null;
    const id = el?.dataset.dropRoll || el?.dataset.roll || null;
    return id && id !== rollId && id !== 'roll_unsorted' ? id : null; // 자기 통·미분류 위는 놓을 곳이 아님
  };
  useEffect(() => {
    const move = (e: PointerEvent) => {
      const p = cutPress.current;
      if (!p) return;
      if (!p.moved && Math.hypot(e.clientX - p.sx, e.clientY - p.sy) < 6) return;
      if (!p.moved) { p.moved = true; loadRolls(); }
      setCutDrag({ f: p.f, x: e.clientX, y: e.clientY, over: dropTarget(e.clientX, e.clientY) });
    };
    const up = async (e: PointerEvent) => {
      const p = cutPress.current;
      cutPress.current = null;
      setCutDrag(null);
      if (!p) return;
      if (!p.moved) { ui.openMove({ documentId: p.f.document_id, title: p.f.title, from: roll.kind === 'system' ? null : { kind: 'roll', id: rollId, name: roll.name } }); return; } // 손잡이를 짧게 누르면 선택창
      const target = dropTarget(e.clientX, e.clientY);
      if (!target) { toast('옮기지 않았어요 · 필름통 위에 놓으면 옮겨요'); return; }
      if (target === TRASH) { // 휴지통에 놓으면 자료 전체를 휴지통으로(R09). 되돌리면 모든 필름 소속·메모가 함께 돌아온다
        const did = p.f.document_id;
        try { await api.trash(did); } catch (err: any) { toast(err?.body?.message || '휴지통으로 옮기지 못했어요'); return; }
        refresh();
        toast(`‘${p.f.title}’ 자료를 휴지통으로 옮겼어요 ·`, { label: '되돌리기', run: async () => { await api.restore(did); toast('되돌렸어요 · 필름 소속과 메모도 그대로예요'); refresh(); } });
        return;
      }
      const t = allRolls.find((r) => r.roll_id === target) || { roll_id: target, name: '필름통' };
      await placeDocument(ui, p.f.document_id, { kind: 'roll', id: target, name: t.name }, roll.kind === 'system' ? null : { kind: 'roll', id: rollId, name: roll.name }, 'move');
    };
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape' && cutPress.current) { e.stopImmediatePropagation(); cutPress.current = null; setCutDrag(null); toast('옮기기를 취소했어요'); } };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    window.addEventListener('keydown', key, true);
    return () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); window.removeEventListener('keydown', key, true); };
  });

  useEffect(() => {
    if (data.data?.position != null) setIdx(data.data.position);
  }, [data.data?.position]);
  useEffect(() => { setIdx((i) => clampIndex(i, frames.length)); }, [frames.length]);

  const go = (i: number) => { setIdx(clampIndex(i, frames.length)); setHover(null); };
  const openCut = (f: Json) => {
    opened.current += 1;
    (window as any).__inkwellOpenCount = ((window as any).__inkwellOpenCount || 0) + 1;
    if (f.kind === 'folder') { push({ t: 'detail', documentId: f.document_id }); return; } // 폴더는 원래 구조 탐색 화면으로
    const ev = f.preview?.[0];
    openOriginal(f.version_id, ev ? { kind: 'segment', segment_id: ev.segment_id } : undefined, f.title);
  };

  // 키보드: ←/→(그리고 ↑/↓)로 한 컷, Enter로 원문. 끝에서 멈춘다(컷이 하나면 유지).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (ui.stack.length || ui.viewer || renaming || ui.move || cutPress.current) return;
      if (['ArrowRight', 'ArrowDown'].includes(e.key)) { e.preventDefault(); go(idx + 1); }
      if (['ArrowLeft', 'ArrowUp'].includes(e.key)) { e.preventDefault(); go(idx - 1); }
      if (e.key === 'Enter' && frames[idx]) openCut(frames[idx]);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  // 휠 한 번 = 한 컷(포인터 위치가 선택을 덮지 않음)
  const wheelLock = useRef(0);
  const onWheel = (e: React.WheelEvent) => {
    const now = performance.now();
    if (now - wheelLock.current < 220) return;
    wheelLock.current = now;
    const d = Math.abs(e.deltaY) > Math.abs(e.deltaX) ? e.deltaY : e.deltaX;
    if (Math.abs(d) < 2) return;
    go(idx + (d > 0 ? 1 : -1));
  };

  const cellAt = (clientY: number) => {
    const r = stripRef.current?.getBoundingClientRect();
    if (!r) return -1;
    const y = clientY - r.top + idx * g.ch - g.lead;
    const i = Math.floor(y / g.ch);
    return i >= 0 && i < frames.length ? i : -1;
  };

  const onDown = (e: React.PointerEvent) => {
    track.current = startPointer(e.clientX, e.clientY);
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  };
  const onMove = (e: React.PointerEvent) => {
    if (!track.current) {
      const i = cellAt(e.clientY);
      setHover(i >= 0 ? i : null);
      return;
    }
    track.current = trackPointer(track.current, e.clientX, e.clientY);
    if (track.current.passedThreshold && track.current.axis === 'x') setDragDy(-track.current.dx * 0.5); // 끄는 동안 필름이 따라 움직임
  };
  const onUp = (e: React.PointerEvent) => {
    const t = track.current;
    track.current = null;
    setDragDy(0);
    if (!t) return;
    const v = classifyPointer(t);
    if (v.kind === 'click') {
      const i = cellAt(e.clientY);
      if (i < 0) return;
      if (i === idx) openCut(frames[i]); // 선택된 컷을 다시 누르면 원문
      else go(i); // 처음 누르면 선택 → 파일 정보·요약
    } else if (v.kind === 'drag' && v.direction !== 'none') {
      const n = Math.max(1, cutsMoved(t.dx, g.fw * 0.6));
      go(idx + (v.direction === 'unroll' ? n : -n));
    }
    // 끌었다 제자리(direction none)·수직은 현재 컷 유지, 파일을 열지 않음
  };

  const cur = frames[hover ?? idx];
  const holes = `repeating-linear-gradient(180deg, transparent 0 ${7 * L.k}px, #F4F4F5 ${7 * L.k}px ${21 * L.k}px, transparent ${21 * L.k}px ${28 * L.k}px)`;
  const side = (
    <>
      <span className="sp" style={{ left: g.band * 0.28, width: g.band * 0.4, background: holes }} />
      <span className="sp" style={{ right: g.band * 0.28, width: g.band * 0.4, background: holes }} />
    </>
  );
  const headLeft = 40 * L.k + L.canW * 0.95 + 18;
  const dl = g.left + g.sw + 48 * L.k;
  // 좁은 화면(폭 700 미만): 제목은 카메라 위 전체 폭 띠로, 자료 정보는 아래에서 올라오는 시트로(글자 단위 줄바꿈 방지)
  const narrow = L.W < 700;
  const headStyle: React.CSSProperties = narrow
    ? { position: 'fixed', left: 8, right: 8, top: 8, zIndex: 41, pointerEvents: 'auto', userSelect: 'text', background: '#fff', borderRadius: 10, padding: '44px 12px 10px', boxShadow: '0 10px 24px -16px rgba(32,33,36,.5)', maxHeight: '34vh', overflowY: 'auto' }
    : { position: 'absolute', left: headLeft, top: 36 * L.k, width: Math.max(220, g.left - headLeft - 40), zIndex: 40, pointerEvents: 'auto', userSelect: 'text' };
  const infoStyle: React.CSSProperties = narrow
    ? { position: 'fixed', left: 0, right: 0, bottom: 0, maxHeight: '46vh', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8, zIndex: 41, pointerEvents: 'auto', userSelect: 'text', background: '#fff', borderRadius: '12px 12px 0 0', padding: '10px 10px 14px', boxShadow: '0 -12px 28px -16px rgba(32,33,36,.5)' }
    : { position: 'absolute', left: dl, top: g.slotY + 24 * L.k, width: Math.min(460, L.W - dl - 40), display: 'flex', flexDirection: 'column', gap: 8, zIndex: 25, pointerEvents: 'auto', userSelect: 'text' };

  const setMember = async (state: 'confirmed' | 'excluded') => {
    if (!cur) return;
    try {
      await api.setMember(rollId, cur.document_id, state);
      toast(state === 'confirmed' ? '이 통에 확정했어요 · 재분류가 바꾸지 않아요' : '이 통에서만 뺐어요 · 원본과 다른 통은 그대로예요');
      refresh();
    } catch (e: any) { toast(e?.body?.message || '바꾸지 못했어요'); }
  };

  if (data.error) return <div className="card" style={{ position: 'absolute', left: headLeft, top: 36 * L.k, zIndex: 40 }}>{data.error.message}</div>;
  if (!roll) return null;
  return (
    <div style={{ position: 'absolute', inset: 0, zIndex: narrow ? 45 : 25, pointerEvents: 'none' }}>
      <div data-testid="film-head" style={headStyle}>
        {renaming ? (
          <div className="row">
            <input className="inp" style={{ width: 200 }} value={name} onChange={(e) => setName(e.target.value)} aria-label="필름통 이름" />
            <button className="btn pri" onClick={async () => { try { await api.renameRoll(rollId, name, roll.revision); setRenaming(false); refresh(); data.reload(); } catch (e: any) { toast(e?.body?.message || '바꾸지 못했어요'); } }}>저장</button>
            <button className="btn" onClick={() => setRenaming(false)}>취소</button>
          </div>
        ) : (
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap' }}>
            <i aria-hidden data-testid="roll-color" data-color={color} style={{ width: 14, height: 20, borderRadius: 3, background: color, display: 'inline-block', alignSelf: 'center', border: '1px solid rgba(0,0,0,.15)' }} />
            <span style={{ fontSize: 22, fontWeight: 600 }}>{roll.name}</span>
            <span className="lbl" style={{ color: '#25262A' }}>{frames.length}컷{roll.kind === 'category' ? '' : ` · ${roll.kind === 'system' ? '시스템 통' : roll.user_named ? '내가 정한 이름' : roll.kind === 'purpose' ? '요청으로 모음' : 'AI가 묶음'}`}</span>
            {roll.kind === 'category' && <span className="tag dash" data-testid="fixed-roll" title="기본 필름통은 이름과 색이 고정돼 있어요">고정 카테고리</span>}
            {!['system', 'category'].includes(roll.kind) && <button className="lnk" style={{ fontSize: 13 }} onClick={() => { setName(roll.name); setRenaming(true); }}>이름 바꾸기</button>}
            {!['system', 'category'].includes(roll.kind) && <button className="lnk" style={{ fontSize: 13 }} data-testid="same-topic" onClick={() => { setSameOpen((x) => !x); loadRolls(); }}>같은 주제로 지정</button>}
          </div>
        )}
        {sameOpen && (
          <div className="card col" style={{ marginTop: 8, gap: 6 }} data-testid="same-topic-list">
            <div className="small">‘{roll.name}’ 통과 같은 주제인 통을 고르면 같은 색이 돼요 · 파일 구성은 그대로예요</div>
            {allRolls.filter((r) => r.roll_id !== rollId).map((r) => (
              <button key={r.roll_id} className="row folder-row" style={{ textAlign: 'left', gap: 8 }} onClick={async () => {
                try { await api.sameTopic(rollId, r.roll_id); setSameOpen(false); toast(`‘${roll.name}’ 통을 ‘${r.name}’ 통과 같은 주제 색으로 맞췄어요`); refresh(); }
                catch (e: any) { toast(e?.body?.message || '바꾸지 못했어요'); }
              }}><i aria-hidden style={{ width: 12, height: 16, borderRadius: 3, background: colorOf(r), display: 'inline-block' }} />{r.name}</button>
            ))}
            <button className="btn sm" style={{ alignSelf: 'flex-start' }} onClick={() => setSameOpen(false)}>닫기</button>
          </div>
        )}
        {roll.reason && <div style={{ fontSize: 14, lineHeight: 1.55, marginTop: 8 }}>{roll.reason}</div>}
        <div className="row" style={{ marginTop: 10 }}>{(roll.tags || []).slice(0, 3).map((t: string) => <span key={t} className="chip">{t}</span>)}</div>
        {roll.example && <div style={{ fontSize: 13, lineHeight: 1.55, marginTop: 10 }}><span className="lbl" style={{ color: '#25262A' }}>근거 예시</span><br /><span className="ev">{roll.example.quote}</span> <Loc ev={roll.example} /></div>}
      </div>
      <button className="btn" data-testid="film-close" style={narrow ? { position: 'fixed', top: 14, right: 16, zIndex: 42, pointerEvents: 'auto' } : { position: 'absolute', top: 28, right: 32, zIndex: 40, pointerEvents: 'auto' }} onClick={() => ui.closeRoll()}>카메라로 돌아가기{narrow ? '' : ' · Esc'}</button>

      <div id="vstrip" ref={stripRef} data-testid="film-strip" data-color={color} style={{ left: g.left, top: g.slotY, width: g.sw, height: g.visH, pointerEvents: 'auto', boxShadow: `inset 5px 0 0 ${color}, inset -5px 0 0 ${color}` }}
        onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={() => { track.current = null; setDragDy(0); }} onPointerLeave={() => !track.current && setHover(null)} onWheel={onWheel}
        aria-label="필름 컷 목록 — 왼쪽으로 끌면 펼치고 오른쪽으로 끌면 감아요. 누르면 선택, 다시 누르면 원문" role="listbox">
        <div id="vreel" style={{ transform: `translateY(${-(idx * g.ch) + dragDy}px)`, transition: dragDy ? 'none' : 'transform 420ms var(--ease)' }}>
          <div className="vseg" style={{ height: g.lead }}>{side}</div>
          {frames.map((f, i) => (
            <div key={f.document_id} className={`vcell${i === idx || i === hover ? ' on' : ''}`} style={{ height: g.ch }} role="option" aria-selected={i === idx} data-doc={f.document_id}>
              {side}
              <div className="pic" style={{ left: g.band, top: 12 * L.k, width: g.fw, height: g.fh, fontSize: g.fw / 24, opacity: cutDrag?.f.document_id === f.document_id ? 0.35 : 1 }}><FramePreview f={f} api={api} /></div>
              <button className="cut-handle" data-testid="cut-handle" data-doc={f.document_id} aria-label={`${f.title} 다른 필름통으로 옮기기 — 끌어서 놓거나 누르면 선택창`} title="끌어서 다른 필름통에 놓기 · 누르면 이동…"
                style={{ position: 'absolute', left: g.band + g.fw - 30 * L.k, top: 18 * L.k, width: 26 * L.k, height: 26 * L.k, fontSize: 14 * L.k, zIndex: 3, cursor: 'grab', touchAction: 'none', borderRadius: 6, border: '1px solid rgba(0,0,0,.2)', background: 'rgba(255,255,255,.92)', padding: 0, lineHeight: 1 }}
                onPointerDown={(e) => { if (e.button !== 0) return; e.stopPropagation(); e.preventDefault(); cutPress.current = { f, sx: e.clientX, sy: e.clientY, moved: false }; setHover(null); setCutDrag(null); }}
                onClick={(e) => e.stopPropagation()}>⠿</button>
              <span className="num" style={{ left: g.band * 0.02, top: g.ch * 0.42, fontSize: Math.max(9, 11 * L.k) }}>{i + 1}</span>
              <span className="num" style={{ right: g.band * 0.02, top: g.ch * 0.42, fontSize: Math.max(9, 11 * L.k) }}>{i + 1}A ▷</span>
            </div>
          ))}
          <div className="vtail" style={{ height: g.tail }}>{side}</div>
        </div>
      </div>

      <div data-testid="film-info" style={infoStyle}>
        <div className="row">
          <button className="btn sm" onClick={() => go(idx - 1)} disabled={idx <= 0}>◀ 이전 컷</button>
          <span className="mono" style={{ fontSize: 12 }}>{frames.length ? idx + 1 : 0} / {frames.length}</span>
          <button className="btn sm" onClick={() => go(idx + 1)} disabled={idx >= frames.length - 1}>다음 컷 ▶</button>
        </div>
        <div style={{ fontSize: 12, color: '#25262A', display: narrow ? 'none' : undefined }}>왼쪽으로 끌면 펼치고 오른쪽으로 끌면 감아요 · ←/→ · 컷을 다시 누르거나 Enter로 원문</div>
        {cur && (
          <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 8, boxShadow: '0 18px 34px -18px rgba(32,33,36,.35)' }}>
            <div className="mono" style={{ fontSize: 12, color: '#54565D' }}>{(cur.ext || cur.format || '').toUpperCase()} · {roll.name} · {roll.kind === 'system' ? '미분류' : cur.membership ? (cur.membership.origin === 'request' && cur.membership.state === 'auto' ? '요청으로 추가' : MEMB[cur.membership.state]) : ''}</div>
            <div style={{ fontSize: 18, fontWeight: 600, lineHeight: 1.4 }}>{cur.title}</div>
            {cur.classify_state !== 'sorted' && cur.kind !== 'folder' && <div><span className="tag dash">{CLASSIFY_LABEL[cur.classify_state]}</span>{cur.classify_state === 'unsorted' && <button className="lnk small" style={{ marginLeft: 8 }} onClick={async () => { await api.reanalyze(cur.document_id, 'classify'); toast('다시 분류할게요 · 직접 확정하거나 뺀 소속은 그대로예요'); }}>다시 분류</button>}</div>}
            {cur.kind === 'folder' ? <div className="small" data-testid="frame-folder">📁 폴더 카드 · {cur.summary} · 열면 원래 하위 폴더 구조대로 볼 수 있어요</div>
              : <SummaryBlock d={cur} onRedo={async () => { await api.reanalyze(cur.document_id, 'summary'); toast('요약을 다시 만들게요'); }} />}
            {cur.preview?.[0] && <div className="row"><span className="lbl">원문</span><span className="ev" style={{ fontSize: 13 }}>{cur.preview[0].text.slice(0, 80)}</span><span className="mono small muted">{cur.preview[0].label}</span></div>}
            <CoverageNote cov={cur.coverage} />
            {cur.annotations?.length > 0 && <div style={{ fontSize: 13 }}><span className="lbl">내 메모 · </span>{cur.annotations.map((a: Json) => a.body).join(' · ')}</div>}
            <div className="small muted">담긴 필름 · {cur.rolls?.length ? cur.rolls.map((r: Json) => r.name + (r.state === 'confirmed' ? ' (확정)' : '')).join(' · ') : '미분류'}</div>
            <div className="row">
              <button className="btn pri" onClick={() => (cur.kind === 'folder' ? push({ t: 'detail', documentId: cur.document_id }) : openCut(cur))}>{cur.kind === 'folder' ? '폴더 열기' : '원문 열기'}</button>
              <button className="btn" onClick={() => push({ t: 'detail', documentId: cur.document_id })}>자료 상세</button>
              <button className="btn" data-testid="cut-move" onClick={() => ui.openMove({ documentId: cur.document_id, title: cur.title, from: roll.kind === 'system' ? null : { kind: 'roll', id: rollId, name: roll.name } })}>이동…</button>
              {roll.kind !== 'system' && cur.membership?.state !== 'confirmed' && <button className="btn" onClick={() => setMember('confirmed')}>이 통에 확정</button>}
              {roll.kind !== 'system' && <button className="btn" onClick={() => setMember('excluded')}>이 통에서 빼기</button>}
            </div>
          </div>
        )}
        {!frames.length && <div className="empty">이 통에 보이는 자료가 없어요</div>}
      </div>
      {cutDrag && (
        <>
          <div data-testid="cut-ghost" style={{ position: 'fixed', left: cutDrag.x + 12, top: cutDrag.y + 12, width: 170, zIndex: 120, pointerEvents: 'none', background: '#fff', borderRadius: 8, padding: '8px 10px', boxShadow: '0 14px 30px -12px rgba(32,33,36,.45)', border: `2px solid ${cutDrag.over ? (cutDrag.over === TRASH ? '#B3261E' : colorOf(allRolls.find((r) => r.roll_id === cutDrag.over) || {})) : color}`, fontSize: 13 }}>
            <b style={{ display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{cutDrag.f.title}</b>
            <span className="small muted">{cutDrag.over === TRASH ? '휴지통에 놓기 · 되돌릴 수 있어요' : cutDrag.over ? `‘${allRolls.find((r) => r.roll_id === cutDrag.over)?.name || '필름통'}’에 놓기` : '다른 필름통 위에 놓으세요 · Esc 취소'}</span>
          </div>
          <div data-testid="drop-shelf" role="list" aria-label="옮길 필름통" style={{ position: 'fixed', left: 0, right: 0, bottom: 0, zIndex: 110, pointerEvents: 'auto', display: 'flex', gap: 10, padding: '12px 24px 16px', overflowX: 'auto', background: 'rgba(255,255,255,.94)', borderTop: '1px solid var(--rule2, #ddd)', boxShadow: '0 -10px 30px -18px rgba(32,33,36,.4)' }}>
            <span className="small muted" style={{ alignSelf: 'center', whiteSpace: 'nowrap' }}>여기에 놓으면 옮겨요 · 휴지통은 자료 전체</span>
            <div role="listitem" data-drop-roll={TRASH} data-testid="drop-trash" aria-label="휴지통"
              style={{ order: 1, marginLeft: 'auto', position: 'sticky', right: 0, flex: 'none', display: 'flex', alignItems: 'center', gap: 8, padding: '8px 14px', borderRadius: 10, whiteSpace: 'nowrap', border: `2px solid ${cutDrag.over === TRASH ? '#B3261E' : 'rgba(0,0,0,.12)'}`, background: cutDrag.over === TRASH ? '#FCEEEE' : '#fff', color: cutDrag.over === TRASH ? '#B3261E' : undefined, fontWeight: cutDrag.over === TRASH ? 700 : 400 }}>
              <span aria-hidden>🗑</span>휴지통
            </div>
            {allRolls.filter((r) => r.roll_id !== rollId).map((r) => (
              <div key={r.roll_id} role="listitem" data-drop-roll={r.roll_id} data-testid="drop-roll"
                style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '8px 12px', borderRadius: 10, whiteSpace: 'nowrap', border: `2px solid ${cutDrag.over === r.roll_id ? '#25262A' : 'transparent'}`, background: cutDrag.over === r.roll_id ? '#F4F4F5' : 'transparent', fontWeight: cutDrag.over === r.roll_id ? 700 : 400 }}>
                <i aria-hidden style={{ width: 14, height: 20, borderRadius: 3, background: colorOf(r), display: 'inline-block', border: '1px solid rgba(0,0,0,.15)' }} />{r.name}
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
