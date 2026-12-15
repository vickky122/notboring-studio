#!/usr/bin/env node
// Render a frame range of a 3D kit to PNGs.
// node studio/render/three_runner.mjs <kitDir> <shots.json> <outDir> --from N --to M [--fps 30] [--width 720 --height 1280]
// One headless Chromium page. Global frame f -> time f/fps -> the shot containing it (shots[].start/seconds);
// setup(shot) when the shot changes, renderAt(local t), canvas screenshot -> outDir/%05d.png (global frame number).
// Also writes outDir/manifest_<from>_<to>.json (frame -> shot map) for sheet.py.
import { chromium } from 'playwright';
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';

function parseArgs(argv) {
  const pos = [], opt = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) { const k = a.slice(2); const v = argv[i + 1]; if (v === undefined || v.startsWith('--')) opt[k] = true; else { opt[k] = v; i++; } }
    else pos.push(a);
  }
  return { pos, opt };
}
const { pos, opt } = parseArgs(process.argv.slice(2));
if (pos.length < 3) {
  console.error('usage: three_runner.mjs <kitDir> <shots.json> <outDir> --from N --to M [--fps 30] [--width 720 --height 1280] [--tier draft|standard|hero] [--guides]');
  process.exit(2);
}
const [kitDirArg, shotsPath, outDir] = pos;
const kitDir = path.resolve(kitDirArg);
const spec = JSON.parse(fs.readFileSync(shotsPath, 'utf8'));
const shots = [...spec.shots].sort((a, b) => a.start - b.start);

// resolution + fps: explicit flags > --tier / film tier (studio/tiers.json) > 720x1280 @ 30
let tiers = {};
try { tiers = JSON.parse(fs.readFileSync(new URL('../tiers.json', import.meta.url), 'utf8')); } catch {}
const tierName = opt.tier || spec.film?.tier;
const tier = tiers[tierName] || {};
const width = parseInt(opt.width || tier.resolution?.[0] || 720, 10);
const height = parseInt(opt.height || tier.resolution?.[1] || 1280, 10);
const fps = parseFloat(opt.fps || tier.fps || 30);
const total = Math.round(Math.max(...shots.map(s => s.start + s.seconds)) * fps);
const from = parseInt(opt.from ?? 0, 10);
const to = Math.min(parseInt(opt.to ?? total - 1, 10), total - 1);
if (!(to >= from)) { console.error(`empty range ${from}..${to} (film has ${total} frames at ${fps} fps)`); process.exit(2); }
fs.mkdirSync(outDir, { recursive: true });

function shotAt(g) {
  let s = shots[0];
  for (const sh of shots) { if (sh.start <= g + 1e-9) s = sh; else break; }
  return s;
}

// static server rooted at the kits/ folder, so a kit's ../_template/vendor import map resolves
const root = path.dirname(kitDir);
const MIME = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.json': 'application/json', '.png': 'image/png', '.jpg': 'image/jpeg', '.glb': 'model/gltf-binary', '.hdr': 'application/octet-stream', '.css': 'text/css' };
const server = http.createServer((req, res) => {
  const p = path.normalize(path.join(root, decodeURIComponent(new URL(req.url, 'http://x').pathname)));
  // an optional fetched asset that is not on disk (fresh clone, offline): 204, not 404, because Chrome logs every
  // 4xx as a console error and the runner fails on those; kits/_template/assets.js reads 204 as "use the fallback"
  const optional = p.startsWith(path.join(root, '_assets') + path.sep);
  if (!p.startsWith(root) || !fs.existsSync(p) || fs.statSync(p).isDirectory()) { res.writeHead(optional ? 204 : 404); res.end(); return; }
  res.writeHead(200, { 'Content-Type': MIME[path.extname(p)] || 'application/octet-stream' });
  fs.createReadStream(p).pipe(res);
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const port = server.address().port;

const browser = await chromium.launch({
  args: ['--use-angle=metal', '--enable-gpu', '--ignore-gpu-blocklist', '--enable-webgl', '--disable-background-timer-throttling'],
});
let code = 0;
try {
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 1 });
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  const url = `http://127.0.0.1:${port}/${path.basename(kitDir)}/scene.html?w=${width}&h=${height}${opt.guides ? '&guides=1' : ''}`;
  await page.goto(url);
  try {
    await page.waitForFunction(() => window.ready, null, { timeout: 30000 });
    // window.ready is a Promise: wait for it to settle, with its own timeout (a hung kit must not hang the runner)
    await page.evaluate(() => Promise.race([window.ready,
      new Promise((_, rej) => setTimeout(() => rej(new Error('window.ready did not resolve in 30 s')), 30000))]));
  } catch (e) {
    throw new Error(`kit never became ready (${e.message.split('\n')[0]}); page errors: ${errors.length ? errors.join(' | ') : '(none collected)'}`);
  }
  if (errors.length) throw new Error('kit errors: ' + errors.join(' | '));
  const gl = await page.evaluate(() => {
    const c = document.querySelector('canvas').getContext('webgl2');
    const ext = c.getExtension('WEBGL_debug_renderer_info');
    return ext ? c.getParameter(ext.UNMASKED_RENDERER_WEBGL) : c.getParameter(c.RENDERER);
  });
  console.log(`kit ${path.basename(kitDir)} ready (${gl}); frames ${from}..${to} at ${width}x${height} ${fps} fps`);

  const cdp = await page.context().newCDPSession(page);
  const manifest = { fps, width, height, from, to, frames: {} };
  let cur = null;
  const t0 = Date.now();
  const writes = [];
  for (let f = from; f <= to; f++) {
    const g = f / fps;
    const shot = shotAt(g);
    if (shot !== cur) {
      await page.evaluate(([s, w, h]) => window.setup(s, { width: w, height: h }), [shot, width, height]);
      if (errors.length) throw new Error(`kit errors in setup(shot ${shot.id}): ` + errors.join(' | '));
      cur = shot;
    }
    const t = Math.min(Math.max(g - shot.start, 0), shot.seconds);
    await page.evaluate(tt => window.renderAt(tt), t);
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width, height, scale: 1 }, optimizeForSpeed: true });
    writes.push(fs.promises.writeFile(path.join(outDir, String(f).padStart(5, '0') + '.png'), Buffer.from(data, 'base64')));
    manifest.frames[f] = { shot: shot.id, camera: shot.camera, t: +t.toFixed(4) };
    if (writes.length > 16) await Promise.all(writes.splice(0));
  }
  await Promise.all(writes);
  if (errors.length) throw new Error('kit errors during render: ' + errors.join(' | '));
  const secs = (Date.now() - t0) / 1000, n = to - from + 1;
  fs.writeFileSync(path.join(outDir, `manifest_${from}_${to}.json`), JSON.stringify(manifest));
  console.log(`rendered ${n} frames in ${secs.toFixed(1)} s = ${(n / secs).toFixed(2)} frames/sec (${width}x${height})`);
} catch (e) {
  console.error('three_runner failed:', e.message || e); code = 1;
} finally {
  await browser.close(); server.close();
}
process.exit(code);
