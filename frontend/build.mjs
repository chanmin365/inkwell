// 프런트 번들: esbuild 하나로 TSX → dist/assets/app.js, CSS → app.css. three.min.js는 vendor로 복사(배포 이미지에 포함).
const { build } = await import(process.env.ESBUILD_PATH || 'esbuild');
import { cpSync, mkdirSync, copyFileSync } from 'node:fs';
mkdirSync('dist/assets/vendor', { recursive: true });
await build({
  entryPoints: { app: 'src/app/main.tsx' },
  bundle: true, minify: true, sourcemap: false, format: 'iife', target: ['es2020'],
  outdir: 'dist/assets', loader: { '.tsx': 'tsx', '.ts': 'ts' }, jsx: 'automatic',
  define: { 'process.env.NODE_ENV': '"production"' }, logLevel: 'info',
  nodePaths: [process.env.NODE_PATH || ''].filter(Boolean),
});
copyFileSync('index.html', 'dist/index.html');
cpSync('public/vendor', 'dist/assets/vendor', { recursive: true });
