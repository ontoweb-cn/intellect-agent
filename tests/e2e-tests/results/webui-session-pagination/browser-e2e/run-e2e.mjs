import fs from 'node:fs';
const BASE = 'http://127.0.0.1:9128/';
const OUT = '/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/webui-session-pagination';
fs.mkdirSync(OUT, { recursive: true });
const targets = await (await fetch('http://127.0.0.1:9225/json/list')).json();
const page = targets.find(t => t.type === 'page');
if (!page) throw new Error('no page target');
const ws = new WebSocket(page.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map();
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const {resolve,reject}=pending.get(m.id); pending.delete(m.id); m.error ? reject(new Error(JSON.stringify(m.error))) : resolve(m.result); } });
await new Promise((res, rej) => { ws.addEventListener('open', res, {once:true}); ws.addEventListener('error', rej, {once:true}); });
const send = (method, params={}) => new Promise((resolve,reject) => { const id=++nextId; pending.set(id,{resolve,reject}); ws.send(JSON.stringify({id,method,params})); });
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable'); await send('Network.setCacheDisabled', {cacheDisabled:true}); await send('Network.clearBrowserCache');
async function ev(expr) {
  const r = await send('Runtime.evaluate', {expression: expr, awaitPromise: true, returnByValue: true});
  if (r.exceptionDetails) throw new Error('eval failed: '+JSON.stringify(r.exceptionDetails));
  return r.result.value;
}
async function waitFor(expr, timeout=10000) {
  const start=Date.now();
  while (Date.now()-start < timeout) { if (await ev(expr)) return; await new Promise(r=>setTimeout(r,200)); }
  throw new Error('timeout waiting for '+expr);
}
async function shot(name) {
  const r = await send('Page.captureScreenshot', {format:'png', fromSurface:true});
  fs.writeFileSync(`${OUT}/${name}.png`, Buffer.from(r.data, 'base64'));
}
await send('Page.navigate', {url: BASE});
await waitFor("document.readyState==='complete' && document.querySelectorAll('#sessionList .session-item').length>0", 15000);
const stateExpr = `(() => ({
  items: document.querySelectorAll('#sessionList .session-item').length,
  more: !!document.getElementById('sessionLoadMoreBtn'),
  moreText: (document.getElementById('sessionLoadMoreBtn')||{}).textContent || null,
  moreDisabled: !!(document.getElementById('sessionLoadMoreBtn')||{}).disabled,
  hasMore: (typeof _sessionListHasMore!=='undefined') ? _sessionListHasMore : null,
  loadedLimit: (typeof _sessionListLoadedLimit!=='undefined') ? _sessionListLoadedLimit : null,
  counts: (typeof _sessionListCounts!=='undefined') ? _sessionListCounts : null,
  total: (typeof _sessionListTotal!=='undefined') ? _sessionListTotal : null,
  search: (document.getElementById('sessionSearch')||{}).value || '',
  titles: Array.from(document.querySelectorAll('#sessionList .session-item')).slice(0,3).map(el=>el.textContent.trim().slice(0,40)),
  itemData: Array.from(document.querySelectorAll('#sessionList .session-item')).slice(0,2).map(el=>el.getAttribute('data-session-id')||el.getAttribute('data-sid')||null)
}))()`;
const initial = await ev(stateExpr);
await shot('01-initial-page');
// Load more (real click through the page's DOM handler)
await ev("document.getElementById('sessionLoadMoreBtn').click(); true");
await waitFor("document.querySelectorAll('#sessionList .session-item').length>50", 10000);
await waitFor("!document.getElementById('sessionLoadMoreBtn')", 10000);
const afterMore = await ev(stateExpr);
await shot('02-after-load-more');
// Simulate a poll/SSE refresh: call the same render function the refresh paths use.
await ev("(async()=>{ if(typeof renderSessionList==='function') await renderSessionList(); return true; })()");
await waitFor("document.querySelectorAll('#sessionList .session-item').length>=55", 10000);
const afterRefresh = await ev(stateExpr);
// Search: type a title query through the real input, wait for debounced refresh.
await ev("(()=>{const el=document.getElementById('sessionSearch'); el.value='E2E Session 0'; el.dispatchEvent(new Event('input',{bubbles:true})); return true;})()");
await waitFor("document.querySelectorAll('#sessionList .session-item').length>0 && document.querySelectorAll('#sessionList .session-item').length<20", 10000);
await new Promise(r=>setTimeout(r,800));
const searchState = await ev(stateExpr);
await shot('03-search-filter');
// Clear search and wait for paged default to return.
await ev("(()=>{const el=document.getElementById('sessionSearch'); el.value=''; el.dispatchEvent(new Event('input',{bubbles:true})); return true;})()");
await waitFor("document.querySelectorAll('#sessionList .session-item').length===50", 10000);
await new Promise(r=>setTimeout(r,500));
const cleared = await ev(stateExpr);
console.log(JSON.stringify({initial, afterMore, afterRefresh, searchState, cleared, screenshots: [1,2,3].map(n=>`${OUT}/0${n}-${['initial-page','after-load-more','search-filter'][n-1]}.png`)}, null, 2));
ws.close();
