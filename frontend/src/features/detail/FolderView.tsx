/**
 * 폴더 카드 상세: 올린 폴더의 원래 구조(하위 폴더 → 파일)를 탐색하고, 파일을 미리보거나 원본을 내려받는다.
 * 안의 파일은 낱개 자료가 아니라 폴더 항목이라 요약·분류가 없다. 이름 찾기는 폴더 전체에서(GET /folders/{id}/entries?q=).
 * 사용처: Detail.tsx(문서 kind가 'folder'면 이 화면). 원본은 서버 저장소에 보관된 사본이라 Finder의 원래 폴더를 옮겨도 열린다.
 */
import React, { useEffect, useState } from 'react';
import type { Json } from '../../api/ApiPort';
import { fmtDate, useLoad, useUi } from '../../app/context';
import { ErrorLine } from '../../ui/parts';

const size = (b: number) => (b < 1024 ? `${b}B` : b < 1 << 20 ? `${(b / 1024).toFixed(1)}KB` : `${(b / (1 << 20)).toFixed(1)}MB`);
const kindOf = (mime: string, name: string) =>
  mime.startsWith('image/') ? 'image' : mime === 'application/pdf' ? 'pdf'
    : mime.startsWith('text/') || /\.(md|txt|json|xml|csv|kt|kts|java|py|js|ts|tsx|gradle|yml|yaml|toml|properties|html|css)$/i.test(name) ? 'text' : 'other';

export function FolderView({ doc, path }: { doc: Json; path?: string }) {
  const { api, toast, refresh, pop, push } = useUi();
  const id = doc.document_id;
  // path가 오면(공고 추천의 ‘원문 열기’) 그 파일이 든 하위 폴더를 열고 파일을 바로 미리 본다
  const [dir, setDir] = useState(path && path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '');
  const [q, setQ] = useState('');
  const [query, setQuery] = useState(''); // 실제로 찾는 낱말(입력 뒤 잠깐 기다렸다가)
  const [open, setOpen] = useState<Json | null>(null); // 미리보는 파일
  useEffect(() => { // 처음 열 때 path의 파일을 골라 둔다
    if (!path || open) return;
    api.folderEntries(id, path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '').then((r: Json) => { const f = (r.files || []).find((x: Json) => x.path === path); if (f) setOpen(f); }).catch(() => {});
  }, [path]);
  const [text, setText] = useState<string | null>(null);
  useEffect(() => { const t = window.setTimeout(() => setQuery(q.trim()), 250); return () => window.clearTimeout(t); }, [q]);
  const ls = useLoad(() => api.folderEntries(id, query ? '' : dir, query), [id, dir, query]);
  useEffect(() => { // 글자 파일은 내용을 받아 바로 보여준다
    setText(null);
    if (!open || kindOf(open.mime, open.name) !== 'text') return;
    fetch(api.folderFileUrl(id, open.path), { credentials: 'same-origin' }).then((r) => r.text()).then((t) => setText(t.slice(0, 200000))).catch(() => setText('내용을 불러오지 못했어요'));
  }, [open]);
  const data = ls.data;
  const stats = data?.stats || doc.folder || {};
  return (
    <div className="wrap" data-testid="folder-view">
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <div>
          <div style={{ fontSize: 22, fontWeight: 600 }}>📁 {doc.title}</div>
          <div className="small muted">폴더 카드 · 파일 {(stats.files ?? 0).toLocaleString()}개 · 하위 폴더 {(stats.dirs ?? 0).toLocaleString()}개 · {size(stats.bytes || 0)} · {fmtDate(doc.last_captured_at)} 보관 · 안의 파일은 낱개 자료로 분석하지 않아요</div>
        </div>
        <div className="row">
          {data?.merged && <button className="btn" onClick={async () => {
            try { const r = await api.unfoldFolder(id); toast(`묶기를 되돌렸어요 · 낱개 자료 ${r.restored}개`); refresh(); pop(); } catch (e: any) { toast(e?.body?.message || '되돌리지 못했어요'); }
          }}>낱개 자료로 되돌리기</button>}
          <button className="btn" onClick={async () => { await api.trash(id); toast('휴지통으로 옮겼어요', { label: '복원', run: async () => { await api.restore(id); refresh(); } }); refresh(); pop(); }}>휴지통</button>
        </div>
      </div>
      <div className="card col" style={{ gap: 10 }}>
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <div className="row small" data-testid="folder-crumbs">
            {query ? <span>‘{query}’ 이름 찾기 결과 · 폴더 전체</span>
              : (data?.breadcrumbs || [{ name: doc.title, dir: '' }]).map((c: Json, i: number, all: Json[]) => (
                <span key={c.dir}>{i > 0 && ' › '}{i === all.length - 1 ? <b>{c.name}</b> : <button className="lnk small" onClick={() => { setDir(c.dir); setOpen(null); }}>{c.name}</button>}</span>
              ))}
          </div>
          <input className="inp" style={{ width: 220 }} placeholder="폴더 안에서 파일 이름 찾기" value={q} onChange={(e) => setQ(e.target.value)} aria-label="폴더 안 파일 이름 찾기" />
        </div>
        {ls.error && <ErrorLine error={ls.error} />}
        <div className="grid2" style={{ alignItems: 'start' }}>
          <div className="col" style={{ gap: 2, maxHeight: '62vh', overflow: 'auto' }} data-testid="folder-list">
            {!query && dir && <button className="lnk small" style={{ textAlign: 'left' }} onClick={() => { setDir(dir.includes('/') ? dir.slice(0, dir.lastIndexOf('/')) : ''); setOpen(null); }}>↰ 위로</button>}
            {!query && (data?.dirs || []).map((d: Json) => (
              <button key={d.dir} className="row folder-row" data-testid="folder-dir" style={{ justifyContent: 'space-between', textAlign: 'left' }} onClick={() => { setDir(d.dir); setOpen(null); }}>
                <span>📁 {d.name}</span><span className="small muted">{d.files.toLocaleString()}개</span>
              </button>
            ))}
            {(data?.files || []).map((f: Json) => (
              <button key={f.path} className={`row folder-row${open?.path === f.path ? ' on' : ''}`} data-testid="folder-file" style={{ justifyContent: 'space-between', textAlign: 'left' }} onClick={() => setOpen(f)}>
                <span>📄 {query ? f.path : f.name}{f.notes?.length ? <span className="tag" style={{ marginLeft: 6 }}>메모 {f.notes.length}</span> : null}</span>
                <span className="small muted">{size(f.size)}</span>
              </button>
            ))}
            {data && !data.dirs.length && !data.files.length && <div className="empty">{query ? '이름이 맞는 파일이 없어요' : '빈 폴더예요'}</div>}
          </div>
          <div className="col" style={{ gap: 8 }} data-testid="folder-preview">
            {!open ? <div className="empty">파일을 누르면 여기서 미리 보고, 원본을 내려받을 수 있어요.</div> : (
              <>
                <div className="row" style={{ justifyContent: 'space-between' }}>
                  <b style={{ wordBreak: 'break-all' }}>{open.path}</b>
                  <div className="row">
                    <a className="btn sm" href={api.folderFileUrl(id, open.path)} target="_blank" rel="noreferrer">새 탭에서 열기</a>
                    <a className="btn sm pri" href={api.folderFileUrl(id, open.path, true)}>원본 내려받기</a>
                  </div>
                </div>
                {open.notes?.length > 0 && <div className="small">내 메모: {open.notes.join(' · ')}</div>}
                {open.source_document_id && <div className="row small" data-testid="folder-linked">자료실의 원래 파일과 연결돼 있어요(원본·버전·메모 그대로)
                  <button className="btn sm" onClick={() => push({ t: 'detail', documentId: open.source_document_id })}>자료 상세·메모 열기</button></div>}
                {(() => {
                  const k = kindOf(open.mime, open.name);
                  const url = api.folderFileUrl(id, open.path);
                  if (k === 'image') return <img src={url} alt={open.name} style={{ maxWidth: '100%', maxHeight: '58vh', objectFit: 'contain' }} />;
                  if (k === 'pdf') return <iframe title={open.name} src={url} style={{ width: '100%', height: '58vh', border: 0, background: '#fff' }} />;
                  if (k === 'text') return <pre style={{ maxHeight: '58vh', overflow: 'auto', whiteSpace: 'pre-wrap', fontSize: 12, background: '#fff', padding: 10, borderRadius: 8 }}>{text ?? '불러오는 중…'}</pre>;
                  return <div className="empty">이 형식은 미리보기가 없어요 · 원본을 내려받아 열어 주세요.</div>;
                })()}
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
