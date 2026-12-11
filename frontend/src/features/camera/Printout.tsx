/**
 * 카메라 인화 연출: 셔터(흔들림·렌즈 플래시·선택적 찰칵 소리) → 원본 저장 확인 → 배출구에서 카드가 밀려 나옴 → 최근 카드 자리에 놓임.
 * 화면 연출일 뿐 원본·카드 위치·드래그에는 손대지 않는다. 상태는 메모리에만 있어 새로고침·기존 카드 열기에서는 다시 재생되지 않는다.
 */
import React, { useEffect, useState } from 'react';

export interface PrintCard { docId?: string; name: string; kind: string; thumb?: string; folderCount?: number }
export interface PrintJob {
  id: string;
  phase: 'saving' | 'eject' | 'land';
  cards: PrintCard[];
  label: string; // 카드 아래 상태(‘저장됨’, ‘3개 저장됨’, ‘2개 저장 · 1개 실패’)
}

const SOUND_KEY = 'inkwell.shutterSound';
export const soundOn = () => localStorage.getItem(SOUND_KEY) !== 'off';
export const setSound = (on: boolean) => localStorage.setItem(SOUND_KEY, on ? 'on' : 'off');
export const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;

/** 찰칵: 파일 없이 짧은 잡음 두 번(셔터 막이 열리고 닫힘). 소리를 낼 수 없는 환경이면 조용히 넘어간다. */
export function shutterSound() {
  if (!soundOn()) return;
  try {
    const AC = (window as any).AudioContext || (window as any).webkitAudioContext;
    const ctx: AudioContext = new AC();
    const click = (at: number, gain: number) => {
      const len = Math.floor(ctx.sampleRate * 0.035);
      const buf = ctx.createBuffer(1, len, ctx.sampleRate);
      const d = buf.getChannelData(0);
      for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / len, 3);
      const src = ctx.createBufferSource(); const g = ctx.createGain();
      src.buffer = buf; g.gain.value = gain; src.connect(g).connect(ctx.destination); src.start(ctx.currentTime + at);
    };
    click(0, 0.5); click(0.07, 0.35);
    window.setTimeout(() => ctx.close(), 400);
  } catch { /* 소리 없이도 셔터 동작은 보인다 */ }
}

const EXT: [RegExp, string][] = [[/\.(png|jpe?g|gif|webp|heic|bmp)$/i, 'image'], [/\.pdf$/i, 'PDF'], [/\.(pptx?|key|odp)$/i, 'PPT'],
  [/\.(docx?|odt|rtf)$/i, 'DOC'], [/\.(hwpx?)$/i, 'HWP'], [/\.(xlsx?|csv|ods|numbers)$/i, '표'], [/\.(txt|md)$/i, 'TXT']];
export function fileKind(name: string): string {
  const hit = EXT.find(([re]) => re.test(name));
  return hit ? hit[1] : (name.split('.').pop() || 'FILE').slice(0, 5).toUpperCase();
}

function Face({ c }: { c: PrintCard }) {
  if (c.thumb) return <img src={c.thumb} alt="" style={{ width: '100%', height: '100%', objectFit: 'cover' }} />;
  const folder = c.folderCount !== undefined;
  return (
    <div className="ej-kind">
      <b>{folder ? '폴더' : c.kind}</b>
      <span>{folder ? `하위 ${c.folderCount}개` : c.name}</span>
    </div>
  );
}

/**
 * from: 배출구(슬롯) 가운데의 화면 좌표와 카메라 배율·기울기. to: 놓일 즉석 사진의 왼쪽 위 좌표와 기울기(fade면 작아지며 사라짐: 좁은 화면).
 * 감싸는 상자의 위쪽 가장자리를 슬롯에 맞추고 넘치는 부분을 숨겨, 슬롯 위(카메라 안)에 있는 카드 부분은 보이지 않게 한다.
 */
export function Printout({ job, from, to, onOpen }: {
  job: PrintJob;
  from: { x: number; y: number; scale: number; rot: number };
  to: { x: number; y: number; rot: number; fade?: boolean };
  onOpen: () => void;
}) {
  const [out, setOut] = useState(false); // 처음 그림은 카메라 안, 다음 프레임부터 밀려 나옴
  useEffect(() => {
    if (job.phase !== 'eject') return;
    setOut(false);
    let r2 = 0;
    const r1 = requestAnimationFrame(() => { r2 = requestAnimationFrame(() => setOut(true)); });
    return () => { cancelAnimationFrame(r1); cancelAnimationFrame(r2); };
  }, [job.id, job.phase]);
  const rm = reducedMotion();
  const land = job.phase === 'land';
  const rad = (to.rot * Math.PI) / 180;
  // 기준점이 위쪽 가운데라, 가운데를 축으로 도는 즉석 사진과 같은 자리에 오도록 보정
  const pos = land
    ? { left: to.x + 116 * Math.sin(rad), top: to.y + 116 * (1 - Math.cos(rad)), transform: `rotate(${to.rot}deg) scale(${to.fade ? 0.3 : 1})`, opacity: to.fade ? 0 : 1 }
    : { left: from.x - 100, top: from.y, transform: `rotate(${from.rot}deg) scale(${from.scale})`, opacity: 1 };
  const stack = job.cards.slice(0, 3);
  return (
    <button type="button" className={`ejWrap${land ? ' land' : ''}${rm ? ' rm' : ''}`} data-testid="eject" data-phase={job.phase}
      style={pos} onClick={onOpen} aria-label={`방금 넣은 자료 ${stack[0]?.name || ''} 열기 · ${job.label}`}>
      <div className="ejIn" style={{ transform: out || land || rm ? 'translateY(0)' : 'translateY(-101%)' }}>
        {stack.slice(1).reverse().map((_, i) => <div key={i} className="ej back" style={{ transform: `translate(${(i + 1) * 7}px, ${(i + 1) * 4}px) rotate(${(i + 1) * 3}deg)` }} />)}
        <div className="ej">
          <div className="ph"><Face c={stack[0]} /></div>
          <div className="cap"><span>{job.cards.length > 1 ? `${stack[0].name} 외` : stack[0].name}</span><small data-testid="eject-label">{job.label}</small></div>
        </div>
      </div>
    </button>
  );
}
