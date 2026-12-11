/** createApp: 컴포지션 루트(프런트). HttpApi를 넣고, 예시 체험 중에는 FakeApi로 바꿔 끼운다(실제 서버에 쓰지 않음). */
import React, { useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import type { ApiPort } from '../api/ApiPort';
import { demoApi } from '../api/FakeApi';
import { HttpApi } from '../api/HttpApi';
import { AgentPanel } from '../features/agent/AgentPanel';
import { Compare, Detail, Revision, Viewer } from '../features/detail/Detail';
import { Home } from '../features/camera/Home';
import { AllShelf, CaptureSearch, Inbox, Trash } from '../features/inbox/Panels';
import { MapPanel } from '../features/map/MapPanel';
import { PostingPanel } from '../features/posting/PostingPanel';
import { SearchPanel } from '../features/search/SearchPanel';
import { MovePicker } from '../features/move/MovePicker';
import { LoginReturn } from '../features/ai/ChatGpt';
import '../ui/styles.css';
import { Panel, UiProvider, useUi } from './context';

const TITLES: Record<Panel['t'], string> = { search: '검색 결과', capture: '캡처로 검색', posting: '공고 맞춤', inbox: '처리함', trash: '휴지통', shelf: '전체 선반', detail: '자료 상세', compare: '나란히 비교', revision: '수정본 확인', map: '근거 지도', agent: 'AI에게 요청' };

function Panels() {
  const { stack, pop, closeAll } = useUi();
  const top = stack[stack.length - 1];
  if (!top) return null;
  let body: React.ReactNode = null;
  switch (top.t) {
    case 'search': body = <SearchPanel query={top.query} />; break;
    case 'capture': body = <CaptureSearch />; break;
    case 'posting': body = <PostingPanel />; break;
    case 'inbox': body = <Inbox />; break;
    case 'trash': body = <Trash />; break;
    case 'shelf': body = <AllShelf />; break;
    case 'detail': body = <Detail key={top.documentId + (top.versionId || '') + (top.path || '')} documentId={top.documentId} versionId={top.versionId} path={top.path} />; break;
    case 'compare': body = <Compare left={top.left} right={top.right} />; break;
    case 'revision': body = <Revision key={top.cid} cid={top.cid} />; break;
    case 'map': body = <MapPanel root={top.root} />; break;
    case 'agent': body = <AgentPanel />; break;
  }
  return (
    <div id="panel" role="dialog" aria-label={TITLES[top.t]}>
      <header>
        <div className="row"><button className="btn sm" onClick={pop}>← 뒤로 · Esc</button><span className="sec">{TITLES[top.t]}</span></div>
        <button className="btn sm" onClick={closeAll}>카메라로</button>
      </header>
      <div id="panelBody">{body}</div>
    </div>
  );
}

function Root() {
  const real = useMemo<ApiPort>(() => new HttpApi(), []);
  const [demo, setDemo] = useState<ApiPort | null>(null);
  return (
    <UiProvider key={demo ? 'demo' : 'real'} api={demo || real}>
      {demo && (
        <div style={{ position: 'absolute', top: 96, right: 40, zIndex: 70, background: '#fff', border: '1px solid var(--ink)', borderRadius: 6, padding: '8px 12px', fontSize: 13, display: 'flex', gap: 12 }}>
          <span><b>예시 체험 중</b> · 내 자료실과 분리돼요 · 예시 18개</span>
          <button className="lnk" onClick={() => setDemo(null)}>체험 끝내기</button>
        </div>
      )}
      <Home onDemo={demo ? undefined : () => setDemo(demoApi())} />
      <Panels />
      <LoginReturn />
      <Viewer />
      <MovePicker />
    </UiProvider>
  );
}

createRoot(document.getElementById('root')!).render(<Root />);
