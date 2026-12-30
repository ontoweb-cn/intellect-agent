import fs from 'node:fs';
const BASE = 'http://127.0.0.1:9128/';
const OUT = '/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/webui-session-pagination';
fs.mkdirSync(OUT, { recursive: true });
const targets = await (await fetch('http://127.0.0.1:9225/json/list')).json();
const page = targets.find(t => t.type === 'page');
if (!page) throw new Error('no page target');
const ws = new WebSocket(page.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(); const listeners = new Map();
ws.addEventListener('message', ev => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) { const {resolve,reject}=pending.get(m.id); pending.delete(m.id); m.error ? reject(new Error(JSON.stringify(m.error))) : resolve(m.result); return; }
  if (m.method) for (const fn of (listeners.get(m.method)||[])) fn(m.params);
});
await new Promise((res, rej) => { ws.addEventListener('open', res, {once:true}); ws.addEventListener('error', rej, {once:true}); });
const send = (method, params={}) => new Promise((resolve,reject) => { const id=++nextId; pending.set(id,{resolve,reject}); ws.send(JSON.stringify({id,method,params})); });
const on = (method, fn) => { if(!listeners.has(method)) listeners.set(method, []); listeners.get(method).push(fn); };
const sleep = ms => new Promise(r=>setTimeout(r,ms));
async function ev(expr) { const r = await send('Runtime.evaluate', {expression: expr, awaitPromise: true, returnByValue: true}); if (r.exceptionDetails) throw new Error('eval failed: '+JSON.stringify(r.exceptionDetails)); return r.result.value; }
async function waitFor(expr, timeout=12000) { const start=Date.now(); while (Date.now()-start < timeout) { if (await ev(expr)) return; await sleep(150); } throw new Error('timeout waiting for '+expr); }
async function shot(name) { const r = await send('Page.captureScreenshot', {format:'png', fromSurface:true}); fs.writeFileSync(`${OUT}/${name}.png`, Buffer.from(r.data, 'base64')); }
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
await send('Network.setCacheDisabled', {cacheDisabled:true}); await send('Network.clearBrowserCache');
// Isolated fixture profile only: clear saved active session, force zh locale for a full localized reload.
await ev("(()=>{localStorage.removeItem('intellect-webui-session'); localStorage.setItem('intellect-lang','zh'); return true;})()");
await send('Page.navigate', {url: BASE});
await waitFor("document.readyState==='complete' && document.querySelectorAll('#sessionList .session-item').length===50 && (document.getElementById('sessionLoadMoreBtn')||{}).textContent==='Load more'", 15000);
await sleep(500);
await ev("(async()=>{ setLocale('zh'); if(typeof applyLocaleToDOM==='function') applyLocaleToDOM(); await renderSessionList(); return true; })()");
await waitFor("document.querySelectorAll('#sessionList .session-item').length===50 && (document.getElementById('sessionLoadMoreBtn')||{}).textContent==='加载更多'", 10000);
await sleep(300);
await ev("(()=>{const b=document.getElementById('sessionLoadMoreBtn'); if(b) b.scrollIntoView({block:'center'}); return true;})()");
await sleep(300);
const localized = await ev("({locale:_locale._lang, more:document.getElementById('sessionLoadMoreBtn').textContent, pageTitle:document.querySelector('.app-titlebar')?document.querySelector('.app-titlebar').textContent.slice(0,60):'', items:document.querySelectorAll('#sessionList .session-item').length})");
await shot('04-zh-loading');
const paused = [];
let failMode = true;
on('Fetch.requestPaused', p => {
  if (failMode && p.request.url.includes('cursor=')) { paused.push(p); return; }
  send('Fetch.continueRequest', {requestId:p.requestId}).catch(()=>{});
});
await send('Fetch.enable', {patterns:[{urlPattern:'*api/sessions*', requestStage:'Request'}]});
await ev("document.getElementById('sessionLoadMoreBtn').click(); true");
let t0=Date.now(); while(paused.length<1 && Date.now()-t0<8000) await sleep(80);
if(!paused.length) throw new Error('no paused load-more request');
await waitFor("(function(){const b=document.getElementById('sessionLoadMoreBtn'); return b && b.disabled && b.textContent==='加载中…';})()", 6000);
await ev("(()=>{const b=document.getElementById('sessionLoadMoreBtn'); if(b) b.scrollIntoView({block:'center'}); return true;})()");
await sleep(200);
await shot('04-zh-loading');
const loading = await ev("({text:document.getElementById('sessionLoadMoreBtn').textContent, disabled:document.getElementById('sessionLoadMoreBtn').disabled})");
for(let attempt=1; attempt<=3; attempt++){
  const st=Date.now(); while(paused.length<attempt && Date.now()-st<8000) await sleep(80);
  if(paused.length<attempt) throw new Error('retry '+attempt+' not paused');
  await send('Fetch.failRequest', {requestId: paused[attempt-1].requestId, errorReason:'Failed'});
}
await waitFor("(function(){const el=document.getElementById('toast'); return el && el.classList.contains('show') && (el.dataset.toastMessage||'').includes('加载更多会话失败');})()", 8000);
failMode=false;
await send('Fetch.disable');
await ev("(()=>{const b=document.getElementById('sessionLoadMoreBtn'); if(b) b.scrollIntoView({block:'center'}); return true;})()");
await sleep(200);
await shot('05-zh-failure-toast');
const failure = await ev("({toast:document.getElementById('toast').dataset.toastMessage, items:document.querySelectorAll('#sessionList .session-item').length, button:document.getElementById('sessionLoadMoreBtn').textContent, disabled:document.getElementById('sessionLoadMoreBtn').disabled, hasMore:_sessionListHasMore, hasCursor:!!_sessionListNextCursor})");
await ev("document.getElementById('sessionLoadMoreBtn').click(); true");
await waitFor("document.querySelectorAll('#sessionList .session-item').length===55 && !document.getElementById('sessionLoadMoreBtn')", 10000);
await ev("(()=>{const el=document.querySelector('#sessionList .session-item[data-sid=\"e2e000000054\"]'); if(el&&el.scrollIntoView) el.scrollIntoView({block:'end'}); return true;})()");
await sleep(300);
await shot('02-after-load-more');
const afterMore = await ev("({items:document.querySelectorAll('#sessionList .session-item').length, unique:new Set([...document.querySelectorAll('#sessionList .session-item')].map(e=>e.dataset.sid)).size, hasMore:_sessionListHasMore, loadedLimit:_sessionListLoadedLimit, locale:_locale._lang})");
console.log(JSON.stringify({localized, loading, failure, afterMore, failedAttempts: paused.length}, null, 2));
ws.close();
