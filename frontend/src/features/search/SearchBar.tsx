/** 상단 검색창 + 저장한 요청 버튼 줄. 버튼은 입력창을 채우지 않고 바로 실행한다(R14). */
import React, { useState } from 'react';
import { Json, newKey } from '../../api/ApiPort';
import { useLoad, useUi } from '../../app/context';
import { RequestCard } from '../requests/RequestCard';

export function SearchBar() {
  const ui = useUi();
  const { api, push, postingId, toast } = ui;
  const [q, setQ] = useState('');
  const [focus, setFocus] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const saved = useLoad(() => api.savedRequests(), []);
  const go = (text: string) => {
    if (!text.trim()) return;
    push({ t: 'search', query: text.trim() });
    setFocus(false);
  };
  const clickSaved = async (s: Json) => {
    // 버튼 클릭 = 실행 하나. 화면에 보이는 버튼 revision과 이 화면에 열린 공고를 함께 보낸다
    const r = await api.startRun({ request_key: newKey(), saved_request_id: s.id, saved_request_revision: s.revision, posting_session_id: postingId || undefined });
    setRunId(r.run_id);
  };
  const items: Json[] = saved.data?.items || [];
  return (
    <div id="search">
      <form className="pill" onSubmit={(e) => { e.preventDefault(); go(q); }}>
        <svg width="15" height="15" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="5.2" fill="none" stroke="#3A3B3F" strokeWidth="1.6" /><path d="M11 11l3.5 3.5" stroke="#3A3B3F" strokeWidth="1.6" strokeLinecap="round" /></svg>
        <label htmlFor="q" className="sr">자료를 찾거나, 모아 달라고 해보세요</label>
        <input id="q" value={q} onChange={(e) => setQ(e.target.value)} onFocus={() => setFocus(true)} onBlur={() => window.setTimeout(() => setFocus(false), 200)} placeholder="자료를 찾거나, 모아 달라고 해보세요" autoComplete="off" />
        <button id="searchGo" type="submit">검색</button>
      </form>
      <div id="below">
        {items.length > 0 && (
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            {items.map((s) => (
              <span key={s.id} className="row" style={{ gap: 2 }}>
                <button className="sreq" onClick={() => clickSaved(s)} title={`${s.text}${s.needs_posting ? ' · 열린 공고 기준' : ''}`}>▶ {s.name}</button>
                <button className="lnk small" aria-label={`${s.name} 버튼 삭제`} onClick={async () => { await api.deleteSavedRequest(s.id); saved.reload(); toast('버튼을 지웠어요 · 통·컷·원본은 그대로예요'); }}>×</button>
              </span>
            ))}
          </div>
        )}
        {focus && !runId && (
          <div className="pop">
            <div className="small muted">찾기는 결과만 보여주고, ‘모아줘’라고 하면 목적 통에 담아요. 이미지·표로 찾으려면 <button className="lnk small" onMouseDown={() => push({ t: 'capture' })}>캡처로 검색</button> (저장되지 않아요).</div>
          </div>
        )}
        {runId && <RequestCard runId={runId} compact onClose={() => setRunId(null)} />}
      </div>
    </div>
  );
}
