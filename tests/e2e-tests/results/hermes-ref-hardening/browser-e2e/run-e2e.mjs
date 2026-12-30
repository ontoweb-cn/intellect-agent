import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const OUT = path.resolve(HERE, '..');
const BASE = process.env.HRR_BASE || 'http://127.0.0.1:9129/';
const CDP = process.env.HRR_CDP || 'http://127.0.0.1:9226';

const targets = await (await fetch(`${CDP}/json/list`)).json();
const page = targets.find(t => t.type === 'page');
if (!page) throw new Error('no CDP page target');
const ws = new WebSocket(page.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(); const messageRequests = [];
ws.addEventListener('message', ev => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) {
    const p = pending.get(m.id); pending.delete(m.id);
    m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result);
    return;
  }
  if (m.method === 'Network.requestWillBeSent') {
    const u = m.params.request.url;
    if (u.includes('/api/session?') && u.includes('msg_')) messageRequests.push(u);
  }
});
await new Promise((res, rej) => { ws.addEventListener('open', res, {once:true}); ws.addEventListener('error', rej, {once:true}); });
const send = (method, params={}) => new Promise((resolve,reject) => { const id=++nextId; pending.set(id,{resolve,reject}); ws.send(JSON.stringify({id,method,params})); });
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function ev(expr) {
  const r = await send('Runtime.evaluate', {expression: expr, awaitPromise: true, returnByValue: true});
  if (r.exceptionDetails) throw new Error('eval failed: ' + JSON.stringify(r.exceptionDetails));
  return r.result.value;
}
async function waitFor(expr, timeout=15000) {
  const start = Date.now();
  while (Date.now() - start < timeout) { if (await ev(expr)) return; await sleep(150); }
  throw new Error('timeout waiting for ' + expr);
}
async function shot(name) {
  const r = await send('Page.captureScreenshot', {format:'png', fromSurface:true});
  fs.writeFileSync(path.join(OUT, name), Buffer.from(r.data, 'base64'));
}
async function realClick(selector) {
  const rect = await ev(`(()=>{const el=document.querySelector(${JSON.stringify(selector)}); if(!el) return null; el.scrollIntoView({block:'center'}); const r=el.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};})()`);
  if (!rect) throw new Error('click target missing: ' + selector);
  await send('Input.dispatchMouseEvent', {type:'mousePressed', x:rect.x, y:rect.y, button:'left', clickCount:1});
  await send('Input.dispatchMouseEvent', {type:'mouseReleased', x:rect.x, y:rect.y, button:'left', clickCount:1});
}
const stateExpr = `(()=>({
  sid: S.session ? S.session.session_id : null,
  loaded: (S.messages||[]).length,
  uniqueUids: new Set((S.messages||[]).map(m=>m&&m.message_uid).filter(Boolean)).size,
  firstUid: S.messages&&S.messages[0]?S.messages[0].message_uid:null,
  lastUid: S.messages&&S.messages.length?S.messages[S.messages.length-1].message_uid:null,
  firstContent: S.messages&&S.messages[0]?String(S.messages[0].content||''):null,
  lastContent: S.messages&&S.messages.length?String(S.messages[S.messages.length-1].content||''):null,
  truncated: typeof _messagesTruncated!=='undefined' ? _messagesTruncated : null,
  oldestIdx: typeof _oldestIdx!=='undefined' ? _oldestIdx : null,
  indicatorText: document.getElementById('loadOlderIndicator')?.textContent || null,
  indicatorPresent: !!document.getElementById('loadOlderIndicator'),
  domRows: document.querySelectorAll('#msgInner .msg-row').length,
  innerStart: (document.getElementById('msgInner')?.innerText||'').slice(0,120)
}))()`;
const parseMsgReq = u => { const x = new URL(u); return Object.fromEntries(x.searchParams.entries()); };

await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
await send('Network.setCacheDisabled', {cacheDisabled:true}); await send('Network.clearBrowserCache');
await send('Page.navigate', {url: BASE});
await waitFor("document.readyState==='complete' && document.querySelectorAll('#sessionList .session-item').length>0", 15000);
await sleep(400);
// Open the session through the real sidebar row (pointerup handler).
const rowRect = await ev(`(()=>{const el=[...document.querySelectorAll('#sessionList .session-item')].find(x=>x.textContent.includes('E2E Residual Messages')); if(!el) return null; const r=el.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};})()`);
if (!rowRect) throw new Error('fixture session row not found');
await send('Input.dispatchMouseEvent', {type:'mousePressed', x:rowRect.x, y:rowRect.y, button:'left', clickCount:1});
await send('Input.dispatchMouseEvent', {type:'mouseReleased', x:rowRect.x, y:rowRect.y, button:'left', clickCount:1});
await waitFor("S.session && S.session.session_id==='hrr000000001' && S.messages && S.messages.length===30 && !!document.getElementById('loadOlderIndicator')", 15000);
await sleep(500);
await ev("(()=>{const el=document.getElementById('messages'); if(el) el.scrollTop=0; return true;})()");
await sleep(250);
const initial = await ev(stateExpr);
await shot('01-messages-initial-30.png');

await realClick('#loadOlderIndicator');
await waitFor("S.messages && S.messages.length===60 && new Set(S.messages.map(m=>m.message_uid)).size===60", 15000);
await sleep(500);
await ev("(()=>{const el=document.getElementById('messages'); if(el) el.scrollTop=0; return true;})()");
await sleep(250);
const afterFirstOlder = await ev(stateExpr);
await shot('02-messages-after-60.png');

await realClick('#loadOlderIndicator');
await waitFor("S.messages && S.messages.length===75 && new Set(S.messages.map(m=>m.message_uid)).size===75 && !document.getElementById('loadOlderIndicator')", 15000);
await sleep(500);
await ev("(()=>{const el=document.getElementById('messages'); if(el) el.scrollTop=0; return true;})()");
await sleep(250);
const afterAll = await ev(stateExpr);
await shot('03-messages-all-75.png');

const parsedRequests = messageRequests.map(parseMsgReq);
const uidCursorRequests = parsedRequests.filter(q => q.msg_before_uid);
const summary = {
  base: BASE,
  fixtureSession: 'hrr000000001',
  initial,
  afterFirstOlder,
  afterAll,
  messageRequests: parsedRequests,
  checks: {
    initial30: initial.loaded === 30 && initial.uniqueUids === 30 && initial.truncated === true && initial.indicatorPresent === true,
    firstOlder: afterFirstOlder.loaded === 60 && afterFirstOlder.uniqueUids === 60 && afterFirstOlder.truncated === true && afterFirstOlder.oldestIdx === 15,
    all75: afterAll.loaded === 75 && afterAll.uniqueUids === 75 && afterAll.truncated === false && afterAll.indicatorPresent === false && afterAll.oldestIdx === 0 && afterAll.firstContent.includes('HRR message 00') && afterAll.lastContent.includes('HRR message 74'),
    initialRequestUsesTailWindow: parsedRequests.some(q => !q.msg_before_uid && q.msg_limit === '30'),
    firstOlderRequestUsesUidCursor: uidCursorRequests.length >= 1 && uidCursorRequests[0].msg_before_uid === initial.firstUid,
    secondOlderRequestUsesUidCursor: uidCursorRequests.length >= 2 && uidCursorRequests[1].msg_before_uid === afterFirstOlder.firstUid,
  },
};
fs.writeFileSync(path.join(HERE, 'e2e-result.json'), JSON.stringify(summary, null, 2));
console.log(JSON.stringify(summary, null, 2));
if (Object.values(summary.checks).some(v => !v)) process.exitCode = 1;
ws.close();
