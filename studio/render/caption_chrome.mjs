// Caption PNGs through headless Chrome, for scripts Pillow cannot shape (Devanagari: Pillow here has
// no raqm, and NotoSans-Bold has no Devanagari glyphs). One Chromium launch for the whole batch (T-045).
// usage: node studio/render/caption_chrome.mjs job.json
// job.json = {width, band_h, base_size, stroke, items: [{text, out}]}
// Each PNG is width x band_h, transparent, the caption centred in one line, white with a black outline
// and a soft shadow, font shrunk from base_size until it fits 88 % of the width and 92 % of the band.
import { chromium } from 'playwright';
import fs from 'node:fs';

const job = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const { width, band_h, base_size, stroke } = job;
const FONT = '"Kohinoor Devanagari", "Mukta", "Devanagari Sangam MN", "Noto Sans Devanagari", sans-serif';

const html = `<!doctype html><html><head><meta charset="utf-8"><style>
html, body { margin: 0; padding: 0; background: transparent; width: ${width}px; height: ${band_h}px; overflow: hidden; }
#box { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; }
#t { font-family: ${FONT}; font-weight: 700; color: #fff; white-space: nowrap; line-height: 1.25;
     -webkit-text-stroke: ${stroke * 2}px #000; paint-order: stroke fill;
     text-shadow: ${Math.max(1, Math.round(stroke / 2))}px ${Math.max(1, Math.round(stroke / 2))}px 0 rgba(0,0,0,0.43); }
</style></head><body><div id="box"><span id="t"></span></div></body></html>`;

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width, height: band_h }, deviceScaleFactor: 1 });
  await page.setContent(html);
  for (const it of job.items) {
    await page.evaluate(async ({ text, base, maxW, maxH }) => {
      const t = document.getElementById('t');
      t.textContent = text;
      let size = base;
      t.style.fontSize = size + 'px';
      await document.fonts.ready;
      while (size > 8) {
        const r = t.getBoundingClientRect();
        if (r.width <= maxW && r.height <= maxH) break;
        size -= 1;
        t.style.fontSize = size + 'px';
      }
    }, { text: it.text, base: base_size, maxW: 0.88 * width, maxH: 0.92 * band_h * 1.25 });
    await page.screenshot({ path: it.out, omitBackground: true, clip: { x: 0, y: 0, width, height: band_h } });
  }
} finally {
  await browser.close();
}
