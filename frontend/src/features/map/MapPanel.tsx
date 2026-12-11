/**
 * 3D 근거 지도(R05): 전체(카테고리만) → 카테고리 상세(파일 카드·저장된 연결) → 파일 또는 연결 근거.
 * 드래그=회전, 휠=확대·축소, Shift+드래그=이동. 카테고리를 누르면 카메라가 그쪽으로 들어가며 다른 카테고리는 사라진다.
 * 상세는 그 통의 자료만 서버에서 불러오고(root=통), ‘1단계 이웃’을 켰을 때만 연결된 바깥 자료까지 불러온다(depth 2).
 * 문서가 직접 지목한 관계=실선, AI 유사 제안=점선, 내가 확정=굵은 선 + ‘확정’. DB가 관계의 원본이다.
 * WebGL을 쓸 수 없거나 ‘목록으로 보기’면 같은 범위를 목록으로 보여준다. 뒤로 가기는 시점·선택·필터를 복원한다.
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { Json } from '../../api/ApiPort';
import { useLoad, useUi } from '../../app/context';
import { Loc } from '../../ui/parts';
import { P3, UNSORTED, categoryLayout, categoryLinks, detailLayout, shortLoc } from './layout';

declare const THREE: any;

interface View {
  yaw: number; pitch: number; dist: number | null; target: P3; // dist null = 장면에 맞춤
  cat: string | null; sel: string | null; rel: string | null;
  oneHop: boolean; confirmedOnly: boolean; origin: string; catLinks: boolean; list: boolean;
}
const OVERVIEW = { yaw: 0, pitch: 0.16, dist: null, target: [0, 0, 0] as P3 };
const DETAIL_CAM = { yaw: 0, pitch: 0.58, dist: null, target: [0, 0, 0] as P3 };
const INIT: View = { ...OVERVIEW, cat: null, sel: null, rel: null, oneHop: false, confirmedOnly: false, origin: '', catLinks: false, list: false };
const CARD_W = 1.5, CARD_H = 1.9;
const FMT: Record<string, string> = { image: 'PNG', url: 'URL', text: 'TXT', md: 'MD' };
const fmtLabel = (f?: string) => (f ? FMT[f] || f.toUpperCase() : '파일');
const ease = (x: number) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);

interface Label { id: string; kind: 'cat' | 'card' | 'badge'; x: number; y: number; a: number; text: string; sub?: string; fmt?: string; ext?: boolean; on?: boolean }

function hasWebGL(): boolean {
  try {
    if ((window as any).__inkwellNoWebGL) return false;
    const c = document.createElement('canvas');
    return !!(c.getContext('webgl2') || c.getContext('webgl')) && typeof THREE !== 'undefined';
  } catch { return false; }
}

function camPos(v: { yaw: number; pitch: number; dist: number; target: P3 }): P3 {
  const [tx, ty, tz] = v.target;
  return [tx + v.dist * Math.cos(v.pitch) * Math.sin(v.yaw), ty + v.dist * Math.sin(v.pitch), tz + v.dist * Math.cos(v.pitch) * Math.cos(v.yaw)];
}

export function MapPanel({ root }: { root?: string }) {
  const { api, push, openOriginal, toast } = useUi();
  const [view, setView] = useState<View>(INIT);
  const hist = useRef<View[]>([]);
  const filt = { review_state: view.confirmedOnly ? 'confirmed' : undefined, origin: view.origin || undefined };
  // 전체: 카테고리 수·소속·(켰을 때) 카테고리 연결 계산용. 화면에는 카테고리만 그린다.
  const ov = useLoad(() => api.graph(filt), [view.confirmedOnly, view.origin]);
  // 상세: 고른 통만. 이웃은 depth 2일 때만 서버가 함께 준다.
  const dg = useLoad(() => (view.cat && view.cat !== UNSORTED ? api.graph({ ...filt, root: view.cat, depth: view.oneHop ? '2' : '1' }) : Promise.resolve(null)), [view.cat, view.oneHop, view.confirmedOnly, view.origin]);
  const rel = useLoad(() => (view.rel ? api.relation(view.rel) : Promise.resolve(null)), [view.rel]);
  const hidden = useLoad(() => api.graph({ review_state: 'hidden' }), []);
  const mount = useRef<HTMLDivElement>(null);
  const three = useRef<Json>({});
  const [labels, setLabels] = useState<Label[]>([]);
  const [fps, setFps] = useState<number | null>(null);
  const webgl = useMemo(hasWebGL, []);

  // ── 전체 지도 자료: 카테고리(통) + 어느 통에도 없는 자료는 ‘미분류’ ──
  const over = useMemo(() => {
    const g = ov.data;
    if (!g) return null;
    const rollsOf: Record<string, string[]> = {};
    for (const e of g.edges) if (e.type === 'membership') (rollsOf[e.source] ||= []).push(e.target);
    const docs: Json[] = g.nodes.filter((n: Json) => n.type === 'document');
    const unsorted = docs.filter((d) => !rollsOf[d.id]).map((d) => d.id);
    const cats: Json[] = g.nodes.filter((n: Json) => n.type === 'topic').sort((a: Json, b: Json) => b.count - a.count || a.label.localeCompare(b.label));
    if (unsorted.length) cats.push({ id: UNSORTED, type: 'topic', label: '미분류', count: unsorted.length });
    for (const id of unsorted) rollsOf[id] = [UNSORTED];
    const name: Record<string, string> = Object.fromEntries(cats.map((c) => [c.id, c.label]));
    const counts = Object.fromEntries(cats.map((c) => [c.id, c.count]));
    const lay = categoryLayout(cats.map((c) => c.id), counts);
    const links = categoryLinks(g.edges.filter((e: Json) => e.type === 'relation'), rollsOf);
    return { cats, rollsOf, unsorted, name, lay, links, docs, g };
  }, [ov.data]);

  // ── 상세 지도 자료: 안쪽 자료 + 저장된 연결, 이웃은 1단계 이웃을 켰을 때만 ──
  const detail = useMemo(() => {
    if (!view.cat || !over) return null;
    const G = view.cat === UNSORTED ? over.g : dg.data;
    if (!G) return null;
    const inSet = new Set<string>(view.cat === UNSORTED ? over.unsorted : G.edges.filter((e: Json) => e.type === 'membership' && e.target === view.cat).map((e: Json) => e.source));
    const byId: Record<string, Json> = Object.fromEntries(G.nodes.filter((n: Json) => n.type === 'document').map((n: Json) => [n.id, n]));
    const rels: Json[] = G.edges.filter((e: Json) => e.type === 'relation');
    const inner = [...inSet].filter((id) => byId[id]).map((id) => byId[id]);
    const innerRels = rels.filter((e) => inSet.has(e.source) && inSet.has(e.target));
    const outerRels = view.oneHop ? rels.filter((e) => inSet.has(e.source) !== inSet.has(e.target) && byId[e.source] && byId[e.target]) : [];
    const anchor: Record<string, string> = {};
    for (const e of outerRels) { const [i, o] = inSet.has(e.source) ? [e.source, e.target] : [e.target, e.source]; anchor[o] ||= i; }
    const outer = Object.keys(anchor).map((id) => byId[id]);
    const lay = detailLayout(inner.map((d) => d.id), outer.map((d) => ({ id: d.id, anchor: anchor[d.id] })));
    const shown = [...innerRels, ...outerRels];
    const loc: Record<string, string | null> = {};
    for (const e of shown) {
      loc[e.source] ||= shortLoc(e.source_loc);
      loc[e.target] ||= shortLoc(e.target_loc);
    }
    const linked = new Set(shown.flatMap((e) => [e.source, e.target]));
    const sub = (d: Json, ext: boolean) => ext
      ? `다른 주제 · ${(over.rollsOf[d.id] || []).filter((r) => r !== view.cat).map((r) => over.name[r]).filter(Boolean).join(', ') || '미분류'}`
      : loc[d.id] || (linked.has(d.id) ? '' : '연결 없음');
    return { inner, outer, rels: shown, lay, sub, truncated: !!G.truncated };
  }, [view.cat, view.oneHop, over, dg.data]);

  const go = (patch: Partial<View>) => { hist.current.push(view); setView((v) => ({ ...v, ...patch })); };
  const back = () => { const v = hist.current.pop(); if (v) { three.current.tween = null; setView(v); } };
  const toAll = () => { three.current.tween = null; go({ ...OVERVIEW, cat: null, sel: null, rel: null, oneHop: false }); };

  // 카테고리로 들어가기: 카메라가 그 노드로 다가가며 다른 카테고리가 사라진 뒤 상세로 바꾼다.
  const enter = (catId: string) => {
    const t = three.current;
    const p = over?.lay.pos[catId];
    const finish = () => { t.entering = true; go({ ...DETAIL_CAM, cat: catId, sel: null, rel: null }); };
    if (!webgl || !t.camera || !p || view.list) { finish(); return; }
    t.tween = { from: { yaw: view.yaw, pitch: view.pitch, dist: view.dist ?? t.fit, target: view.target }, to: { yaw: 0, pitch: 0.1, dist: 3.4, target: p }, t0: performance.now(), ms: 700, except: catId, done: finish };
  };

  // 자료 상세에서 ‘지도에서 보기’: 그 자료가 든 카테고리 상세로 바로 연다.
  const rootDone = useRef(false);
  useEffect(() => {
    if (!root || rootDone.current || !over) return;
    rootDone.current = true;
    const id = `doc:${root}`;
    const cat = over.rollsOf[id]?.[0];
    if (cat) setView((v) => ({ ...v, ...DETAIL_CAM, cat, sel: id }));
    else toast('지도에서 찾을 수 없는 자료예요');
  }, [over, root]);

  // ─────────────── Three.js 장면 ───────────────
  useEffect(() => {
    if (!webgl || !mount.current) return;
    const el = mount.current;
    const W = el.clientWidth, H = el.clientHeight;
    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio));
    renderer.setSize(W, H);
    renderer.setClearColor(0xf4f5f7);
    el.prepend(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(45, W / H, 0.1, 500);
    scene.add(new THREE.AmbientLight(0xffffff, 0.85));
    const dl = new THREE.DirectionalLight(0xffffff, 0.7);
    dl.position.set(5, 10, 7);
    scene.add(dl);
    const group = new THREE.Group();
    scene.add(group);
    const ray = new THREE.Raycaster();
    three.current = { ...three.current, renderer, scene, camera, group, ray, el, fit: 30 };
    let raf = 0, last = performance.now(), count = 0;
    const up = new THREE.Vector3();
    const loop = () => {
      const t = three.current;
      const v = t.view as View;
      let fade = 1;
      if (t.tween) {
        const tw = t.tween;
        const k = Math.min(1, (performance.now() - tw.t0) / tw.ms);
        const e = ease(k);
        const L = (a: number, b: number) => a + (b - a) * e;
        const c = { yaw: L(tw.from.yaw, tw.to.yaw), pitch: L(tw.from.pitch, tw.to.pitch), dist: L(tw.from.dist, tw.to.dist), target: [0, 1, 2].map((i) => L(tw.from.target[i], tw.to.target[i])) as P3 };
        camera.position.set(...camPos(c));
        camera.lookAt(...c.target);
        if (tw.except) {
          fade = 1 - e;
          for (const m of t.pick || []) if (m.userData.cat && m.userData.cat !== tw.except) m.material.opacity = fade;
          for (const m of t.fadeLines || []) m.material.opacity = 0.35 * fade;
        }
        if (k >= 1) { t.tween = null; tw.done?.(); }
      } else if (v) {
        const c = { ...v, dist: v.dist ?? t.fit };
        camera.position.set(...camPos(c));
        camera.lookAt(...v.target);
      }
      for (const b of t.billboards || []) b.quaternion.copy(camera.quaternion);
      renderer.render(scene, camera);
      count++;
      const now = performance.now();
      if (now - last > 1000) { (window as any).__inkwellFps = (count * 1000) / (now - last); setFps(Math.round((count * 1000) / (now - last))); count = 0; last = now; }
      if (t.labelNodes) {
        up.set(0, 1, 0).applyQuaternion(camera.quaternion);
        const out: Label[] = [];
        for (const ln of t.labelNodes) {
          const p = new THREE.Vector3(...ln.p);
          if (ln.kind === 'card') p.addScaledVector(up, -CARD_H / 2);
          else if (ln.kind === 'cat') p.addScaledVector(up, -ln.r - 0.2);
          p.project(camera);
          if (p.z >= 1) continue;
          const a = t.tween?.except && ln.kind === 'cat' && ln.id !== t.tween.except ? fade : 1;
          out.push({ ...ln, a, x: ((p.x + 1) / 2) * el.clientWidth, y: ((1 - p.y) / 2) * el.clientHeight });
        }
        t.labels = out;
      }
      raf = requestAnimationFrame(loop);
    };
    loop();
    const lab = window.setInterval(() => three.current.labels && setLabels(three.current.labels), 33);
    // 휠은 페이지가 아니라 지도를 확대·축소한다
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const fit = three.current.fit;
      setView((v) => ({ ...v, dist: Math.max(3, Math.min(120, (v.dist ?? fit) * (1 + e.deltaY * 0.0012))) }));
    };
    el.addEventListener('wheel', wheel, { passive: false });
    return () => { cancelAnimationFrame(raf); window.clearInterval(lab); el.removeEventListener('wheel', wheel); renderer.dispose(); renderer.domElement.remove(); };
  }, [webgl]);

  useEffect(() => { three.current.view = view; }, [view]);

  // 장면 다시 짓기: 전체(카테고리 구) 또는 상세(격자·타원·카드·연결)
  useEffect(() => {
    const t = three.current;
    if (!webgl || !t.group) return;
    t.group.clear();
    t.pick = []; t.billboards = []; t.fadeLines = []; t.labelNodes = [];
    const stats = { mode: view.cat ? 'detail' : 'overview', cats: 0, cards: 0, links: 0, catLinks: 0 };
    if (!view.cat && over) {
      t.renderer.setClearColor(0xf4f5f7);
      const { pos, radius, width, height } = over.lay;
      t.fit = Math.max(16, Math.max(width / t.camera.aspect, height) * 1.25);
      for (const c of over.cats) {
        const m = new THREE.Mesh(new THREE.SphereGeometry(radius[c.id], 32, 20), new THREE.MeshLambertMaterial({ color: c.id === UNSORTED ? 0x80868b : 0x25262a, transparent: true, opacity: 1 }));
        m.position.set(...pos[c.id]);
        m.userData = { cat: c.id };
        t.group.add(m); t.pick.push(m);
        t.labelNodes.push({ id: c.id, kind: 'cat', p: pos[c.id], r: radius[c.id], text: c.label, sub: `자료 ${c.count}개` });
        stats.cats++;
      }
      if (view.catLinks) {
        for (const [k, n] of Object.entries(over.links)) {
          const [a, b] = k.split('|');
          if (!pos[a] || !pos[b]) continue;
          const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(...pos[a]), new THREE.Vector3(...pos[b])]), new THREE.LineBasicMaterial({ color: 0x5f6368, transparent: true, opacity: 0.35 }));
          t.group.add(line); t.fadeLines.push(line);
          t.labelNodes.push({ id: `cl:${k}`, kind: 'badge', p: pos[a].map((x, i) => (x + pos[b][i]) / 2), text: `${n}` });
          stats.catLinks++;
        }
      }
    } else if (view.cat && detail) {
      t.renderer.setClearColor(0xf6f7f9);
      const { pos, rx, rz } = detail.lay;
      // 가로 시야에 바깥 카드(이웃이면 1.75배 타원)까지 카드 폭 여유를 두고 들어오는 거리
      const halfW = (detail.outer.length ? rx * 1.75 : rx) + CARD_W + 0.6;
      t.fit = Math.max(10, halfW / (Math.tan((t.camera.fov / 2) * (Math.PI / 180)) * t.camera.aspect) + rz * 0.4);
      const grid = new THREE.GridHelper(120, 48, 0xd9dce0, 0xe6e8eb);
      grid.position.y = -CARD_H / 2 - 0.9;
      t.group.add(grid);
      const ring = new THREE.Line(new THREE.BufferGeometry().setFromPoints(Array.from({ length: 129 }, (_, i) => new THREE.Vector3(Math.cos((i / 128) * Math.PI * 2) * rx, 0, Math.sin((i / 128) * Math.PI * 2) * rz))), new THREE.LineDashedMaterial({ color: 0xbdc1c6, dashSize: 0.3, gapSize: 0.25 }));
      ring.computeLineDistances();
      t.group.add(ring);
      const card = (d: Json, ext: boolean) => {
        const on = view.sel === d.id;
        const g = new THREE.Group();
        g.position.set(...pos[d.id]);
        const body = new THREE.Mesh(new THREE.BoxGeometry(CARD_W, CARD_H, 0.05), new THREE.MeshBasicMaterial({ color: ext ? 0xf6d6e6 : 0xffffff }));
        body.userData = { doc: d.id };
        const edge = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(CARD_W, CARD_H, 0.05)), new THREE.LineBasicMaterial({ color: on ? 0x294d77 : ext ? 0x6f7f99 : 0x80868b }));
        g.add(body, edge);
        if (on) { const halo = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(CARD_W + 0.08, CARD_H + 0.08, 0.05)), new THREE.LineBasicMaterial({ color: 0x294d77 })); g.add(halo); }
        t.group.add(g); t.billboards.push(g); t.pick.push(body);
        t.labelNodes.push({ id: d.id, kind: 'card', p: pos[d.id], text: d.label, fmt: fmtLabel(d.format), sub: detail.sub(d, ext), ext, on });
        stats.cards++;
      };
      detail.inner.forEach((d) => card(d, false));
      detail.outer.forEach((d) => card(d, true));
      const Y = new THREE.Vector3(0, 1, 0);
      const cyl = (a: any, b: any, r: number, mat: any) => {
        const dir = b.clone().sub(a), len = dir.length();
        const m = new THREE.Mesh(new THREE.CylinderGeometry(r, r, len, 8), mat);
        m.position.copy(a).addScaledVector(dir, 0.5);
        m.quaternion.setFromUnitVectors(Y, dir.normalize());
        return m;
      };
      for (const e of detail.rels) {
        if (!pos[e.source] || !pos[e.target]) continue;
        const A = new THREE.Vector3(...pos[e.source]), B = new THREE.Vector3(...pos[e.target]);
        const dir = B.clone().sub(A), len = dir.length();
        if (len < 2) continue;
        dir.normalize();
        const a = A.clone().addScaledVector(dir, 0.85), b = B.clone().addScaledVector(dir, -0.85); // 카드 가장자리에서 시작
        const conf = e.review_state === 'confirmed', on = view.rel === e.id;
        const solid = e.origin !== 'inferred';
        const mat = new THREE.MeshBasicMaterial({ color: on ? 0xc26401 : conf ? 0x111214 : solid ? 0x3c4043 : 0x294d77 });
        const r = conf ? 0.06 : 0.035;
        if (solid) t.group.add(cyl(a, b, r, mat));
        else {
          const L = a.distanceTo(b);
          for (let s = 0; s < L; s += 0.55) t.group.add(cyl(a.clone().addScaledVector(dir, s), a.clone().addScaledVector(dir, Math.min(L, s + 0.32)), r, mat));
        }
        const hit = cyl(a, b, 0.32, new THREE.MeshBasicMaterial({ transparent: true, opacity: 0, depthWrite: false })); // 보이는 선보다 넓은 클릭 범위
        hit.userData = { edge: e.id };
        t.group.add(hit); t.pick.push(hit);
        if (conf) t.labelNodes.push({ id: `b:${e.id}`, kind: 'badge', p: a.clone().lerp(b, 0.5).toArray(), text: '확정' });
        stats.links++;
      }
      if (t.entering) { // 들어온 직후: 가까이에서 맞춤 거리로 물러나며 상세가 펼쳐진다
        t.entering = false;
        t.tween = { from: { ...DETAIL_CAM, dist: t.fit * 0.45 }, to: { ...DETAIL_CAM, dist: t.fit }, t0: performance.now(), ms: 520 };
      }
    }
    t.stats = stats;
    (window as any).__inkwellMap = stats;
  }, [over, detail, view.cat, view.sel, view.rel, view.catLinks, webgl]);

  // 포인터: 드래그 회전 / Shift 이동 / 클릭 선택(드래그 끝은 클릭이 아님)
  const drag = useRef<{ x: number; y: number; moved: number; shift: boolean } | null>(null);
  const onDown = (e: React.PointerEvent) => { drag.current = { x: e.clientX, y: e.clientY, moved: 0, shift: e.shiftKey || e.button === 2 }; (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId); };
  const onMove = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d || three.current.tween) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    d.x = e.clientX; d.y = e.clientY; d.moved += Math.abs(dx) + Math.abs(dy);
    setView((v) => {
      const dist = v.dist ?? three.current.fit;
      if (d.shift) {
        const s = dist * 0.002;
        return { ...v, target: [v.target[0] - dx * Math.cos(v.yaw) * s, v.target[1] + dy * s, v.target[2] + dx * Math.sin(v.yaw) * s] };
      }
      return { ...v, yaw: v.yaw - dx * 0.006, pitch: Math.max(-1.2, Math.min(1.35, v.pitch + dy * 0.004)) };
    });
  };
  const onUp = (e: React.PointerEvent) => {
    const d = drag.current;
    drag.current = null;
    const t = three.current;
    if (!d || d.moved >= 6 || t.tween) return;
    const r = t.el.getBoundingClientRect();
    t.ray.setFromCamera(new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1), t.camera);
    const hit = t.ray.intersectObjects(t.pick, false)[0];
    if (!hit) return;
    const u = hit.object.userData;
    if (u.cat) enter(u.cat);
    else if (u.edge) go({ rel: u.edge, sel: null });
    else if (u.doc) go({ sel: u.doc, rel: null });
  };

  const allDocs: Json[] = detail ? [...detail.inner, ...detail.outer] : [];
  const selNode = allDocs.find((n) => n.id === view.sel);
  const review = async (action: string) => { await api.reviewRelation(view.rel!, action); rel.reload(); ov.reload(); dg.reload(); hidden.reload(); toast(action === 'confirm' ? '연결을 확정했어요 · 제안 출처는 그대로예요' : action === 'hide' ? '연결을 숨겼어요 · 같은 근거로 다시 나타나지 않아요' : '연결을 복원했어요'); };
  const r = rel.data;
  const catName = view.cat ? over?.name[view.cat] || '…' : null;
  const title = (id: string) => allDocs.find((d) => d.id === id)?.label || '';
  const why = (x: Json) => x.origin === 'user' ? '내가 직접 연결한 관계예요.'
    : x.relation_type === 'references' ? `‘${x.source.title}’ 안에 ‘${x.target.title}’를 가리키는 내용이 직접 적혀 있어요.`
    : '두 자료의 내용이 비슷해서 AI가 같은 주제로 제안한 관계예요.';
  const stat = view.cat
    ? `파일 ${detail?.inner.length ?? 0}${detail?.outer.length ? ` · 이웃 ${detail.outer.length}` : ''} · 연결 ${detail?.rels.length ?? 0} · ${detail?.truncated ? '일부만 표시' : '축약 없음'}`
    : `카테고리 ${over?.cats.length ?? 0} · 파일 0 · 연결 0${view.catLinks ? ` · 카테고리 연결 ${Object.keys(over?.links || {}).length}` : ''}`;

  return (
    <div className="wrap" style={{ maxWidth: 1320 }}>
      <nav className="row" aria-label="지도 위치" style={{ fontSize: 15, gap: 6 }}>
        <span className="muted">근거 지도</span><span className="muted">›</span>
        {view.cat ? <button className="lnk" onClick={toAll}>전체</button> : <b>전체</b>}
        {view.cat && <><span className="muted">›</span><b data-testid="crumb-cat">{catName}</b></>}
      </nav>
      <div className="row" style={{ flexWrap: 'wrap' }}>
        <button className="btn sm" onClick={toAll} disabled={!view.cat}>전체로</button>
        <button className="btn sm" onClick={back} disabled={!hist.current.length}>뒤로 · 직전 시점</button>
        <label className="chip"><input type="checkbox" checked={view.confirmedOnly} onChange={(e) => go({ confirmedOnly: e.target.checked })} /> 확정 연결만</label>
        {view.cat
          ? <label className="chip"><input type="checkbox" checked={view.oneHop} onChange={(e) => go({ oneHop: e.target.checked })} /> 1단계 이웃</label>
          : <label className="chip"><input type="checkbox" checked={view.catLinks} onChange={(e) => go({ catLinks: e.target.checked })} /> 카테고리 연결 보기</label>}
        <select className="inp" value={view.origin} onChange={(e) => go({ origin: e.target.value })} aria-label="근거 유형"><option value="">근거 유형 · 전체</option><option value="explicit">문서가 직접 지목</option><option value="inferred">의미 유사 제안</option><option value="user">내가 연결</option></select>
        <button className="btn sm" onClick={() => go({ list: !view.list })}>{view.list ? '지도로 보기' : '목록으로 보기'}</button>
        <span className="small muted" data-testid="map-stat">{stat}{fps != null && !view.list ? ` · ${fps} FPS` : ''}</span>
      </div>
      {view.cat && !view.list && <div className="small muted">실선 = 문서가 직접 지목 · 점선 = AI 유사 제안 · 굵은 선과 ‘확정’ = 내가 확정 · 분홍 카드 = 다른 주제(1단계 이웃)</div>}
      <div className="grid2" style={{ gridTemplateColumns: 'minmax(0,2.4fr) minmax(0,1fr)' }}>
        <div>
          {webgl && (
            <div id="mapStage" ref={mount} data-mode={view.cat ? 'detail' : 'overview'} style={{ display: view.list ? 'none' : undefined, height: 'min(680px,72vh)', cursor: 'grab' }}
              onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onContextMenu={(e) => e.preventDefault()} aria-label="3D 근거 지도 — 드래그 회전, 휠 확대, Shift+드래그 이동">
              {labels.map((l) => l.kind === 'cat' ? (
                <button key={l.id} className="mapCat" data-cat={l.id} style={{ left: l.x, top: l.y, opacity: l.a }} onPointerDown={(e) => e.stopPropagation()} onClick={() => enter(l.id)}>
                  <b>{l.text}</b><span>{l.sub}</span>
                </button>
              ) : l.kind === 'card' ? (
                <div key={l.id} className="mapCard" style={{ left: l.x, top: l.y }}>
                  <span className="fmt">{l.fmt}</span>
                  <button className={`nm${l.on ? ' on' : ''}`} data-doc={l.id} onPointerDown={(e) => e.stopPropagation()} onClick={() => go({ sel: l.id, rel: null })}>
                    <b>{l.text}</b>{l.sub && <span className={l.ext ? 'ext' : ''}>{l.sub}</span>}
                  </button>
                </div>
              ) : <div key={l.id} className="mapBadge" style={{ left: l.x, top: l.y }}>{l.text}</div>)}
            </div>
          )}
          {(!webgl || view.list) && (
            <div className="card col small" data-testid="map-list">
              {!webgl && <div className="muted">이 브라우저에서 WebGL을 쓸 수 없어 목록으로 보여드려요. 같은 자료와 근거를 열 수 있어요.</div>}
              {!view.cat ? <>
                <div className="sec">카테고리 {over?.cats.length ?? 0}개</div>
                {over?.cats.map((c) => <button key={c.id} className="lnk" style={{ textAlign: 'left' }} onClick={() => enter(c.id)}>{c.label} · 자료 {c.count}개</button>)}
                {view.catLinks && Object.entries(over?.links || {}).map(([k, n]) => { const [a, b] = k.split('|'); return <div key={k}>카테고리 연결 · {over!.name[a]} — {over!.name[b]} ({n})</div>; })}
              </> : <>
                <div className="sec">{catName} · 파일 {detail?.inner.length ?? 0}개</div>
                {detail?.inner.map((d) => <button key={d.id} className="lnk" style={{ textAlign: 'left' }} onClick={() => go({ sel: d.id, rel: null })}>{fmtLabel(d.format)} · {d.label}{detail.sub(d, false) ? ` · ${detail.sub(d, false)}` : ''}</button>)}
                {detail?.outer.map((d) => <button key={d.id} className="lnk" style={{ textAlign: 'left' }} onClick={() => go({ sel: d.id, rel: null })}>{fmtLabel(d.format)} · {d.label} · {detail.sub(d, true)}</button>)}
                {detail?.rels.map((e) => <button key={e.id} className="lnk" style={{ textAlign: 'left' }} onClick={() => go({ rel: e.id, sel: null })}>연결 · {title(e.source)} — {title(e.target)} ({e.origin === 'explicit' ? '직접 지목' : e.origin === 'user' ? '내가 연결' : '의미 유사'} · {e.review_state === 'confirmed' ? '확정' : '제안'})</button>)}
              </>}
            </div>
          )}
        </div>
        <div className="col">
          {r && (
            <div className="card col" data-testid="rel-detail">
              <div className="row" style={{ justifyContent: 'space-between' }}><span className="sec">연결 상세</span><span className="chip">{r.review_state === 'confirmed' ? '확정' : r.review_state === 'hidden' ? '숨김' : '제안'}</span></div>
              <div className="small"><b>왜 연결됐나요</b><br />{why(r)} <span className="muted">({r.origin === 'explicit' ? '문서가 직접 지목 · 실선' : r.origin === 'user' ? '내가 연결 · 실선' : '의미 유사 제안 · 점선'})</span></div>
              {[{ side: r.source, ev: r.source_evidence }, { side: r.target, ev: r.target_evidence }].map(({ side, ev }) => (
                <div key={side.document_id + (ev?.segment_id || '')} className="col" style={{ gap: 4, borderTop: '1px solid var(--rule2)', paddingTop: 8 }}>
                  <b className="small">{side.title}</b>
                  {ev?.quote && <span className="ev small">{ev.quote}</span>}
                  <div className="row small">{ev && <Loc ev={ev} title={side.title} />}
                    <button className="btn sm" onClick={() => openOriginal(ev?.version_id || side.version_id, ev ? { ...ev.locator, segment_id: ev.segment_id, quote: ev.quote } : undefined, side.title)}>원문 열기</button>
                  </div>
                </div>
              ))}
              <div className="row">
                {r.review_state !== 'confirmed' && <button className="btn sm pri" onClick={() => review('confirm')}>확정</button>}
                {r.review_state !== 'hidden' ? <button className="btn sm" onClick={() => review('hide')}>숨기기</button> : <button className="btn sm" onClick={() => review('restore')}>복원</button>}
              </div>
            </div>
          )}
          {selNode && !r && (
            <div className="card col" data-testid="doc-detail">
              <div className="small muted">{fmtLabel(selNode.format)}{detail?.outer.includes(selNode) ? ` · ${detail.sub(selNode, true)}` : ''}</div>
              <div className="sec">{selNode.label}</div>
              <div className="row"><button className="btn sm pri" onClick={() => push({ t: 'detail', documentId: selNode.document_id, versionId: selNode.version_id })}>자료 상세</button><button className="btn sm" onClick={() => openOriginal(selNode.version_id, undefined, selNode.label)}>원문</button></div>
            </div>
          )}
          {!r && !selNode && <div className="card small muted">{view.cat ? '파일 카드를 누르면 자료를, 선을 누르면 왜 연결됐는지와 양쪽 근거를 보여드려요.' : '카테고리를 누르면 그 안의 파일과 연결로 들어가요.'}</div>}
          {hidden.data?.edges?.filter((e: Json) => e.review_state === 'hidden').length > 0 && (
            <details className="card"><summary>숨긴 연결 관리</summary>
              {hidden.data.edges.filter((e: Json) => e.review_state === 'hidden').map((e: Json) => <div key={e.id} className="row small"><span>{e.id.slice(-6)}</span><button className="lnk small" onClick={async () => { await api.reviewRelation(e.id, 'restore'); hidden.reload(); ov.reload(); dg.reload(); }}>복원</button></div>)}
            </details>
          )}
        </div>
      </div>
    </div>
  );
}
