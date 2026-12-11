/** 의존성 주입: createApp({ api })가 ApiPort를 React 컨텍스트로 넣는다. 컴포넌트는 useApi()로만 접근. */
import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { ApiPort, Json } from '../api/ApiPort';

export type Panel =
  | { t: 'search'; query: string; runId?: string }
  | { t: 'capture' }
  | { t: 'posting'; matchId?: string }
  | { t: 'inbox' }
  | { t: 'trash' }
  | { t: 'shelf' }
  | { t: 'detail'; documentId: string; versionId?: string; segmentId?: string; path?: string }
  | { t: 'compare'; left: string; right: string }
  | { t: 'revision'; cid: string }
  | { t: 'map'; root?: string }
  | { t: 'agent' };

export interface Ui {
  api: ApiPort;
  stack: Panel[];
  push: (p: Panel) => void;
  pop: () => void;
  closeAll: () => void;
  toast: (msg: string, action?: { label: string; run: () => void }) => void;
  refreshKey: number;
  refresh: () => void; // 휴지통·모으기·되돌리기 뒤 선반·검색·공고를 다시 읽는다
  openOriginal: (versionId: string, locator?: Json, title?: string) => void;
  viewer: { versionId: string; locator?: Json; title?: string } | null;
  closeViewer: () => void;
  postingId: string | null; // 지금 이 화면에 열린 공고 세션(저장 버튼이 이 값을 보낸다)
  setPostingId: (id: string | null) => void;
  highlightRolls: Set<string>;
  setHighlightRolls: (s: Set<string>) => void;
  openRoll: (rollId: string, documentId?: string) => void;
  activeRoll: { rollId: string; documentId?: string } | null;
  closeRoll: () => void;
  move: MoveReq | null; // ‘이동…’ 선택창
  openMove: (m: MoveReq | null) => void;
}

export interface MoveReq { documentId: string; title: string; from?: { kind: 'roll' | 'folder'; id: string; name: string } | null }

const Ctx = createContext<Ui | null>(null);
export const useUi = () => {
  const v = useContext(Ctx);
  if (!v) throw new Error('UiProvider 밖');
  return v;
};
export const useApi = () => useUi().api;

export function UiProvider({ api, children }: { api: ApiPort; children: React.ReactNode }) {
  const [stack, setStack] = useState<Panel[]>([]);
  const [toastMsg, setToast] = useState<{ msg: string; action?: { label: string; run: () => void } } | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const [viewer, setViewer] = useState<Ui['viewer']>(null);
  const [postingId, setPostingId] = useState<string | null>(null);
  const [highlightRolls, setHighlightRolls] = useState<Set<string>>(new Set());
  const [activeRoll, setActiveRoll] = useState<Ui['activeRoll']>(null);
  const [move, openMove] = useState<MoveReq | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const toast = useCallback((msg: string, action?: { label: string; run: () => void }) => {
    setToast({ msg, action });
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setToast(null), action ? 10000 : 5200); // 되돌리기 같은 동작이 있으면 누를 시간을 넉넉히
  }, []);
  const ui: Ui = {
    api, stack, push: (p) => setStack((s) => [...s, p]), pop: () => setStack((s) => s.slice(0, -1)), closeAll: () => setStack([]), toast,
    refreshKey, refresh: () => setRefreshKey((k) => k + 1),
    openOriginal: (versionId, locator, title) => setViewer({ versionId, locator, title }), viewer, closeViewer: () => setViewer(null),
    postingId, setPostingId, highlightRolls, setHighlightRolls,
    openRoll: (rollId, documentId) => { setStack([]); setActiveRoll({ rollId, documentId }); }, activeRoll, closeRoll: () => setActiveRoll(null),
    move, openMove,
  };
  // Esc: 원문 → 패널(상세) → 롤 → 선반 순서로 한 단계씩 닫는다(R11)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (move) return; // 선택창이 Esc를 먼저 처리
      if (viewer) setViewer(null);
      else if (stack.length) setStack((s) => s.slice(0, -1));
      else if (activeRoll) setActiveRoll(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [viewer, stack.length, activeRoll, move]);
  return (
    <Ctx.Provider value={ui}>
      {children}
      {toastMsg && (
        <div id="toast" role="status">
          <span>{toastMsg.msg}</span>
          {toastMsg.action && <button className="lnk" onClick={() => { toastMsg.action!.run(); setToast(null); }}>{toastMsg.action.label}</button>}
        </div>
      )}
    </Ctx.Provider>
  );
}

/** 서버 값 읽기 도우미(TanStack Query 대신 가벼운 훅: 키가 바뀌거나 refresh되면 다시 읽음). */
export function useLoad<T = Json>(fn: () => Promise<T>, deps: unknown[]): { data: T | null; error: Json | null; loading: boolean; reload: () => void } {
  const { refreshKey } = useUi();
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<Json | null>(null);
  const [loading, setLoading] = useState(true);
  const [n, setN] = useState(0);
  useEffect(() => {
    let alive = true;
    setLoading(true);
    fn().then((d) => { if (alive) { setData(d); setError(null); } }).catch((e) => { if (alive) setError(e?.body || { message: String(e) }); }).finally(() => alive && setLoading(false));
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, refreshKey, n]);
  return { data, error, loading, reload: () => setN((x) => x + 1) };
}

export const fmtDate = (iso?: string | null) => {
  if (!iso) return '';
  const d = new Date(iso);
  return d.toLocaleString('ko-KR', { timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
};

export const STATUS_KO: Record<string, string> = {
  queued: '대기', running: '처리 중', partial: '일부만 검색 가능', succeeded: '완료', needs_input: '보완 필요', paused: '일시 중지(모델 대기)',
  retryable_error: '다시 시도 가능', unsupported: '지원 범위 밖 · 원본만 보관', cancelled: '취소됨', failed: '실패',
};
