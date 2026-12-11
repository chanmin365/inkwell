/**
 * ‘이동…’ 선택창(2026-12-08): 파일을 필름통·폴더 카드로 직접 옮기거나(이동) 그대로 두고 더 담는다(추가로 담기).
 * 이동 = 지금 보고 있는 통(또는 폴더)에서만 빼서 고른 곳에 넣는다. 다른 통의 소속·원본·버전·메모는 그대로.
 * 끝나면 ‘…로 옮겼어요 · 되돌리기’. 메인 카드·필름 컷·검색 결과·필름 드래그가 같은 placeDocument를 쓴다.
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Json, newKey } from '../../api/ApiPort';
import { Ui, useLoad, useUi } from '../../app/context';
import { colorOf } from '../../ui/parts';

export type Place = { kind: 'roll' | 'folder'; id: string; name: string; color?: number | null };

/** 이동·추가로 담기를 보내고 되돌리기 알림을 띄운다. 성공하면 결과, 실패하면 null. */
export async function placeDocument(ui: Ui, documentId: string, to: Place, from: Place | null, mode: 'move' | 'add'): Promise<Json | null> {
  try {
    const r = await ui.api.place(documentId, { kind: to.kind, id: to.id }, from ? { kind: from.kind, id: from.id } : null, mode);
    ui.refresh();
    ui.toast(mode === 'move' ? `‘${r.to.name}’로 옮겼어요 ·` : `‘${r.to.name}’에도 담았어요 ·`, {
      label: '되돌리기',
      run: async () => {
        try { await ui.api.undoPlace(documentId, r.undo); ui.refresh(); ui.toast('되돌렸어요 · 이전 위치 그대로예요'); }
        catch (e: any) { ui.toast(e?.body?.message || '되돌리지 못했어요'); }
      },
    });
    return r;
  } catch (e: any) {
    ui.toast(e?.body?.message || '옮기지 못했어요');
    return null;
  }
}

export function MovePicker() {
  const ui = useUi();
  if (!ui.move) return null;
  return <Picker key={ui.move.documentId} />;
}

function Picker() {
  const ui = useUi();
  const { api } = ui;
  const m = ui.move!;
  const rolls = useLoad(() => api.rolls('targets'), []);
  const folders = useLoad(() => api.folders(), []);
  const places = useLoad(() => api.places(m.documentId), [m.documentId]);
  const [q, setQ] = useState('');
  const [pick, setPick] = useState<Place | null>(null);
  const [from, setFrom] = useState<string>(m.from ? `${m.from.kind}:${m.from.id}` : '');
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const close = () => ui.openMove(null);

  useEffect(() => { inputRef.current?.focus(); }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.preventDefault(); close(); } };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  // 지금 위치: 보고 있던 곳(받았으면) 또는 이 파일이 들어 있는 곳이 하나뿐이면 그곳. 아무 데도 없으면 미분류.
  const here: Place[] = useMemo(() => {
    const p = places.data;
    if (!p) return m.from ? [m.from] : [];
    const xs: Place[] = [...p.rolls.map((r: Json) => ({ kind: 'roll' as const, id: r.id, name: r.name, color: r.color })), ...p.folders.map((f: Json) => ({ kind: 'folder' as const, id: f.id, name: f.name }))];
    if (m.from && !xs.some((x) => x.kind === m.from!.kind && x.id === m.from!.id)) xs.unshift(m.from);
    return xs;
  }, [places.data, m.from]);
  useEffect(() => { if (!m.from && here.length === 1 && !from) setFrom(`${here[0].kind}:${here[0].id}`); }, [here, m.from, from]);
  const fromPlace = here.find((x) => `${x.kind}:${x.id}` === from) || null;
  const unsorted = places.data && !here.length; // 미분류에서 옮기기 = 그곳에 담기

  const all: Place[] = [
    ...((rolls.data?.items || []).filter((r: Json) => r.kind !== 'system').map((r: Json) => ({ kind: 'roll' as const, id: r.roll_id, name: r.name, color: r.color }))),
    ...((folders.data?.items || []).filter((f: Json) => f.id !== m.documentId).map((f: Json) => ({ kind: 'folder' as const, id: f.id, name: f.name }))),
  ];
  const norm = (s: string) => s.replace(/\s+/g, '').toLowerCase();
  const shown = all.filter((x) => !q.trim() || norm(x.name).includes(norm(q)));
  const exact = all.some((x) => norm(x.name) === norm(q));
  const isHere = (x: Place) => here.some((h) => h.kind === x.kind && h.id === x.id);

  const create = async (kind: 'roll' | 'folder') => {
    const name = q.trim();
    if (!name) return;
    setBusy(true);
    try {
      const r = kind === 'roll' ? await api.createRoll(name) : await api.createFolder(newKey(), name);
      setPick(kind === 'roll' ? { kind, id: r.roll_id, name: r.name, color: r.color } : { kind, id: r.document_id, name });
      setQ('');
      rolls.reload(); folders.reload();
    } catch (e: any) { ui.toast(e?.body?.message || '만들지 못했어요'); }
    finally { setBusy(false); }
  };
  const go = async (mode: 'move' | 'add') => {
    if (!pick) return;
    setBusy(true);
    const r = await placeDocument(ui, m.documentId, pick, mode === 'move' ? fromPlace : null, mode);
    setBusy(false);
    if (r) close();
  };
  const canMove = !!pick && !busy && (!!fromPlace || !!unsorted) && !(fromPlace && fromPlace.kind === pick.kind && fromPlace.id === pick.id);

  return (
    <div role="dialog" aria-modal="true" aria-label="파일 이동" data-testid="move-picker" onPointerDown={(e) => { if (e.target === e.currentTarget) close(); }}
      style={{ position: 'fixed', inset: 0, background: 'rgba(32,33,36,.28)', display: 'grid', placeItems: 'center', zIndex: 300 }}>
      <div className="card col" style={{ width: 'min(460px, calc(100vw - 24px))', boxSizing: 'border-box', gap: 12, maxHeight: '80vh' }}>
        <div style={{ fontWeight: 600 }}>‘{m.title}’ 옮기기</div>
        <label className="small">지금 위치
          <select className="inp" style={{ marginLeft: 8 }} value={from} onChange={(e) => setFrom(e.target.value)} aria-label="지금 위치" data-testid="move-from">
            <option value="">{here.length ? '고르지 않음(추가로만 담기)' : '미분류 · 아직 담긴 곳 없음'}</option>
            {here.map((x) => <option key={`${x.kind}:${x.id}`} value={`${x.kind}:${x.id}`}>{x.kind === 'roll' ? '필름통' : '폴더'} · {x.name}</option>)}
          </select>
        </label>
        <input ref={inputRef} className="inp" placeholder="옮길 곳 찾기 · 없으면 새로 만들기" value={q} onChange={(e) => setQ(e.target.value)} aria-label="옮길 곳 찾기" data-testid="move-search" />
        <div className="col" role="listbox" aria-label="옮길 곳" style={{ gap: 2, overflow: 'auto', maxHeight: '40vh' }}>
          {shown.map((x) => (
            <button key={`${x.kind}:${x.id}`} role="option" aria-selected={pick?.kind === x.kind && pick?.id === x.id} data-testid="move-dest" data-kind={x.kind}
              className={`row folder-row${pick?.kind === x.kind && pick?.id === x.id ? ' on' : ''}`} style={{ justifyContent: 'space-between', textAlign: 'left' }} onClick={() => setPick(x)}>
              <span className="row" style={{ gap: 8 }}>
                {x.kind === 'roll'
                  ? <i aria-hidden style={{ width: 12, height: 16, borderRadius: 3, background: colorOf(x), display: 'inline-block', border: '1px solid rgba(0,0,0,.15)' }} />
                  : <span aria-hidden>📁</span>}
                {x.name}
              </span>
              <span className="small muted">{x.kind === 'roll' ? '필름통' : '폴더 카드'}{isHere(x) ? ' · 지금 들어 있음' : ''}</span>
            </button>
          ))}
          {!shown.length && <div className="empty small">맞는 곳이 없어요</div>}
        </div>
        {q.trim() && !exact && (
          <div className="row">
            <button className="btn sm" disabled={busy} onClick={() => create('roll')} data-testid="move-new-roll">새 필름통 ‘{q.trim()}’ 만들기</button>
            <button className="btn sm" disabled={busy} onClick={() => create('folder')} data-testid="move-new-folder">새 폴더 ‘{q.trim()}’ 만들기</button>
          </div>
        )}
        <div className="small muted">{pick ? `고른 곳: ${pick.kind === 'roll' ? '필름통' : '폴더'} ‘${pick.name}’ · ` : ''}이동은 지금 위치에서만 빼요. 다른 통의 소속과 원본·메모는 그대로예요.</div>
        <div className="row" style={{ justifyContent: 'flex-end', flexWrap: 'wrap' }}>
          <button className="btn" onClick={close}>취소 · Esc</button>
          <button className="btn" disabled={!pick || busy} onClick={() => go('add')} data-testid="move-add">추가로 담기</button>
          <button className="btn pri" disabled={!canMove} title={canMove ? '' : '지금 위치를 고르면 이동할 수 있어요'} onClick={() => go('move')} data-testid="move-go">이동</button>
        </div>
      </div>
    </div>
  );
}
