/**
 * ChatGPT 구독 연동 화면 조각.
 * - ChatGptCard: 처리함(설정)의 연결·상태·모델 선택·기본 방식·연결 해제.
 * - useAiPick: 공고 맞춤·AI에게 요청에서 이번 실행의 방식(로컬 / ChatGPT) 선택 + 전송 안내.
 * - AiFailure: 클라우드 오류 원인 + ‘다시 시도’ / ‘로컬 AI로 실행’.
 * - LoginReturn: 로그인 후 돌아왔을 때 결과 안내(주소의 ?chatgpt=…를 지움).
 */
import React, { useEffect, useState } from 'react';
import { AiProvider, Json } from '../../api/ApiPort';
import { useLoad, useUi } from '../../app/context';

const RETURN_MSG: Record<string, string> = {
  connected: 'ChatGPT를 연결했어요 · 모델을 고르면 공고 맞춤·AI에게 요청에서 쓸 수 있어요',
  cancelled: 'ChatGPT 연결을 취소했어요 · 다시 연결할 수 있어요',
  forbidden: '구독 사용을 승인하지 않았거나 이 계정은 쓸 수 없어요 · 다시 연결해 주세요',
  config: 'ChatGPT 로그인 확인에 실패했어요(요청 만료·주소 불일치) · 다시 연결해 주세요',
  unavailable: 'ChatGPT에 연결하지 못했어요(네트워크) · 다시 연결해 주세요',
};

export function LoginReturn() {
  const { push, toast } = useUi();
  useEffect(() => {
    const r = new URLSearchParams(window.location.search).get('chatgpt');
    if (!r) return;
    window.history.replaceState(null, '', window.location.pathname);
    push({ t: 'inbox' });
    toast(RETURN_MSG[r] || RETURN_MSG.config);
  }, []);
  return null;
}

export function ChatGptCard() {
  const { api, toast } = useUi();
  const st = useLoad(() => api.chatgpt(), []);
  const [models, setModels] = useState<Json[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [consent, setConsent] = useState(false);
  const s: Json = st.data || {};
  useEffect(() => {
    if (!s.connected) { setModels(null); return; }
    api.chatgptModels().then((r) => setModels(r.models || [])).catch((e: any) => setErr(e?.body?.message || '모델 목록을 받지 못했어요'));
  }, [s.connected]);
  const connect = async () => {
    setBusy(true); setErr(null);
    try { const r = await api.chatgptConnect(window.location.origin); window.location.href = r.authorize_url; } catch (e: any) { setErr(e?.body?.message || '연결을 시작하지 못했어요'); setBusy(false); }
  };
  const disconnect = async () => {
    setBusy(true);
    try {
      const r = await api.chatgptDisconnect();
      toast(r.remote_logout === false ? '이 맥의 연결은 지웠지만 OpenAI 쪽 로그아웃은 확인하지 못했어요 · chatgpt.com에서 연결된 앱을 확인해 주세요' : 'ChatGPT 연결을 해제했어요 · 이제 로컬 AI만 써요');
      st.reload();
    } finally { setBusy(false); }
  };
  return (
    <div className="card col" data-testid="chatgpt-card" style={{ gap: 8 }}>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <div>
          <div className="sec">ChatGPT 연결 · {s.connected ? '연결됨' : s.state === 'needs_login' ? '다시 로그인 필요' : '연결 안 됨'}</div>
          <div className="sub" data-testid="chatgpt-state">{s.connected ? `${s.email || 'ChatGPT 계정'} · 구독 사용량으로 실행` : '공고 요건 추출과 AI에게 요청 계획을 내 ChatGPT 구독으로 실행할 수 있어요(선택)'}</div>
        </div>
        <div className="row">
          {!s.connected && <button className="btn pri" data-testid="chatgpt-connect" disabled={busy} onClick={connect}>ChatGPT로 계속하기</button>}
          {s.connected && <button className="btn" data-testid="chatgpt-disconnect" disabled={busy} onClick={disconnect}>연결 해제</button>}
        </div>
      </div>
      {s.last_error && !s.connected && <div className="small" role="alert">마지막 문제: {s.last_error.kind === 'login' ? '로그인이 만료됐어요(다시 연결해 주세요)' : s.last_error.detail || s.last_error.kind}</div>}
      {s.remote_logout_failed && <div className="small" role="alert" data-testid="chatgpt-revoke-failed">지난 연결 해제 때 OpenAI 쪽 로그아웃을 확인하지 못했어요. chatgpt.com 설정에서 연결된 앱을 확인해 주세요.</div>}
      {s.connected && (
        <div className="row" style={{ flexWrap: 'wrap', gap: 12 }}>
          <label className="small">모델 <select className="inp" data-testid="chatgpt-model" value={s.model || ''} onChange={async (e) => {
            try { await api.chatgptSetModel(e.target.value); st.reload(); } catch (x: any) { toast(x?.body?.message || '모델을 바꾸지 못했어요'); }
          }}>
            <option value="" disabled>{models ? '모델 고르기' : '목록 받는 중…'}</option>
            {(models || []).map((m) => <option key={m.slug} value={m.slug}>{m.name}</option>)}
          </select></label>
          {s.mode !== 'chatgpt' && <label className="small">공고·요청의 기본 방식 <select className="inp" data-testid="ai-default" value={s.default_provider || 'local'} onChange={async (e) => {
            try { await api.setAiProvider(e.target.value as AiProvider); st.reload(); } catch (x: any) { toast(x?.body?.message || '바꾸지 못했어요'); }
          }}>
            <option value="local">로컬 AI(이 맥)</option>
            <option value="chatgpt" disabled={!s.model}>ChatGPT</option>
          </select></label>}
          <a className="lnk small" href="https://chatgpt.com/settings/usage" target="_blank" rel="noreferrer">사용량 보기</a>
        </div>
      )}
      {s.connected && s.model && (
        <div className="col" data-testid="ai-mode" style={{ gap: 6, borderTop: '1px solid var(--rule2)', paddingTop: 8 }}>
          <div className="small"><b>GPT 판단 방식</b>: {s.mode === 'chatgpt' ? 'ChatGPT 구독(Ollama 사용 안 함)' : '로컬 AI(Ollama)'}</div>
          {s.mode !== 'chatgpt' ? (
            <>
              <label className="small"><input type="checkbox" data-testid="ai-mode-consent" checked={consent} onChange={(e) => setConsent(e.target.checked)} /> {s.consent}</label>
              <div className="row"><button className="btn sm pri" data-testid="ai-mode-chatgpt" disabled={!consent || busy} onClick={async () => {
                setBusy(true);
                try { const r = await api.setAiMode('chatgpt', true); toast(`ChatGPT 모드로 바꿨어요${r.held_jobs ? ` · 기다리던 작업 ${r.held_jobs}개는 처리함에서 다시 처리할지 고를 수 있어요` : ''} · 기존 자료는 보내지 않았어요`); st.reload(); } catch (x: any) { toast(x?.body?.message || '바꾸지 못했어요'); } finally { setBusy(false); }
              }}>모든 GPT 판단을 ChatGPT로</button></div>
            </>
          ) : (
            <div className="row"><button className="btn sm" data-testid="ai-mode-local" disabled={busy} onClick={async () => {
              try { await api.setAiMode('local', false); toast('로컬 AI(Ollama) 모드로 돌아왔어요'); st.reload(); } catch (x: any) { toast(x?.body?.message || '바꾸지 못했어요'); }
            }}>로컬 AI(Ollama)로 돌아가기</button></div>
          )}
        </div>
      )}
      <div className="small muted">{s.mode === 'chatgpt' ? '요약·분류·분석·검색 의도·공고·요청 계획은 ChatGPT 구독으로, 의미 검색 벡터·원본·검색 DB는 이 맥에서 처리해요.' : '파일 요약·분류는 이 맥의 로컬 AI로, 의미 검색 벡터는 이 맥의 bge-m3 ONNX로 처리해요.'} 토큰은 이 맥의 서버에만 보관하고 백업 파일에는 넣지 않아요.</div>
      {err && <div className="small" role="alert">{err}</div>}
    </div>
  );
}

/** 이번 실행의 방식. 연결 전에는 로컬만. 반환: [선택, 선택기 요소]. */
export function useAiPick(what: '공고' | '요청'): [AiProvider, React.ReactNode, 'local' | 'chatgpt'] {
  const { api } = useUi();
  const st = useLoad(() => api.chatgpt(), []);
  const s: Json = st.data || {};
  const ok = !!(s.connected && s.model);
  const [pick, setPick] = useState<AiProvider | null>(null);
  const cloudMode = s.mode === 'chatgpt';
  const value: AiProvider = cloudMode ? 'chatgpt' : ok ? (pick || s.default_provider || 'local') : 'local';
  if (cloudMode) {
    return [value, <div className="small" data-testid="ai-pick" data-value="chatgpt"><span className="muted">실행: ChatGPT{s.model ? ` · ${s.model}` : ''}</span>{what === '요청' ? ' · 요청 문장(‘방금 요청’을 말하면 그 문장 포함)만 OpenAI로 보내요. 내 자료 검색·실행은 이 맥에서 해요.' : ''}</div>, 'chatgpt'];
  }
  const el = (
    <div className="col" style={{ gap: 4 }} data-testid="ai-pick" data-value={value}>
      <div className="row small" role="radiogroup" aria-label="AI 실행 방식">
        <span className="muted">실행:</span>
        <label><input type="radio" name={`ai-${what}`} checked={value === 'local'} onChange={() => setPick('local')} data-testid="ai-pick-local" /> 로컬 AI(이 맥)</label>
        <label title={ok ? '' : '처리함에서 ChatGPT를 연결하고 모델을 고르면 쓸 수 있어요'}>
          <input type="radio" name={`ai-${what}`} disabled={!ok} checked={value === 'chatgpt'} onChange={() => setPick('chatgpt')} data-testid="ai-pick-chatgpt" /> ChatGPT{ok ? ` · ${s.model}` : ' (연결 안 됨)'}
        </label>
      </div>
      {value === 'chatgpt' && what === '요청' && <div className="small" data-testid="ai-pick-notice">요청 문장(‘방금 요청’을 말하면 그 문장 포함)만 OpenAI로 보내요. 내 자료 검색·실행은 이 맥에서 해요.</div>}
    </div>
  );
  return [value, el, 'local'];
}

export const AI_LABEL = (p?: string, m?: string) => (p === 'chatgpt' ? `ChatGPT${m ? ` · ${m}` : ''}` : '로컬 AI');

export function AiFailure({ error, onRetry, onLocal }: { error: Json | null; onRetry: () => void; onLocal: () => void }) {
  const { api } = useUi();
  const st = useLoad(() => api.chatgpt(), []);
  const cloudMode = st.data?.mode === 'chatgpt';
  if (!error) return null;
  if (cloudMode) { // Ollama를 쓰지 않는 설정: ‘로컬 AI로 실행’ 대신 ChatGPT로 다시
    return (
      <div className="row" role="alert" data-testid="ai-failure" data-kind={error.kind} style={{ background: 'rgba(179,38,30,.06)', padding: 8, borderRadius: 8, flexWrap: 'wrap' }}>
        <span className="small" style={{ flex: 1 }}>{error.message}{error.kind === 'login' ? ' · 처리함에서 다시 연결해 주세요' : ''}</span>
        {error.kind !== 'login' && error.kind !== 'forbidden' && <button className="btn sm pri" data-testid="ai-retry" onClick={onRetry}>{error.kind === 'mode_switched' ? 'ChatGPT로 다시 처리' : '다시 시도'}</button>}
      </div>
    );
  }
  return (
    <div className="row" role="alert" data-testid="ai-failure" data-kind={error.kind} style={{ background: 'rgba(179,38,30,.06)', padding: 8, borderRadius: 8, flexWrap: 'wrap' }}>
      <span className="small" style={{ flex: 1 }}>{error.message}{error.kind === 'login' ? ' · 처리함에서 다시 연결해 주세요' : ''}</span>
      {error.kind !== 'login' && error.kind !== 'forbidden' && <button className="btn sm" data-testid="ai-retry" onClick={onRetry}>다시 시도</button>}
      <button className="btn sm pri" data-testid="ai-local" onClick={onLocal}>로컬 AI로 실행</button>
    </div>
  );
}
