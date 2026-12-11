/** 검색 결과 목록 — 두 줄 카드(제목·형식·소속 / 가장 잘 맞는 원문 한 줄 + 위치). 근거는 펼쳐 보기. */
import React from 'react';
import type { Json } from '../../api/ApiPort';
import { useUi } from '../../app/context';
import { Highlight, Loc } from '../../ui/parts';

export function HitRow({ h, terms }: { h: Json; terms: string[] }) {
  const { push, openRoll, openMove } = useUi();
  const ev = h.evidence?.[0];
  return (
    <div className="hit">
      <div style={{ flex: 1, minWidth: 0 }}>
        <div className="row" style={{ gap: '8px 10px' }}>
          <button className="nm2" onClick={() => push({ t: 'detail', documentId: h.document_id, versionId: h.version_id })}>{h.title}</button>
          <span className="mono small muted">{(h.ext || h.format || '').replace('.', '').toUpperCase()}</span>
          {h.old_version_only && <span className="tag dash" title="옛 버전에서만 일치">옛 버전 일치</span>}
          {h.match_type === 'semantic' && <span className="tag dash">의미 유사</span>}
          {[...new Set<string>(h.why || [])].filter((w) => w !== '본문' && !(h.match_type === 'semantic' && w === '의미 유사')).map((w) => <span key={w} className="tag">{w}</span>)}
          {(h.rolls || []).slice(0, 2).map((r: Json) => <button key={r.id} className="chip" onClick={() => openRoll(r.id, h.document_id)}>{r.name}</button>)}
          <button className="lnk small" data-testid="hit-move" onClick={() => openMove({ documentId: h.document_id, title: h.title })}>이동…</button>
        </div>
        {ev && (
          <div className="row" style={{ marginTop: 5, fontSize: 15, lineHeight: 1.55 }}>
            <span><Highlight text={ev.quote} terms={terms} /></span>
            <Loc ev={ev} title={h.title} />
            {h.old_version_only && <button className="lnk small" onClick={() => push({ t: 'detail', documentId: h.document_id, versionId: h.current_version_id })}>최신본으로</button>}
          </div>
        )}
        {h.evidence?.length > 1 && (
          <details style={{ marginTop: 6 }}><summary>근거 {h.evidence.length}곳</summary>
            {h.evidence.slice(1).map((e: Json, i: number) => <div key={i} className="row small"><span className="ev">{e.quote.slice(0, 120)}</span><Loc ev={e} title={h.title} /></div>)}
          </details>
        )}
      </div>
    </div>
  );
}

export function SearchResults({ res, onRelax }: { res: Json; onRelax?: (r: Json) => void }) {
  const terms = (res.applied_filters || []).filter((c: Json) => c.kind === 'text').map((c: Json) => c.value);
  return (
    <div>
      {(res.hits || []).map((h: Json) => <HitRow key={h.document_id} h={h} terms={terms} />)}
      {!res.hits?.length && (
        <div className="col">
          <div className="empty">원래 조건으로는 자료가 없어요.</div>
          {(res.relaxations || []).map((r: Json, i: number) => (
            <button key={i} className="chip" style={{ alignSelf: 'flex-start' }} onClick={() => onRelax?.(r)}>{r.changes.join(' + ')} → {r.count}개</button>
          ))}
          {!res.relaxations?.length && <div className="small muted">다른 검색어로 찾아보거나, 아직 처리 중인 자료는 처리함에서 확인해 주세요.</div>}
        </div>
      )}
    </div>
  );
}
