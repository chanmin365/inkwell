/**
 * 메인 화면: 즉석카메라(드롭=저장, 누르면 노트북 카메라 촬영) · 즉석 사진 더미 · 필름통 독 · 세로 필름 롤.
 * 모양과 움직임은 프로토타입 기준, 값과 상태는 모두 서버(ApiPort) 응답이다(원칙 13).
 */
import { placeSide } from './side';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, Json, newKey } from '../../api/ApiPort';
import { STATUS_KO, fmtDate, useLoad, useUi } from '../../app/context';
import { CanArt, FramePreview, colorOf } from '../../ui/parts';
import { FilmRoll, vgeom } from '../film/FilmRoll';
import { SearchBar } from '../search/SearchBar';
import { filterEntries } from './ignore';
import { PrintCard, PrintJob, Printout, fileKind, reducedMotion, setSound, shutterSound, soundOn } from './Printout';
import { UploadEntry, UploadItem, entriesFromDataTransfer, entriesFromFileList, keyOf, planBatches, summarize } from './uploader';

export function useViewport() {
  const [s, set] = useState({ w: window.innerWidth, h: window.innerHeight });
  useEffect(() => {
    const on = () => set({ w: window.innerWidth, h: window.innerHeight });
    window.addEventListener('resize', on);
    return () => window.removeEventListener('resize', on);
  }, []);
  return s;
}

export function layout(W: number, H: number, film: boolean) {
  const k = Math.max(0.6, Math.min(W / 1440, H / 900));
  const camW = 440 * k, camH = 470 * k, camS = film ? 0.56 : 1;
  const camX = W * 0.5;
  const camY = film ? 8 + (camH * camS) / 2 : H * 0.43;
  const canW = 64 * k, canH = canW * 1.5;
  const sp = (film ? 92 : 96) * k;
  const sy = film ? H - 36 - canH * 0.6 : H - 28 - 46 - canH * 0.3;
  return { W, H, k, film, camW, camH, camS, camX, camY, canW, canH, sp, sy };
}

/** 받침에 따라 ‘과/와’(한글이 아니면 ‘와’). */
const wa = (w: string) => { const c = w.charCodeAt(w.length - 1); return c >= 0xac00 && c <= 0xd7a3 && (c - 0xac00) % 28 ? '과' : '와'; };
const LARGE_IMPORT = 200; // 이보다 많으면 올리기 전에 한 번 묻는다
const DRAG_PX = 6; // 이만큼 움직여야 드래그(그보다 짧으면 클릭)
const CARD_W = 200, CARD_H = 232, TOP_MIN = 88;
/** 카드 왼쪽 위 좌표를 화면 안으로(창 크기가 줄어도 카드가 바깥에 갇히지 않게). */
export function clampCard(x: number, y: number, W: number, H: number): [number, number] {
  return [Math.min(Math.max(8, x), Math.max(8, W - CARD_W - 8)), Math.min(Math.max(TOP_MIN, y), Math.max(TOP_MIN, H - CARD_H - 8))];
}
function overEl(el: HTMLElement | null, x: number, y: number): boolean {
  if (!el) return false;
  const r = el.getBoundingClientRect();
  const pad = 14; // 작은 글자 버튼이라 놓기 쉽게 여유
  return x >= r.left - pad && x <= r.right + pad && y >= r.top - pad && y <= r.bottom + pad;
}

interface JobLine { key: string; name: string; status: string; message?: string; documentId?: string; retry?: () => void }

export function Home({ onDemo }: { onDemo?: () => void }) {
  const ui = useUi();
  const { api, push, toast, refresh, activeRoll, openRoll, closeRoll, highlightRolls } = ui;
  const { w: W, h: H } = useViewport();
  const film = !!activeRoll;
  // 좁은 화면(폭 600 미만): 상단이 여러 줄이 되므로 실제 높이를 재서 최근 자료 띠와 카메라를 그 아래에 둔다
  const phone = W < 600 && !film;
  const topRef = useRef<HTMLDivElement>(null);
  const [topH, setTopH] = useState(84);
  useEffect(() => { const b = topRef.current?.getBoundingClientRect().bottom; if (b && Math.abs(b - topH) > 1) setTopH(b); });
  const L0 = layout(W, H, film);
  const L = phone ? { ...L0, camY: Math.max(L0.camY, topH + 56 + L0.camH / 2) } : L0;
  const rolls = useLoad(() => api.rolls('recent'), []);
  const docs = useLoad(() => api.documents('active'), []);
  const ai = useLoad(() => api.aiStatus(), []);
  const [dragOver, setDragOver] = useState(false);
  const [jobs, setJobs] = useState<JobLine[]>([]);
  const [compose, setCompose] = useState(false);
  const [menu, setMenu] = useState(false); // 좁은 창의 접힌 보조 메뉴
  const [text, setText] = useState('');
  const [cam, setCam] = useState<'off' | 'ask' | 'live'>('off');
  const [pressed, setPress] = useState(false);
  const [flash, setFlash] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const folderRef = useRef<HTMLInputElement>(null);
  const [batch, setBatch] = useState<{ rid: string; items: UploadItem[]; entries: Record<string, UploadEntry>; channel: string; done: boolean; excluded?: number; folders?: Record<string, string> } | null>(null);
  // 많은 파일(LARGE_IMPORT개 초과)은 바로 보내지 않고 한 번 묻는다(실측: 프로젝트 폴더를 통째로 놓아 2만 개가 올라간 일).
  const [askLarge, setAskLarge] = useState<{ entries: UploadEntry[]; excluded: number; channel: string } | null>(null);
  const [showFailed, setShowFailed] = useState(false);
  // 인화 연출: 업로드 시작에 셔터, 원본 저장 확인에 배출 → 착지. 메모리에만 있어 새로고침에서는 다시 재생되지 않는다.
  const [print, setPrint] = useState<PrintJob | null>(null);
  const [shooting, setShooting] = useState(false);
  const [savingSlow, setSavingSlow] = useState(false);
  const [snd, setSnd] = useState(soundOn());
  const ejected = useRef<Set<string>>(new Set()); // 이미 인화한 항목(실패만 다시 시도할 때 성공분을 또 인화하지 않게)
  const thumbs = useRef<string[]>([]);
  useEffect(() => () => thumbs.current.forEach((u) => URL.revokeObjectURL(u)), []);
  const shutter = useCallback((id: string) => {
    setShooting(true); setFlash(true); shutterSound();
    window.setTimeout(() => { setShooting(false); setFlash(false); }, 420);
    setPrint({ id, phase: 'saving', cards: [], label: '' });
  }, []);
  useEffect(() => {
    if (print?.phase !== 'saving') { setSavingSlow(false); return; }
    const t = window.setTimeout(() => setSavingSlow(true), 400); // 저장이 길어질 때만 ‘저장 중’
    return () => window.clearTimeout(t);
  }, [print?.id, print?.phase]);
  /** 분류가 끝나면 실제로 들어간 필름통을 알려 준다(열기 가능). */
  const watchRolls = useCallback((ids: string[]) => {
    if (!ids.length) return;
    let n = 0;
    const t = window.setInterval(async () => {
      if (++n > 180) { window.clearInterval(t); return; } // 최대 15분(로컬 AI 대기열이 길 때)
      try {
        const ds = await Promise.all(ids.slice(0, 5).map((id) => api.document(id)));
        if (ds.some((d: Json) => ['queued', 'running'].includes(d.text_status) || ['queued', 'running'].includes(d.ai_status))) return;
        window.clearInterval(t);
        const rs = ds.flatMap((d: Json, i: number) => (d.rolls || []).map((r: Json) => ({ ...r, doc: ids[i] })));
        refresh();
        if (!rs.length) return;
        const names = [...new Set(rs.map((r: Json) => r.name))];
        toast(`분류 끝 · 필름통 ‘${names[0]}’${names.length > 1 ? ` 외 ${names.length - 1}곳` : ''}에 들어갔어요 ·`, { label: '열기', run: () => openRoll(rs[0].id, rs[0].doc) });
      } catch { window.clearInterval(t); }
    }, 5000);
  }, [api, toast, openRoll, refresh]);
  const eject = useCallback((id: string, cards: PrintCard[], label: string) => {
    const rm = reducedMotion();
    setPrint({ id, phase: 'eject', cards, label });
    window.setTimeout(() => setPrint((p) => (p && p.id === id ? { ...p, phase: 'land' } : p)), rm ? 1600 : 2000); // 밀려 나옴 1.3초 + 잠깐 멈춤
    window.setTimeout(() => setPrint((p) => (p && p.id === id ? null : p)), rm ? 1600 : 2850);
    watchRolls(cards.map((c) => c.docId).filter(Boolean) as string[]);
  }, [watchRolls]);
  // 사진 카드 끌어 옮기기: 앱 안 포인터 드래그(HTML 끌어놓기를 쓰지 않아 Finder 파일 드롭과 섞이지 않음)
  const trashRef = useRef<HTMLButtonElement>(null);
  // 필름통 끌기: 아래 독의 필름통을 휴지통 버튼에 놓으면 통과 안의 자료를 모두 휴지통으로(되돌리기 가능). 짧게 누르면 지금처럼 필름 열기.
  const [canDrag, setCanDrag] = useState<{ id: string; x: number; y: number; overTrash: boolean } | null>(null);
  const canPress = useRef<{ id: string; sx: number; sy: number; ox: number; oy: number; dragging: boolean } | null>(null);
  const [hiddenRolls, setHiddenRolls] = useState<Set<string>>(new Set());
  const [drag, setDrag] = useState<{ id: string; x: number; y: number; overTrash: boolean } | null>(null);
  const [moved, setMoved] = useState<Record<string, { x: number; y: number }>>({}); // 저장 직후 화면에 바로 반영(비율)
  const [hidden, setHidden] = useState<Set<string>>(new Set()); // 휴지통으로 보낸 직후 숨김(되돌리면 다시)
  const press = useRef<{ id: string; sx: number; sy: number; ox: number; oy: number; dragging: boolean; from: { x: number; y: number } } | null>(null);
  const suppressClick = useRef(false);

  // 수정본 후보 카드: 방금 올린 자료의 후보를 추출 직후 바로 보여준다(처리함까지 가지 않아도 됨). 몇 번만 다시 읽는다.
  const [revCands, setRevCands] = useState<Json[]>([]);
  const upIds = [...new Set([...jobs.map((j) => j.documentId), ...(batch?.items || []).map((i: Json) => i.documentId)].filter(Boolean))].join(',');
  useEffect(() => {
    if (!upIds) { setRevCands([]); return; }
    let n = 0;
    const tick = () => api.versionCandidates(upIds.split(',')).then((r: Json) => setRevCands((r.items || []).filter((c: Json) => upIds.split(',').includes(c.new.document_id)))).catch(() => {});
    tick();
    const t = window.setInterval(() => { if (++n > 8) window.clearInterval(t); else tick(); }, 2500);
    return () => window.clearInterval(t);
  }, [upIds, api]);

  // 처리 상태 줄: 저장된 항목의 단계 상태를 서버에서 다시 읽는다
  useEffect(() => {
    const pending = jobs.filter((j) => j.documentId && ['queued', 'running', 'saved'].includes(j.status));
    if (!pending.length) return;
    const t = window.setInterval(async () => {
      const next = await Promise.all(jobs.map(async (j) => {
        if (!j.documentId || !['queued', 'running', 'saved'].includes(j.status)) return j;
        try {
          const d = await api.document(j.documentId);
          const st = d.text_status === 'succeeded' && ['queued', 'running'].includes(d.ai_status) ? 'running' : d.text_status === 'succeeded' ? (d.ai_status === 'paused' ? 'paused' : 'succeeded') : d.text_status;
          return { ...j, status: st, message: `${STATUS_KO[d.text_status] || d.text_status} · AI ${STATUS_KO[d.ai_status] || d.ai_status}` };
        } catch { return j; }
      }));
      setJobs(next);
      if (next.every((j) => !['queued', 'running', 'saved'].includes(j.status))) refresh();
    }, 2000);
    return () => window.clearInterval(t);
  }, [jobs, api, refresh]);

  /** 묶음 업로드: 안전한 크기로 나눠 순서대로 보내고, 항목별 결과를 모은다. retryOnly면 실패 항목만 같은 키로 다시. */
  const sendBatch = useCallback(async (rid: string, entries: UploadEntry[], channel: string) => {
    // 폴더째 올린 항목은 폴더 카드 하나(createFolder) + 그 안 항목(addFolderFiles), 나머지는 지금처럼 낱개 자료(capture).
    const parts = new Map<string, UploadEntry[]>(); // '' = 낱개 파일, 그 밖은 루트 폴더 이름
    for (const e of entries) { const k = e.folder || ''; parts.set(k, [...(parts.get(k) || []), e]); }
    const mark = (keys: string[], patch: (it: UploadItem) => UploadItem) =>
      setBatch((b) => b && { ...b, items: b.items.map((it) => (keys.includes(it.key) ? patch(it) : it)) });
    for (const [root, list] of parts) {
      let folderId: string | null = null;
      if (root) {
        try { folderId = (await api.createFolder(`${rid}`, root)).document_id; } // 같은 요청 키+이름이면 같은 폴더(재시도·이어 올리기)
        catch (e: any) {
          const msg = e?.body?.message || '폴더 카드를 만들지 못했어요';
          mark(list.map(keyOf), (it) => ({ ...it, status: 'failed', message: msg }));
          continue;
        }
        setBatch((b) => b && { ...b, folders: { ...(b.folders || {}), [root]: folderId! } });
      }
      for (const group of planBatches(list)) {
        const keys = group.map(keyOf);
        mark(keys, (it) => ({ ...it, status: 'sending' }));
        let out: Json[];
        // Safari는 끌어다 놓은 폴더에서 꺼낸 File을 그대로 FormData에 넣으면 본문이 비어 서버에 도착한다(실측 12-07: 60개 모두
        // "client_request_id가 필요해요"). 보내기 직전에 내용을 메모리로 읽어 새 File로 감싸면 모든 브라우저에서 같은 바이트가 간다.
        const unread: Json[] = [];
        const ready: UploadEntry[] = [];
        for (const g of group) {
          try { ready.push({ ...g, file: new File([await g.file.arrayBuffer()], g.file.name, { type: g.file.type, lastModified: g.file.lastModified }) }); }
          catch { unread.push({ key: keyOf(g), status: 'failed', message: '파일 내용을 읽지 못했어요(권한이나 위치를 확인해 주세요)' }); }
        }
        if (!ready.length) out = [];
        else try {
          if (folderId) { // 폴더 항목: 결과는 경로별 → 키로 바꿔 담는다
            const res = await api.addFolderFiles(folderId, ready.map((g) => g.file), ready.map((g) => g.rel || g.path), ready.map((g) => new Date(g.file.lastModified || Date.now()).toISOString()));
            out = (res.items as Json[]).map((r, i) => ({ key: keyOf(ready[i]), status: r.status, message: r.message, document_id: folderId, folder: true }));
          } else {
            const res = await api.capture(rid, ready.map((g) => g.file), [], ready.map(keyOf), undefined, ready.map((g) => g.path));
            out = res.items;
          }
        } catch (e) {
          const body = e instanceof ApiError ? e.body : { message: String(e) };
          const status = e instanceof ApiError ? e.status : 0;
          const msg = status === 413 ? '저장 한도(파일당 200MB)를 넘었어요' : (typeof body === 'string' ? `전송 실패(HTTP ${status})` : body?.message || '전송 실패');
          out = (!folderId && (body?.items as Json[])) || ready.map((g) => ({ key: keyOf(g), status: 'failed', message: msg }));
        }
        out = [...out, ...unread];
        setBatch((b) => b && { ...b, items: b.items.map((it) => {
          const r = out.find((o) => o.key === it.key);
          if (!r) return it;
          return r.status === 'failed' ? { ...it, status: 'failed', message: r.code === 'too_large' ? '저장 한도(파일당 200MB)를 넘었어요' : r.message }
            : { ...it, status: 'saved', documentId: r.document_id, existing: r.status === 'existing',
                message: r.folder ? `폴더 '${root}' 안에 보관됨` : r.status === 'existing' ? '이미 저장됨(중복 기록 없음)' : '원본 보관됨' };
        }) });
      }
      if (folderId) refresh(); // 폴더 카드는 바로 보이게
    }
    setBatch((b) => b && { ...b, done: true });
    refresh();
  }, [api, refresh]);

  useEffect(() => {
    if (!batch?.done || print?.id !== batch.rid || print.phase !== 'saving') return;
    const fresh = batch.items.filter((i) => i.status === 'saved' && !ejected.current.has(i.key));
    const failed = batch.items.filter((i) => i.status === 'failed').length;
    fresh.forEach((i) => ejected.current.add(i.key));
    if (!fresh.length) { setPrint(null); return; } // 실패만 있으면 성공 카드 없이 기존 오류·재시도
    const cards: PrintCard[] = [];
    const inFolder = new Map<string, number>();
    for (const i of fresh) { const f = batch.entries[i.key]?.folder; if (f) inFolder.set(f, (inFolder.get(f) || 0) + 1); }
    for (const [name, n] of inFolder) cards.push({ docId: batch.folders?.[name], name, kind: '폴더', folderCount: n }); // 폴더는 카드 한 장
    for (const i of fresh.filter((x) => !batch.entries[x.key]?.folder)) {
      const file = batch.entries[i.key]?.file;
      const kind = fileKind(i.name);
      let thumb: string | undefined;
      if (kind === 'image' && file && file.size < 25e6) { thumb = URL.createObjectURL(file); thumbs.current.push(thumb); }
      cards.push({ docId: (i as Json).documentId, name: i.name, kind, thumb });
    }
    const label = failed ? `${cards.length}개 저장 · ${failed}개 실패` : cards.length > 1 ? `${cards.length}개 저장됨` : fresh.every((i) => (i as Json).existing) ? '이미 저장됨' : '저장됨';
    eject(batch.rid, cards, label);
  }, [batch, print, eject]);

  const uploadEntries = useCallback((entries: UploadEntry[], channel = 'drop', excluded = 0, confirmed = false) => {
    if (!entries.length) { if (excluded) toast(`넣을 자료가 없어요 · 숨김·빌드·.gitignore 파일 ${excluded}개는 제외했어요`); return; }
    // 낱개 자료가 많이 생길 때만 묻는다(폴더째 올리면 폴더 카드 하나라 묻지 않음)
    if (!confirmed && entries.filter((e) => !e.folder).length > LARGE_IMPORT) { setAskLarge({ entries, excluded, channel }); return; }
    const rid = newKey();
    const uniq: Record<string, UploadEntry> = {};
    entries.forEach((e) => { uniq[keyOf(e)] = e; });
    const list = Object.values(uniq);
    setShowFailed(false);
    setBatch({ rid, channel, done: false, entries: uniq, excluded, items: list.map((e) => (e.error
      ? { key: keyOf(e), name: e.file.name, path: e.path, size: 0, status: 'failed' as const, message: e.error }
      : { key: keyOf(e), name: e.file.name, path: e.path, size: e.file.size, status: 'waiting' as const })) });
    shutter(rid);
    sendBatch(rid, list.filter((e) => !e.error), channel);
  }, [sendBatch, toast, shutter]);
  /** 폴더 고르기·여러 파일 고르기: 숨김·빌드·.gitignore 대상을 거른 뒤 올린다. */
  const uploadPicked = useCallback((files: FileList | File[]) => {
    filterEntries(entriesFromFileList(files)).then(({ kept, excluded }) => uploadEntries(kept, 'drop', excluded));
  }, [uploadEntries]);
  useEffect(() => { (window as any).__inkwellUpload = uploadEntries; (window as any).__inkwellPick = uploadPicked; }, [uploadEntries, uploadPicked]); // 브라우저 검수용 진입점(합성 File로 같은 경로 시험)

  const retryFailed = () => {
    if (!batch) return;
    const failed = batch.items.filter((i) => i.status === 'failed').map((i) => batch.entries[i.key]).filter((e) => e && !e.error); // 읽지 못한 항목은 다시 골라야 함
    setBatch({ ...batch, done: false });
    shutter(batch.rid);
    sendBatch(batch.rid, failed, batch.channel); // 같은 요청 키: 성공한 항목은 다시 보내지 않고, 보내도 같은 Capture
  };

  const upload = useCallback(async (files: File[], items: Json[] = [], channel = 'drop') => {
    if (files.length) { uploadEntries(entriesFromFileList(files), channel); return; }
    if (!items.length) return;
    const rid = newKey();
    shutter(rid);
    setJobs((js) => [...items.map((it) => ({ key: it.key, name: (it.text || it.url || '').slice(0, 24), status: 'uploading' })), ...js].slice(0, 6));
    let out: Json[];
    try {
      out = (await api.capture(rid, [], items.map((x) => ({ ...x, channel: x.channel || channel })))).items;
    } catch (e) {
      const body = e instanceof ApiError ? e.body : { message: String(e) };
      out = items.map((it) => ({ key: it.key, status: 'failed', message: body?.message }));
    }
    setJobs((js) => js.map((j) => {
      const r = out.find((o) => o.key === j.key);
      if (!r) return j;
      return r.status === 'failed' ? { ...j, status: 'failed', message: r.message } : { ...j, status: 'saved', documentId: r.document_id, message: '원본 보관됨 · 처리 대기' };
    }));
    const ok = items.filter((it) => out.find((o) => o.key === it.key && o.status !== 'failed'));
    if (ok.length) eject(rid, ok.map((it) => ({ docId: out.find((o) => o.key === it.key)!.document_id, name: (it.text || it.url || '').slice(0, 40), kind: it.kind === 'url' ? '링크' : '메모' })),
      ok.length < items.length ? `${ok.length}개 저장 · ${items.length - ok.length}개 실패` : '저장됨');
    else setPrint(null);
    refresh();
  }, [api, refresh, uploadEntries, shutter, eject]);

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    const files = Array.from(e.dataTransfer.files || []);
    const t = e.dataTransfer.getData('text/plain');
    if (files.length || (e.dataTransfer.items && e.dataTransfer.items.length && !t)) {
      const skipped = { n: 0 }; // 숨김·빌드 폴더·.gitignore 대상(폴더째 건너뛴 것은 1개로 셈)
      entriesFromDataTransfer(e.dataTransfer, skipped).then((es) => uploadEntries(es, 'drop', skipped.n)); // 폴더를 놓으면 하위 폴더까지
      return;
    }
    if (files.length) upload(files);
    else if (t) upload([], [{ key: newKey(), kind: /^https?:\/\//.test(t.trim()) ? 'url' : 'text', text: t, url: t.trim() }], 'clipboard');
  };

  useEffect(() => {
    // 붙여넣기: 이미지 클립보드는 저장 의도 영역(카메라)에 있을 때만. 출처 미상이라 카톡으로 단정하지 않음
    const onPaste = (e: ClipboardEvent) => {
      const target = e.target as HTMLElement;
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA')) return;
      if (film) return;
      const files = Array.from(e.clipboardData?.files || []);
      if (files.length) { e.preventDefault(); upload(files, [], 'clipboard'); }
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  }, [upload, film]);

  const camClick = async () => {
    if (film) { closeRoll(); return; }
    setPress(true);
    window.setTimeout(() => setPress(false), 160);
    if (cam === 'off') { setCam('ask'); return; }
    if (cam === 'live' && videoRef.current) {
      const v = videoRef.current;
      const c = document.createElement('canvas');
      c.width = v.videoWidth || 640; c.height = v.videoHeight || 480;
      c.getContext('2d')!.drawImage(v, 0, 0);
      setFlash(true);
      window.setTimeout(() => setFlash(false), 500);
      c.toBlob((b) => b && upload([new File([b], `촬영-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.png`, { type: 'image/png' })], [], 'camera'), 'image/png');
    }
  };
  const camAllow = async () => {
    try {
      const s = await navigator.mediaDevices.getUserMedia({ video: true });
      streamRef.current = s;
      setCam('live');
      window.setTimeout(() => { if (videoRef.current) { videoRef.current.srcObject = s; videoRef.current.play(); } }, 50);
    } catch { setCam('off'); toast('카메라를 켜지 못했어요 · 파일을 끌어다 놓아도 돼요'); }
  };
  useEffect(() => () => streamRef.current?.getTracks().forEach((t) => t.stop()), []);

  const shelf: Json[] = rolls.data?.items || [];
  const docList: Json[] = docs.data?.items || [];
  const total = rolls.data?.total_documents ?? docList.length;
  const dockN = shelf.filter((c) => !(film && c.roll_id === activeRoll?.rollId)).length + 1;
  // 좁은 화면: 통 9개(7+미분류)+전체 선반이 화면 안에 들어오도록 간격을 줄이고 통도 그만큼 작게(390px에서도 모두 보이고 눌림)
  // 좁은 화면: 한 줄에 다 넣으면 이름이 겹치므로 두 줄로 줄바꿈(통 + 전체 선반 모두 화면 안, 아래 줄이 기존 위치)
  const slots = dockN + 1, rows = (W - 24) / slots < L.sp * 0.75 ? 2 : 1, cols = Math.ceil(slots / rows);
  const sp = Math.min(L.sp, (W - 24) / cols), canS = 0.6 * Math.min(1, sp / L.sp), rowH = L.canH * canS + 34;
  const slot = (i: number) => { const r = Math.floor(i / cols), n = r === rows - 1 ? slots - r * cols : cols; return { x: W / 2 - (n - 1) * sp / 2 + (i % cols) * sp, y: L.sy - (rows - 1 - r) * rowH }; };
  const dockW = Math.min(W - 8, Math.max(cols * sp + 28 * L.k, 300 * L.k)), dockH = 60 + L.canH * 0.6 + (rows - 1) * rowH;
  // 좁고 낮은 화면(320×568 등): 카메라를 상단 띠와 선반 사이에 맞게 줄여 선반과 겹치지 않게(겹치면 통을 눌러도 카메라가 열렸다)
  // 휴대폰: 카메라 아래에 안내 줄(찰칵 소리·텍스트·링크) 한 줄 자리를 따로 둔다(카메라 그림이 글자에 겹치지 않게, CAT20-04)
  const hintRow = phone ? 30 : 0;
  const camBottom = H - 28 - dockH - 10 - hintRow;
  const tight = phone && camBottom - (topH + 50) < L.camH * 0.4; // 너무 낮으면 최근 자료 띠를 접고 그 자리를 카메라에(최근 자료는 카드·검색으로 열 수 있음)
  const camTop = tight ? topH + 6 : topH + 50;
  const camFit = phone ? Math.max(0.4, Math.min(1, (camBottom - camTop) / L.camH)) : 1;
  const camY = phone ? Math.min(L.camY, camBottom - (L.camH * camFit) / 2) : L.camY;
  const sc = L.k * L.camS * camFit;
  const below = camY + (L.camH * camFit) / 2 + 22 * L.k;
  const hintTop = phone ? Math.min(below, camBottom + 8) : below; // 안내 줄은 카메라 아래·선반 위 자기 자리에
  const spots: [number, number, number][] = [[0.699, 0.124, 6], [0.816, 0.241, -7], [0.725, 0.4, 3], [0.06, 0.15, -6], [0.143, 0.327, 5]];
  const aiOff = !ai.data || ai.data.status !== 'ready';
  // 오른쪽 안내는 오른쪽 기본 카드 더미 아래에서 시작(작은 화면에서 카드 위로 겹치지 않게). 자리가 모자라면 설명 줄을 접고 버튼만.
  const cardsBottom = Math.max(...spots.filter(([fx]) => fx > 0.5).map(([fx, fy]) => clampCard(fx * W, fy * H, W, H)[1] + CARD_H + 18));
  const side = placeSide(W, H, cardsBottom, dockW, dockH);
  const narrow = W < 1240;
  const printing = new Set(print && print.phase !== 'saving' ? print.cards.map((c) => c.docId) : []);
  const visDocs = docList.filter((d) => !hidden.has(d.document_id)).slice(0, 5);
  const camRot = film ? 0 : -4, crad = (camRot * Math.PI) / 180, sox = (211 - 220) * sc, soy = (381 - 235) * sc; // 배출구(.c-slot) 가운데, 카메라 중심 기준
  const slotAt = { x: L.camX + sox * Math.cos(crad) - soy * Math.sin(crad), y: camY + sox * Math.sin(crad) + soy * Math.cos(crad), scale: sc, rot: camRot };
  const landAt = (() => {
    const ti = Math.max(0, visDocs.findIndex((d) => d.document_id === print?.cards[0]?.docId));
    const td = visDocs[ti];
    const [fx, fy, r] = spots[ti];
    const frac = (td && (moved[td.document_id] || td.card_pos)) || { x: fx, y: fy };
    const [tx, ty] = clampCard(frac.x * W, frac.y * H, W, H);
    return phone ? { x: 12, y: topH, rot: 0, fade: true } : { x: tx, y: ty, rot: r };
  })(); // 좁은 창: 보조 메뉴를 ‘메뉴’로 접어 업로드 버튼 자리를 확보(휴지통은 끌어 놓는 곳이라 그대로)

  /** 카드를 휴지통 위에 놓았을 때: 상세창 없이 휴지통으로. 되돌리면 이전 위치(서버에 남아 있음)와 필름통 소속이 그대로 돌아온다. */
  const trashCard = async (d: Json, from: { x: number; y: number }) => {
    setHidden((h) => new Set(h).add(d.document_id));
    try {
      await api.trash(d.document_id);
      refresh();
      toast('휴지통으로 옮겼어요 ·', { label: '되돌리기', run: async () => {
        await api.restore(d.document_id);
        setMoved((m) => ({ ...m, [d.document_id]: from }));
        setHidden((h) => { const n = new Set(h); n.delete(d.document_id); return n; });
        refresh(); docs.reload(); rolls.reload();
      } });
      docs.reload(); rolls.reload();
    } catch (e: any) {
      setHidden((h) => { const n = new Set(h); n.delete(d.document_id); return n; });
      toast(e?.body?.message || '휴지통으로 옮기지 못했어요');
    }
  };

  const trashRoll = async (c: Json) => {
    setHiddenRolls((h) => new Set(h).add(c.roll_id));
    try {
      const r = await api.trashRoll(c.roll_id);
      refresh(); docs.reload(); rolls.reload();
      toast(`필름통 ‘${c.name}’${wa(c.name)} 자료 ${r.trashed}개를 휴지통으로 옮겼어요 ·`, { label: '되돌리기', run: async () => {
        await api.untrashRoll(c.roll_id, r.document_ids);
        setHiddenRolls((h) => { const n = new Set(h); n.delete(c.roll_id); return n; });
        refresh(); docs.reload(); rolls.reload();
      } });
    } catch (e: any) {
      setHiddenRolls((h) => { const n = new Set(h); n.delete(c.roll_id); return n; });
      toast(e?.body?.message || '필름통을 휴지통으로 옮기지 못했어요');
    }
  };

  return (
    <div id="stage" onDragOver={(e) => { e.preventDefault(); if (!film) setDragOver(true); }} onDragLeave={(e) => { if (e.currentTarget === e.target) setDragOver(false); }} onDrop={onDrop}>
      {askLarge && (
        <div role="alertdialog" aria-modal="true" aria-label="많은 파일 확인" data-testid="large-import-dialog"
          style={{ position: 'fixed', inset: 0, background: 'rgba(32,33,36,.28)', display: 'grid', placeItems: 'center', zIndex: 200 }}>
          <div className="card col" style={{ width: 380, gap: 14 }}>
            <div style={{ fontWeight: 600 }}>파일 {askLarge.entries.length}개를 자료실에 넣을까요?</div>
            <div className="small muted">
              {askLarge.excluded ? `숨김·빌드·.gitignore 대상 ${askLarge.excluded}개는 이미 뺐어요. ` : ''}
              코드 프로젝트처럼 자료가 아닌 파일이 많은 폴더라면 필요한 하위 폴더만 넣는 게 좋아요.
            </div>
            <div className="row" style={{ justifyContent: 'flex-end' }}>
              <button className="btn" autoFocus onClick={() => setAskLarge(null)}>취소</button>
              <button className="btn pri" onClick={() => { const a = askLarge; setAskLarge(null); uploadEntries(a.entries, a.channel, a.excluded, true); }}>{askLarge.entries.length}개 넣기</button>
            </div>
          </div>
        </div>
      )}
      <div id="topbar" ref={topRef} style={{ opacity: film ? 0 : 1, pointerEvents: film ? 'none' : 'auto' }}>
        <div style={{ display: 'flex', alignItems: 'center' }}>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, whiteSpace: 'nowrap', flexShrink: 0 }}>
            <span style={{ fontFamily: "'Montserrat',sans-serif", fontSize: 14, fontWeight: 600, letterSpacing: '.16em' }}>INKWELL</span>
            <span style={{ fontSize: 14 }}>내 자료실</span>
          </div>
          <button id="aiPill" className={aiOff ? 'off' : ''} onClick={() => push({ t: 'inbox' })} title={ai.data?.detail || ''}>
            <i />{/* 좁은 화면에서는 ‘·’ 사이에서만 줄바꿈(CAT21-03) */}
            <span><span className="nw">{ai.data?.mode === 'chatgpt' ? 'ChatGPT' : '로컬 AI'} {ai.data?.label || '확인 중'}</span>{ai.data && !ai.data.semantic_search ? <>{' · '}<span className="nw">{ai.data.semantic_index?.embedder_ready ? `의미 색인 ${ai.data.semantic_index.done}/${ai.data.semantic_index.total}` : '의미 검색 준비 중'}</span></> : null}</span>
          </button>
        </div>
        <div id="topRight" style={{ display: 'flex', alignItems: 'center' }}>
          <SearchBar />
          <nav id="nav" aria-label="주요 화면">
            {narrow ? (
              <span style={{ position: 'relative' }}>
                <button className="lnk" aria-haspopup="menu" aria-expanded={menu} data-testid="nav-menu" onClick={() => setMenu(!menu)}>메뉴 ▾</button>
                {menu && (
                  <span role="menu" className="pop" style={{ position: 'absolute', top: 28, right: 0, minWidth: 150, gap: 4, zIndex: 80 }} onClick={() => setMenu(false)}>
                    <button role="menuitem" className="lnk" data-testid="nav-agent" onClick={() => push({ t: 'agent' })}>AI에게 요청</button>
                    <button role="menuitem" className="lnk" onClick={() => push({ t: 'posting' })}>공고 맞춤</button>
                    <button role="menuitem" className="lnk" onClick={() => push({ t: 'map' })}>근거 지도</button>
                    <button role="menuitem" className="lnk" data-testid="nav-shelf" onClick={() => push({ t: 'shelf' })}>전체 선반</button>
                    <button role="menuitem" className="lnk" onClick={() => push({ t: 'inbox' })}>처리함</button>
                  </span>
                )}
              </span>
            ) : (<>
            <button className="lnk" data-testid="nav-agent" onClick={() => push({ t: 'agent' })}>AI에게 요청</button>
            <button className="lnk" onClick={() => push({ t: 'posting' })}>공고 맞춤</button>
            <button className="lnk" onClick={() => push({ t: 'map' })}>근거 지도</button>
            <button className="lnk" onClick={() => push({ t: 'inbox' })}>처리함</button>
            </>)}
            <button ref={trashRef} id="navTrash" className={`lnk${drag || canDrag ? ' droptarget' : ''}${drag?.overTrash || canDrag?.overTrash ? ' over' : ''}`} onClick={() => push({ t: 'trash' })}
              aria-label={drag ? '여기에 놓으면 휴지통으로 옮겨요' : '휴지통'}>휴지통</button>
          </nav>
          <button className="btn pri round" onClick={() => fileRef.current?.click()}>파일 넣기</button>
          <button className="btn round" style={{ background: 'rgba(255,255,255,.7)' }} onClick={() => folderRef.current?.click()}>폴더 넣기</button>
          <input ref={fileRef} type="file" multiple style={{ display: 'none' }} onChange={(e) => { uploadPicked(Array.from(e.target.files || [])); e.target.value = ''; }} aria-label="파일 고르기" />
          <input ref={folderRef} type="file" multiple style={{ display: 'none' }} {...({ webkitdirectory: '', directory: '' } as any)} onChange={(e) => { uploadPicked(Array.from(e.target.files || [])); e.target.value = ''; }} aria-label="폴더 고르기" />
        </div>
      </div>

      {!phone && side.mode !== 'none' && <div id="side" style={{ opacity: film ? 0 : 1, pointerEvents: film ? 'none' : undefined, top: side.top, left: side.left, width: side.width, right: 'auto', bottom: 'auto' }}>
        {side.mode === 'full' && <div style={{ fontSize: 16, lineHeight: 1.55 }}>캡처·견적서·공지·링크를 원문 위치와 함께 보관해요.</div>}
        <div style={{ display: 'flex', gap: 10, marginTop: side.mode === 'compact' ? 0 : 16, flexWrap: 'wrap' }}>
          <button className="btn pri round" onClick={() => fileRef.current?.click()}>파일 넣기</button>
          {onDemo && <button className="btn round" style={{ background: 'rgba(255,255,255,.7)' }} onClick={onDemo}>예시로 체험</button>}
        </div>
      </div>}

      {/* 일괄 업로드 상태: 전체 개수 · 저장 · 실패, 실패 파일과 사유, 실패만 다시 시도 */}
      {!film && batch && (() => {
        const sm = summarize(batch.items);
        const failed = batch.items.filter((i) => i.status === 'failed');
        return (
          <div id="batchBox" className="card" style={{ position: 'absolute', left: phone ? 8 : 40, top: phone ? topH + 44 : 96, zIndex: 31, width: phone ? W - 16 : 380, padding: '12px 14px' }} aria-live="polite" data-testid="batch">
            <div className="row" style={{ justifyContent: 'space-between' }}>
              <b data-testid="batch-summary">총 {sm.total}개 · 저장 {sm.saved}개 · 실패 {sm.failed}개{sm.pending ? ` · 보내는 중 ${sm.pending}개` : ''}{batch.excluded ? ` · 제외 ${batch.excluded}개` : ''}</b>
              {batch.done && <button className="lnk small" onClick={() => setBatch(null)}>닫기</button>}
            </div>
            {Object.entries(batch.folders || {}).map(([name, id]) => {
              const inside = batch.items.filter((i) => batch.entries[i.key]?.folder === name);
              return (
                <div key={id} className="small" data-testid="batch-folder" style={{ marginTop: 4 }}>
                  폴더 카드 1개 · <button className="lnk small" onClick={() => push({ t: 'detail', documentId: id })}>{name}</button> 안에 {inside.filter((i) => i.status === 'saved').length}/{inside.length}개 보관
                </div>
              );
            })}
            {failed.length > 0 && (
              <div className="col" style={{ marginTop: 6, gap: 4 }}>
                <div className="row"><button className="lnk small" onClick={() => setShowFailed((x) => !x)}>{showFailed ? '실패 목록 접기' : `실패 ${failed.length}개 보기`}</button>
                  {batch.done && <button className="btn sm" onClick={retryFailed}>실패한 파일만 다시 시도</button>}</div>
                {showFailed && failed.map((f) => <div key={f.key} className="small" data-testid="batch-failed"><b>{f.path}</b> — {f.message}</div>)}
              </div>
            )}
          </div>
        );
      })()}

      {!film && revCands.length > 0 && (
        <div className="card col" data-testid="rev-card" style={{ position: 'absolute', right: 40, top: 150, zIndex: 32, width: 360, padding: '12px 14px' }}>
          <b>수정본 후보 {revCands.length}개</b>
          {revCands.map((c: Json) => (
            <div key={c.id} className="col" style={{ gap: 4, borderTop: '1px solid var(--rule2)', paddingTop: 6 }}>
              <div className="small">‘{c.new.original_name || c.new.title}’ ↔ ‘{c.old.title}’</div>
              <div className="small muted">{(c.clues || []).join(' · ')}</div>
              <div className="row"><button className="btn sm pri" onClick={() => push({ t: 'revision', cid: c.id })}>변경점 보고 결정</button>
                <button className="btn sm" onClick={async (e) => { const el = e.currentTarget; el.disabled = true; try { await api.decideCandidate(c.id, 'defer'); setRevCands((x) => x.filter((y) => y.id !== c.id)); toast('나중에 결정할 수 있도록 처리함에 남겼어요'); } catch { el.disabled = false; toast('보류하지 못했어요 · 다시 눌러 주세요'); } }}>나중에 결정</button></div>
            </div>
          ))}
        </div>
      )}

      {/* 처리 상태: 원본 보관 · 본문 검색 범위 · AI 상태를 따로 보여준다 */}
      {!film && jobs.length > 0 && (
        <div id="jobsWrap" aria-live="polite" style={{ top: batch ? 210 : 96 }}>
          {jobs.map((j) => (
            <div key={j.key} className="jobline">
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 170 }}>{j.name}</span>
              <span className="muted small">{j.status === 'uploading' ? '보관 중…' : j.status === 'failed' ? `실패 · ${j.message || ''}` : j.message || STATUS_KO[j.status]}</span>
              {j.retry && <button className="lnk small" onClick={j.retry}>다시 시도</button>}
            </div>
          ))}
          <button className="lnk small" style={{ alignSelf: 'flex-start' }} onClick={() => setJobs([])}>닫기</button>
        </div>
      )}

      {/* 즉석 사진 더미: 최근 저장한 실제 자료. 끌어서 원하는 곳에 두면 파일별로 위치를 저장하고(새로고침해도 유지),
          상단 휴지통 위에 놓으면 휴지통으로 보낸다. 짧게 누르면 기존처럼 연다. */}
      {phone && docList.length > 0 && (
        <div id="strip" style={{ top: topH + 4, display: tight ? 'none' : undefined }} aria-label="최근 저장한 자료" data-testid="recent-strip">
          {docList.filter((d) => !hidden.has(d.document_id)).slice(0, 5).map((d) => (
            <button key={d.document_id} className="chip" title={d.title} onClick={() => push({ t: 'detail', documentId: d.document_id })}><span>{d.title}</span></button>
          ))}
        </div>
      )}
      {!film && !phone && docList.filter((d) => !hidden.has(d.document_id)).slice(0, 5).map((d, i) => {
        const [fx, fy, r] = spots[i];
        const frac = moved[d.document_id] || d.card_pos || { x: fx, y: fy };
        const [cx, cy] = clampCard(frac.x * W, frac.y * H, W, H);
        const isDrag = drag?.id === d.document_id;
        return (
          <button key={d.document_id} className={`print${isDrag ? ' dragging' : ''}`} draggable={false} onDragStart={(e) => e.preventDefault()}
            data-doc={d.document_id}
            style={{ left: isDrag ? drag!.x : cx, top: isDrag ? drag!.y : cy, transform: `rotate(${r}deg)`, ['--r' as any]: `${r}deg`, zIndex: isDrag ? 70 : undefined, touchAction: 'none', opacity: printing.has(d.document_id) ? 0 : undefined }}
            onPointerDown={(e) => {
              if (e.button !== 0) return;
              suppressClick.current = false; // 새로 누를 때마다 초기화(휴지통 위에 놓으면 카드에 click이 오지 않아 남아 있던 값을 지움)
              press.current = { id: d.document_id, sx: e.clientX, sy: e.clientY, ox: e.clientX - cx, oy: e.clientY - cy, dragging: false, from: frac };
              (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
            }}
            onPointerMove={(e) => {
              const p = press.current;
              if (!p || p.id !== d.document_id) return;
              if (!p.dragging && Math.hypot(e.clientX - p.sx, e.clientY - p.sy) < DRAG_PX) return; // 짧은 흔들림은 클릭
              p.dragging = true;
              setDrag({ id: p.id, x: e.clientX - p.ox, y: e.clientY - p.oy, overTrash: overEl(trashRef.current, e.clientX, e.clientY) });
            }}
            onPointerUp={(e) => {
              const p = press.current;
              press.current = null;
              if (!p || !p.dragging) return; // 드래그가 아니었으면 onClick이 연다
              suppressClick.current = true; // 드래그를 끝낼 때 상세창이 열리지 않게(바로 뒤따르는 click 한 번만 막음)
              window.setTimeout(() => { suppressClick.current = false; }, 0);
              setDrag(null);
              if (overEl(trashRef.current, e.clientX, e.clientY)) { trashCard(d, p.from); return; }
              const [nx, ny] = clampCard(e.clientX - p.ox, e.clientY - p.oy, W, H);
              const pos = { x: nx / W, y: ny / H };
              setMoved((m) => ({ ...m, [p.id]: pos }));
              api.setCardPosition(p.id, pos.x, pos.y).catch(() => toast('카드 위치를 저장하지 못했어요'));
            }}
            onPointerCancel={() => { press.current = null; setDrag(null); }}
            onClick={() => { if (suppressClick.current) { suppressClick.current = false; return; } push({ t: 'detail', documentId: d.document_id }); }}
            title={d.title}>
            <span className="tape" />
            <div className="ph" style={{ fontSize: 7.5 }}><FramePreview f={{ ...d, version_id: d.current_version_id, preview: d.summary ? [{ segment_id: 's', text: d.summary }] : [] }} api={api} /></div>
            <div className="cap"><span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{d.title}</span><small>{fmtDate(d.last_captured_at).split(' ').slice(0, 2).join(' ')}</small></div>
          </button>
        );
      })}
      {/* 카드마다 ‘이동…’(카드 버튼 안에 버튼을 넣을 수 없어 옆에 따로 둔다) */}
      {!film && !phone && !drag && docList.filter((d) => !hidden.has(d.document_id)).slice(0, 5).map((d, i) => printing.has(d.document_id) ? null : (() => {
        const [fx, fy] = spots[i];
        const frac = moved[d.document_id] || d.card_pos || { x: fx, y: fy };
        const [cx, cy] = clampCard(frac.x * W, frac.y * H, W, H);
        return (
          <button key={'mv' + d.document_id} className="btn sm movebtn" data-testid="card-move" data-doc={d.document_id}
            style={{ position: 'absolute', left: cx + CARD_W - 64, top: cy - 12, zIndex: 34 }}
            onClick={() => ui.openMove({ documentId: d.document_id, title: d.title })} aria-label={`${d.title} 이동`}>이동…</button>
        );
      })())}

      <div id="camera" className={dragOver && !film ? 'hover' : ''} style={{ left: L.camX - 220, top: camY - 235, transform: `scale(${sc})`, zIndex: film ? 27 : 28 }}>
        <button type="button" id="cam" className={`${pressed ? 'press ' : ''}${shooting ? 'shoot ' : ''}${film ? 'straight' : ''}`} onClick={camClick} aria-label={film ? '카메라로 돌아가기' : '즉석카메라 — 파일을 끌어다 놓으면 저장하고, 누르면 노트북 카메라로 사진을 찍어요'}>
          <div className="c-back" /><div className="c-top" /><div className="c-chin" /><div className="c-base" /><div className={`c-slot${print && print.phase !== 'land' ? ' busy' : ''}`} /><div className="c-lip" />
          <div className="c-vf" /><div className={`c-flash${flash ? ' on' : ''}`} /><div className="c-btn" />
          <div className="c-dot" style={{ left: 104, top: 120, width: 16, height: 16 }} /><div className="c-dot" style={{ left: 318, top: 236, width: 22, height: 22 }} />
          <div className={`c-lens${shooting ? ' flash' : ''}`}><div className="c-ridge" /><div className="c-glass">{cam === 'live' && <video ref={videoRef} playsInline muted style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'cover', transform: 'scaleX(-1)', opacity: 0.92 }} />}<div className="c-glare" /></div></div>
          <div className="c-brand"><b>INKWELL</b><span>INSTANT · 01</span></div>
          <div className="c-count">{String(total).padStart(2, '0')} EXP</div>
        </button>
        <div id="dropRing" style={{ opacity: dragOver ? 1 : 0 }} />
      </div>
      {!film && print && print.phase !== 'saving' && print.cards.length > 0 && (
        <Printout job={print} from={slotAt} to={landAt} onOpen={() => { const id = print.cards[0].docId; if (id) push({ t: 'detail', documentId: id }); }} />
      )}
      {cam === 'ask' && !film && (
        <div className="card" style={phone ? { position: 'absolute', zIndex: 46, left: 10, right: 10, top: topH + 6 } : { position: 'absolute', zIndex: 46, width: 300, left: L.camX + L.camW / 2 + 10, top: camY - L.camH / 2 + 40 }} role="dialog" aria-label="카메라 사용 안내">
          <div style={{ fontSize: 16, fontWeight: 600 }}>노트북 카메라를 켤까요?</div>
          <div className="small muted" style={{ lineHeight: 1.55, marginTop: 6 }}>렌즈에 지금 화면이 비치고, 누르면 사진을 찍어 자료실에 저장해요. 사진은 노트북 안에만 보관돼요.</div>
          <div className="row" style={{ marginTop: 14 }}><button className="btn pri" onClick={camAllow}>카메라 켜기</button><button className="btn" onClick={() => setCam('off')}>닫기</button></div>
        </div>
      )}
      {!film && (
        <div id="hint" style={{ left: L.camX, top: hintTop, zIndex: phone ? 30 : undefined }}>
          <span data-testid="cam-hint" style={{ display: tight && !dragOver && !(savingSlow && print?.phase === 'saving') ? 'none' : undefined }}>{dragOver ? '놓으면 원본부터 보관해요' : savingSlow && print?.phase === 'saving' ? `저장 중…${batch && batch.rid === print.id && batch.items.length > 1 ? ` ${summarize(batch.items).saved}/${batch.items.length}` : ''}` : '끌어다 놓으면 저장 · 누르면 촬영'}</span>
          <button className="lnk small" aria-pressed={!snd} data-testid="shutter-sound" onClick={() => { setSound(!snd); setSnd(!snd); }}>{snd ? '찰칵 소리 끄기' : '찰칵 소리 켜기'}</button>
          <button className="lnk" style={{ fontSize: 13, color: 'var(--ink)' }} onClick={() => setCompose((c) => !c)}>텍스트·링크</button>
        </div>
      )}
      {compose && !film && (
        <div id="compose" className="card" style={{ left: L.camX, top: below + 30 }}>
          <label htmlFor="composeText" className="lbl">메모·카톡 문장·URL — 붙여넣은 그대로 먼저 보관해요</label>
          <textarea id="composeText" className="inp" rows={3} style={{ width: '100%', marginTop: 6 }} value={text} onChange={(e) => setText(e.target.value)} placeholder="예: https://news.example.com/... 또는 받은 문장" />
          <div className="row" style={{ justifyContent: 'flex-end', marginTop: 8 }}>
            <button className="btn" onClick={() => setCompose(false)}>닫기</button>
            <button className="btn pri" disabled={!text.trim()} onClick={() => { const t = text.trim(); upload([], [/^https?:\/\/\S+$/.test(t) ? { key: newKey(), kind: 'url', url: t } : { key: newKey(), kind: 'text', text: t }], 'text'); setText(''); setCompose(false); }}>자료실에 저장</button>
          </div>
        </div>
      )}

      {/* 필름통 독: 고정 카테고리 7개(표시 순서·고정 색) + 자료가 있을 때만 ‘미분류 · N개’ + 전체 선반(내 모음) */}
      <div id="dockBg" style={{ width: dockW, height: dockH, top: H - 28 - dockH, opacity: film ? 0 : 1, zIndex: film ? undefined : 29 }} />
      {!film && !shelf.length && <div style={{ position: 'absolute', left: W / 2 - 30 * L.k, top: H - 28 - dockH / 2, transform: 'translate(-50%,-50%)', fontSize: 13, color: 'var(--secondary)', zIndex: 27, whiteSpace: 'nowrap' }}>아직 필름이 없어요 · 카메라에 첫 파일을 넣어 보세요</div>}
      <div style={{ ['--slot' as any]: `${(film ? 84 : 96) * L.k - 6}px` }}>
        {shelf.map((c, i) => {
          const isActive = film && c.roll_id === activeRoll?.rollId;
          const others = shelf.filter((x) => !(film && x.roll_id === activeRoll?.rollId));
          const j = others.indexOf(c);
          const ps = isActive ? { x: 40 * L.k + L.canW * 0.45, y: 40 * L.k + L.canH * 0.45, s: 0.9 } : film ? { x: 48 * L.k + j * 84 * L.k, y: H - 40 * L.k - L.canH * 0.3, s: 0.6 } : { ...slot(i), s: canS };
          const reco = highlightRolls.has(c.roll_id);
          return (
            <button key={c.roll_id} className={`can${canDrag?.id === c.roll_id ? ' dragging' : ''}`} draggable={false} onDragStart={(e) => e.preventDefault()} data-roll={c.roll_id}
              style={{ left: canDrag?.id === c.roll_id ? canDrag!.x : ps.x, top: canDrag?.id === c.roll_id ? canDrag!.y : ps.y, width: L.canW, height: L.canH, fontSize: L.canW / 10, transform: `translate(-50%,-50%) scale(${ps.s})`, opacity: film && !isActive ? 0.55 : 1, zIndex: canDrag?.id === c.roll_id ? 70 : isActive ? 30 : film ? 26 : 30, ['--inv' as any]: (1 / Math.max(0.3, ps.s)).toFixed(3), touchAction: 'none', display: hiddenRolls.has(c.roll_id) ? 'none' : undefined }}
              onPointerDown={(e) => {
                if (e.button !== 0 || film) return; // 필름을 펼친 화면에서는 끌지 않는다
                suppressClick.current = false;
                canPress.current = { id: c.roll_id, sx: e.clientX, sy: e.clientY, ox: e.clientX - ps.x, oy: e.clientY - ps.y, dragging: false };
                (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
              }}
              onPointerMove={(e) => {
                const p = canPress.current;
                if (!p || p.id !== c.roll_id) return;
                if (!p.dragging && Math.hypot(e.clientX - p.sx, e.clientY - p.sy) < DRAG_PX) return;
                p.dragging = true;
                setCanDrag({ id: p.id, x: e.clientX - p.ox, y: e.clientY - p.oy, overTrash: overEl(trashRef.current, e.clientX, e.clientY) });
              }}
              onPointerUp={(e) => {
                const p = canPress.current;
                canPress.current = null;
                if (!p || !p.dragging) return; // 드래그가 아니었으면 onClick이 필름을 연다
                suppressClick.current = true;
                window.setTimeout(() => { suppressClick.current = false; }, 0);
                setCanDrag(null);
                if (overEl(trashRef.current, e.clientX, e.clientY)) trashRoll(c); // 휴지통 밖에 놓으면 제자리로
              }}
              onPointerCancel={() => { canPress.current = null; setCanDrag(null); }}
              onClick={() => { if (suppressClick.current) { suppressClick.current = false; return; } isActive ? closeRoll() : openRoll(c.roll_id); }} aria-label={`${c.name} 필름 ${isActive ? '감기' : '열기'} · ${c.count}컷${c.reason ? ' · ' + c.reason : ''}${reco ? ' · 공고 추천 자료 있음' : ''}`}>
              <CanArt color={colorOf(c)} count={String(c.count).padStart(2, '0')} band={c.kind === 'system' ? '미분류' : 'INKWELL'} reco={reco} tongue={!isActive} />
              {reco && !isActive && <span className="reco">추천</span>}
              <span className="nm" style={{ opacity: isActive ? 0 : 1 }}>{c.kind === 'system' ? `미분류 · ${c.count}개` : c.name}</span>
            </button>
          );
        })}
      </div>
      {!film && (
        <button id="allShelf" style={{ zIndex: 30, left: shelf.length ? slot(shelf.length).x : W / 2 + 120 * L.k, top: shelf.length ? slot(shelf.length).y : L.sy }} onClick={() => push({ t: 'shelf' })}>
          <span className="g" data-testid="collections-count">{(rolls.data?.collections?.length || 0) > 0 ? `+${rolls.data.collections.length}` : '≡'}</span>
          <span style={{ position: 'absolute', left: '50%', transform: 'translateX(-50%)', whiteSpace: 'nowrap', top: 20 + L.canH * 0.3 + 7 }}>전체 선반</span>
        </button>
      )}
      {film && activeRoll && <FilmRoll L={L} g={vgeom(L)} rollId={activeRoll.rollId} focusDocument={activeRoll.documentId} />}
    </div>
  );
}
