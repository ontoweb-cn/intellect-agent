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
async function ev(expr) {
  const r = await send('Runtime.evaluate', {expression: expr, awaitPromise: true, returnByValue: true});
  if (r.exceptionDetails) throw new Error('eval failed: '+JSON.stringify(r.exceptionDetails));
  return r.result.value;
}
async function waitFor(expr, timeout=12000) {
  const start=Date.now();
  while (Date.now()-start < timeout) { if (await ev(expr)) return; await sleep(150); }
  throw new Error('timeout waiting for '+expr);
}
async function shot(name) {
  const r = await send('Page.captureScreenshot', {format:'png', fromSurface:true});
  fs.writeFileSync(`${OUT}/${name}.png`, Buffer.from(r.data, 'base64'));
}
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
await send('Network.setCacheDisabled', {cacheDisabled:true}); await send('Network.clearBrowserCache');

const apiReqs = [];
on('Network.requestWillBeSent', p => {
  if (p.request.url.includes('/api/sessions?')) apiReqs.push(p.request.url);
});
const stateExpr = `(() => ({
  items: document.querySelectorAll('#sessionList .session-item').length,
  uniqueIds: new Set(Array.from(document.querySelectorAll('#sessionList .session-item')).map(el=>el.dataset.sid)).size,
  more: !!document.getElementById('sessionLoadMoreBtn'),
  moreText: (document.getElementById('sessionLoadMoreBtn')||{}).textContent || null,
  moreDisabled: !!(document.getElementById('sessionLoadMoreBtn')||{}).disabled,
  hasMore: (typeof _sessionListHasMore!=='undefined') ? _sessionListHasMore : null,
  loadedLimit: (typeof _sessionListLoadedLimit!=='undefined') ? _sessionListLoadedLimit : null,
  hasCursor: (typeof _sessionListNextCursor!=='undefined') ? !!_sessionListNextCursor : null,
  counts: (typeof _sessionListCounts!=='undefined') ? _sessionListCounts : null,
  total: (typeof _sessionListTotal!=='undefined') ? _sessionListTotal : null,
  search: (document.getElementById('sessionSearch')||{}).value || '',
  activeSid: (typeof _activeSessionIdForSidebar==='function') ? _activeSessionIdForSidebar() : null,
  activeRow: !!document.querySelector('#sessionList .session-item.active'),
  focusRow: !!document.querySelector('#sessionList .session-item[data-sid="e2e000000054"]'),
  projectChips: Array.from(document.querySelectorAll('.project-chip')).map(c=>c.textContent.trim()),
  locale: (typeof _locale!=='undefined' && _locale) ? _locale._lang : null,
  toast: (()=>{const el=document.getElementById('toast'); return el ? {show:el.classList.contains('show'), message:el.dataset.toastMessage||''} : null;})()
}))()`;

async function freshLoad() {
  await send('Page.navigate', {url: BASE});
  await waitFor("document.readyState==='complete' && document.querySelectorAll('#sessionList .session-item').length===50", 15000);
  await sleep(400);
}

// 1. Initial page
await freshLoad();
const initial = await ev(stateExpr);
const initialReqs = [...apiReqs];
apiReqs.length = 0;
await shot('01-initial-page');

// 2. Chinese locale
await ev("setLocale('zh'); true");
const zhStrings = await ev("({more:t('session_load_more'), loading:t('session_load_more_loading'), failed:t('session_load_more_failed','boom')})");
await ev("(async()=>{ await renderSessionList(); return true; })()");
await waitFor("document.querySelectorAll('#sessionList .session-item').length===50 && (document.getElementById('sessionLoadMoreBtn')||{}).textContent==='加载更多'", 10000);
const zhInitial = await ev(stateExpr);

// 3. Loading state + failure + retry via CDP Fetch interception
const pausedLoadMore = [];
let failMode = false;
on('Fetch.requestPaused', p => {
  if (failMode && p.request.url.includes('cursor=')) { pausedLoadMore.push(p); return; }
  send('Fetch.continueRequest', {requestId:p.requestId}).catch(()=>{});
});
await send('Fetch.enable', {patterns:[{urlPattern:'*api/sessions*', requestStage:'Request'}]});
failMode = true;
apiReqs.length = 0;
await ev("document.getElementById('sessionLoadMoreBtn').click(); true");
const t0 = Date.now();
while (pausedLoadMore.length === 0 && Date.now()-t0 < 8000) await sleep(100);
if (pausedLoadMore.length === 0) throw new Error('load-more request was not intercepted');
const failedUrl = pausedLoadMore[0].request.url;
await waitFor("(function(){const b=document.getElementById('sessionLoadMoreBtn'); return b && b.disabled && b.textContent==='加载中…';})()", 6000);
const loadingState = await ev(stateExpr);
await shot('04-zh-loading');
// api() retries network errors up to 2 times (3 attempts total); fail all of them
// so the load-more failure toast is actually exercised.
for (let attempt = 1; attempt <= 3; attempt++) {
  const startWait = Date.now();
  while (pausedLoadMore.length < attempt && Date.now()-startWait < 8000) await sleep(80);
  if (pausedLoadMore.length < attempt) throw new Error('retry attempt ' + attempt + ' was not intercepted');
  await send('Fetch.failRequest', {requestId: pausedLoadMore[attempt-1].requestId, errorReason:'Failed'});
}
const failedUrlCount = pausedLoadMore.length;
failMode = false;
await send('Fetch.disable');
await waitFor("(function(){const el=document.getElementById('toast'); return el && el.classList.contains('show') && (el.dataset.toastMessage||'').includes('加载更多会话失败');})()", 8000);
const failureState = await ev(stateExpr);
await shot('05-zh-failure-toast');
// Retry after failure
apiReqs.length = 0;
await ev("document.getElementById('sessionLoadMoreBtn').click(); true");
await waitFor("document.querySelectorAll('#sessionList .session-item').length===55 && !document.getElementById('sessionLoadMoreBtn')", 10000);
const afterRetry = await ev(stateExpr);
const retryReqs = [...apiReqs];
apiReqs.length = 0;
await shot('02-after-load-more');

// 4. SSE refresh path and gateway poll path must keep loaded pages
await ev("refreshSessionList('event')");
await sleep(300);
await waitFor("document.querySelectorAll('#sessionList .session-item').length===55", 8000);
const afterSseRefresh = await ev(stateExpr);
const sseReqs = [...apiReqs]; apiReqs.length = 0;
await ev("renderSessionList({deferWhileInteracting:true})");
await sleep(300);
await waitFor("document.querySelectorAll('#sessionList .session-item').length===55", 8000);
const afterPoll = await ev(stateExpr);
const pollReqs = [...apiReqs]; apiReqs.length = 0;

// 5. Project filter (Unassigned) resets pagination and refetches first page
await ev("(()=>{const c=Array.from(document.querySelectorAll('.project-chip')).find(x=>x.classList.contains('no-project')); if(!c) throw new Error('no unassigned chip'); c.click(); return true;})()");
await waitFor("(function(){return (typeof _activeProject!=='undefined' && _activeProject==='__none__') && document.querySelectorAll('#sessionList .session-item').length===50 && !!document.getElementById('sessionLoadMoreBtn');})()", 10000);
await sleep(300);
const afterProjectFilter = await ev(stateExpr);
const projectFilterReqs = [...apiReqs]; apiReqs.length = 0;
await ev("(()=>{const c=Array.from(document.querySelectorAll('.project-chip')).find(x=>x.textContent.trim()==='All'); if(!c) throw new Error('no all chip'); c.click(); return true;})()");
await waitFor("(function(){return (typeof _activeProject!=='undefined' && !_activeProject) && document.querySelectorAll('#sessionList .session-item').length===50 && !!document.getElementById('sessionLoadMoreBtn');})()", 10000);
await sleep(300);
const afterAllFilter = await ev(stateExpr);
const allFilterReqs = [...apiReqs]; apiReqs.length = 0;

// 6. Search fallback to full scoped list; clear restores paged first page
await ev("(()=>{const el=document.getElementById('sessionSearch'); el.value='E2E Session 0'; el.dispatchEvent(new Event('input',{bubbles:true})); return true;})()");
await waitFor("document.querySelectorAll('#sessionList .session-item').length===10", 10000);
await sleep(300);
const searchZh = await ev(stateExpr);
const searchReqs = [...apiReqs]; apiReqs.length = 0;
await shot('07-search-filter-zh');
await ev("(()=>{const el=document.getElementById('sessionSearch'); el.value=''; el.dispatchEvent(new Event('input',{bubbles:true})); return true;})()");
await waitFor("document.querySelectorAll('#sessionList .session-item').length===50 && (document.getElementById('sessionLoadMoreBtn')||{}).textContent==='加载更多'", 10000);
await sleep(300);
const searchCleared = await ev(stateExpr);
const clearedReqs = [...apiReqs]; apiReqs.length = 0;

// 7. Load session outside first page: focus_session must surface it; Load more must dedupe
await ev("setLocale('en'); true");
await freshLoad();
const freshForFocus = await ev(stateExpr);
apiReqs.length = 0;
await ev("(async()=>{ await loadSession('e2e000000054'); return true; })()");
await waitFor("S.session && S.session.session_id==='e2e000000054'", 10000);
apiReqs.length = 0;
await ev("refreshSessionList('focus-check')");
await sleep(400);
await waitFor("document.querySelectorAll('#sessionList .session-item[data-sid=\"e2e000000054\"]').length===1", 10000);
const focusState = await ev(stateExpr);
const focusReqs = [...apiReqs]; apiReqs.length = 0;
await ev("(()=>{const el=document.querySelector('#sessionList .session-item[data-sid=\"e2e000000054\"]'); if(el && el.scrollIntoView) el.scrollIntoView({block:'center'}); return true;})()");
await sleep(300);
await shot('06-active-session-focus');
await ev("document.getElementById('sessionLoadMoreBtn').click(); true");
await waitFor("document.querySelectorAll('#sessionList .session-item').length===55 && !document.getElementById('sessionLoadMoreBtn')", 10000);
const focusAfterMore = await ev(stateExpr);
const focusMoreReqs = [...apiReqs]; apiReqs.length = 0;

const parseQs = u => { const x = new URL(u); return Object.fromEntries(x.searchParams.entries()); };
const summarize = urls => urls.map(parseQs);
console.log(JSON.stringify({
  initial, initialReqs: summarize(initialReqs),
  zhStrings, zhInitial,
  failedRequest: parseQs(failedUrl), failedUrlCount,
  loadingState, failureState, afterRetry, retryReqs: summarize(retryReqs),
  afterSseRefresh, sseReqs: summarize(sseReqs),
  afterPoll, pollReqs: summarize(pollReqs),
  afterProjectFilter, projectFilterReqs: summarize(projectFilterReqs),
  afterAllFilter, allFilterReqs: summarize(allFilterReqs),
  searchZh, searchReqs: summarize(searchReqs),
  searchCleared, clearedReqs: summarize(clearedReqs),
  freshForFocus, focusState, focusReqs: summarize(focusReqs),
  focusAfterMore, focusMoreReqs: summarize(focusMoreReqs),
  screenshots: ['01-initial-page','02-after-load-more','04-zh-loading','05-zh-failure-toast','06-active-session-focus','07-search-filter-zh'].map(n=>`${OUT}/${n}.png`)
}, null, 2));
ws.close();
