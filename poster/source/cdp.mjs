// Minimal Chrome DevTools Protocol driver (no deps). Usage:
// node cdp.mjs shot <url> <out.png> <w> <h> <scale> [tokenfile] [fullPage]
// node cdp.mjs poster <file.html> <out.png> <out.pdf>
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
const CHROME = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const [mode, ...args] = process.argv.slice(2);
const port = 9333 + Math.floor(Math.random() * 500);
const prof = fs.mkdtempSync(path.join(os.tmpdir(), 'cdp-'));
const proc = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${prof}`, '--hide-scrollbars', '--force-color-profile=srgb', '--no-first-run', 'about:blank'], { stdio: 'ignore' });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let wsUrl;
for (let i = 0; i < 60 && !wsUrl; i++) { try { const l = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json(); wsUrl = l.find((t) => t.type === 'page')?.webSocketDebuggerUrl; } catch {} await sleep(250); }
const ws = new WebSocket(wsUrl); await new Promise((r) => ws.addEventListener('open', r));
let id = 0; const pending = new Map();
ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); } });
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params })); });
const evalJs = async (expr) => (await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true })).result.value;
await send('Page.enable'); await send('Runtime.enable');
try {
  if (mode === 'shot') {
    const [url, out, w, h, scale, tokFile, full] = args;
    await send('Emulation.setDeviceMetricsOverride', { width: +w, height: +h, deviceScaleFactor: +scale, mobile: false });
    if (tokFile) {
      const tok = fs.readFileSync(tokFile, 'utf8').trim();
      const origin = new URL(url).origin;
      await send('Page.navigate', { url: origin + '/login' }); await sleep(2500);
      const sess = await (await fetch('http://localhost:8000/candidate/me', { headers: { Authorization: `Bearer ${tok}` } })).json();
      await evalJs(`localStorage.setItem('mockai_candidate_token', ${JSON.stringify(tok)}); localStorage.setItem('mockai_candidate_session', ${JSON.stringify(JSON.stringify(sess))}); true`);
    }
    await send('Page.navigate', { url }); await sleep(7000);
    await evalJs(`document.querySelectorAll('*').forEach(e=>{e.style.animation='none';e.style.transition='none'}); true`);
    await sleep(800);
    const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: !!full });
    fs.writeFileSync(out, Buffer.from(r.data, 'base64'));
  } else if (mode === 'poster') {
    const [html, outPng, outPdf, pngScale] = args;
    // Poster is laid out at 96 CSS px per inch: 24in x 60in = 2304 x 5760 CSS px.
    const W = 2304, H = +(process.env.PH || 5760), s = +(pngScale || 1.5625); // 1.5625 => 3600 x 9000 px = 150 DPI
    await send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: s, mobile: false });
    await send('Page.navigate', { url: 'file:///' + path.resolve(html).replace(/\\/g, '/') });
    await sleep(2000); await evalJs('document.fonts.ready.then(()=>true)'); await sleep(1500); console.log('contentBottom', await evalJs('document.querySelector(' + JSON.stringify(process.env.PM || '.team') + ').getBoundingClientRect().bottom'), 'fonts', await evalJs('[...document.fonts].filter(f=>f.status==="loaded").map(f=>f.family+f.weight).join(",")'));
    if (outPng && outPng !== '-') { const r = await send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: W, height: H, scale: 1 } }); fs.writeFileSync(outPng, Buffer.from(r.data, 'base64')); }
    if (outPdf && outPdf !== '-') { const r = await send('Page.printToPDF', { paperWidth: 24, paperHeight: 60, marginTop: 0, marginBottom: 0, marginLeft: 0, marginRight: 0, printBackground: true, preferCSSPageSize: true }); fs.writeFileSync(outPdf, Buffer.from(r.data, 'base64')); }
  }
  console.log('ok');
} catch (e) { console.error(e); process.exitCode = 1; }
finally { ws.close(); proc.kill(); }
