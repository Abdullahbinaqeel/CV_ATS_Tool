// CV Tailor Job Scout - background worker.
// Talks to the local CV Tailor server, reads job pages one at a time in background tabs (slow, capped), keeps a
// persistent queue so a restart of the worker never loses work, and shows the inbox count on the icon.
const DEF_SERVER = 'http://127.0.0.1:8765';
const sleep = ms => new Promise(r => setTimeout(r, ms));
const store = {
  get: keys => chrome.storage.local.get(keys),
  set: obj => chrome.storage.local.set(obj),
};

async function cfg() {
  const c = await store.get(['server', 'token']);
  return { server: (c.server || DEF_SERVER).replace(/\/$/, ''), token: c.token || '' };
}
async function pair() {
  const { server } = await cfg();
  const r = await fetch(server + '/api/pair');
  const j = await r.json();
  if (!j.token) throw new Error('CV Tailor did not answer. Is it running?');
  await store.set({ token: j.token });
  return j.token;
}
async function api(path, body) {
  let { server, token } = await cfg();
  if (!token) token = await pair();
  const go = t => fetch(server + path, body
    ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CVT-Token': t, 'X-CVT-Client': 'extension' }, body: JSON.stringify(body) }
    : { headers: { 'X-CVT-Token': t, 'X-CVT-Client': 'extension' } });
  let r;
  try { r = await go(token); } catch (e) { throw new Error('CV Tailor is not running. Start it with start.bat.'); }
  if (r.status === 401) { token = await pair(); r = await go(token); }
  const j = await r.json().catch(() => ({ error: 'HTTP ' + r.status }));
  if (!r.ok || j.error) throw new Error(j.error || 'HTTP ' + r.status);
  return j;
}

let settingsCache = null, settingsAt = 0;
async function settings() {
  if (!settingsCache || Date.now() - settingsAt > 15000) {     // short cache: filters edited in CV Tailor apply fast
    settingsCache = (await api('/api/settings')).settings;
    settingsAt = Date.now();
  }
  return settingsCache;
}

// ---------- reading pages in background tabs
function waitLoaded(tabId, timeout) {
  return new Promise(resolve => {
    const done = () => { chrome.tabs.onUpdated.removeListener(fn); clearTimeout(t); resolve(); };
    const fn = (id, info) => { if (id === tabId && info.status === 'complete') done(); };
    const t = setTimeout(done, timeout);
    chrome.tabs.onUpdated.addListener(fn);
    chrome.tabs.get(tabId).then(tab => { if (tab.status === 'complete') done(); }).catch(done);
  });
}
async function readInTab(url) {
  const tab = await chrome.tabs.create({ url, active: false });
  try {
    await waitLoaded(tab.id, 30000);
    await sleep(2500 + Math.random() * 1500);            // let the page render its description
    let job = null;
    for (let i = 0; i < 6; i++) {                        // a bot check (Cloudflare etc.) usually clears in a few seconds
      await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['content.js'] });
      const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => window.__cvtRead && window.__cvtRead() });
      job = res && res.result;
      if (!job || !job.blocked) break;
      await sleep(4000);
    }
    return job;
  } finally {
    chrome.tabs.remove(tab.id).catch(() => {});
  }
}

async function progress(patch) {
  const { scan = {} } = await store.get('scan');
  await store.set({ scan: { ...scan, ...patch } });
}
async function enqueue(items) {
  const { queue = [] } = await store.get('queue');
  const have = new Set(queue.map(x => x.url));
  for (const it of items) if (!have.has(it.url)) { queue.push(it); have.add(it.url); }
  await store.set({ queue });
  runQueue();
}

let running = false;
async function runQueue() {
  if (running) return;
  running = true;
  try {
    let s = await settings().catch(() => null);
    while (true) {
      const { queue = [], readPaused } = await store.get(['queue', 'readPaused']);
      if (readPaused || !queue.length) break;
      const item = queue[0];
      await progress({ current: item.url, left: queue.length });
      let ok = false;
      try {
        const job = await readInTab(item.url);
        if (job && (job.text || '').length >= 150) {
          await api('/api/scout/page', { ...job, url: item.url, via: 'scan' });
          ok = true;
        } else {
          await api('/api/scout/page', { url: item.url, text: '', blocked: !!(job && job.blocked) });
        }
      } catch (e) {
        const msg = String(e.message || e);
        await progress({ lastError: msg });
        if (/cannot access|must request permission/i.test(msg)) {          // site not allowed yet: say so on the job
          await api('/api/scout/page', { url: item.url, text: '', no_access: true }).catch(() => {});
        }
      }
      const { queue: q2 = [], scan = {} } = await store.get(['queue', 'scan']);
      await store.set({ queue: q2.filter(x => x.url !== item.url),
                        scan: { ...scan, read: (scan.read || 0) + (ok ? 1 : 0), failed: (scan.failed || 0) + (ok ? 0 : 1) } });
      if (q2.length > 1) {
        const lo = (s && s.scan.delay_min) || 4, hi = Math.max(lo, (s && s.scan.delay_max) || 9);
        await sleep((lo + Math.random() * (hi - lo)) * 1000);       // human pace, never bursts
      }
    }
  } finally {
    running = false;
    await progress({ current: '' });
    updateBadge();
  }
}

// ---------- scan the current page
async function scan(tabId) {
  const s = await settings();
  try { await chrome.scripting.executeScript({ target: { tabId }, files: ['content.js'] }); } catch (_) {}
  let res;
  try { res = await chrome.tabs.sendMessage(tabId, { type: 'collect' }); }
  catch (e) {
    const tab = await chrome.tabs.get(tabId).catch(() => ({}));
    if (!/^https?:/.test(tab.url || '')) throw new Error('Open a job page (a normal website) first, then press Scan.');
    throw new Error('CV Tailor is not allowed to read this page. Click the extension icon while this job page is open ' +
                    '(Chrome then lets it read this tab), or reload the page and try again.');
  }
  if (!res || res.error) throw new Error((res && res.error) || 'Could not read this page.');
  const items = (res.items || []).slice(0, 300);
  let r = { added: 0, known: 0, need_page: [] };
  if (items.length) {
    r = await api('/api/scout/ingest', { items, via: 'scan', page: res.page, adapter: res.adapter, health: res.health });
  }
  let detailSent = false;
  if (res.detail) { await api('/api/scout/page', { ...res.detail, via: 'scan' }); detailSent = true; }
  if (!items.length && !detailSent) throw new Error('No jobs found on this page. Open a job search results page or a job posting.');
  const need = r.need_page.slice(0, s.scan.max_per_scan || 40);
  await store.set({ scan: { at: new Date().toLocaleTimeString(), found: items.length, added: r.added, known: r.known, toRead: need.length, read: 0, failed: 0 } });
  if (need.length) await enqueue(need);
  updateBadge();
  return { found: items.length, added: r.added, known: r.known, reading: need.length, detail: detailSent };
}

async function readWaiting() {
  const s = await settings();
  const { jobs } = await api('/api/scout/needs-page?limit=' + (s.scan.max_per_scan || 40));
  await store.set({ scan: { at: new Date().toLocaleTimeString(), found: 0, added: 0, toRead: jobs.length, read: 0, failed: 0 } });
  await enqueue(jobs);
  return { reading: jobs.length };
}

async function updateBadge() {
  try {
    const st = await api('/api/scout/status');
    const n = st.counts.shortlisted || 0;
    chrome.action.setBadgeText({ text: n ? String(n) : '' });
    chrome.action.setBadgeBackgroundColor({ color: '#1f8f4e' });
  } catch (_) {
    chrome.action.setBadgeText({ text: '!' });
    chrome.action.setBadgeBackgroundColor({ color: '#b4232c' });
  }
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  const run = p => { p.then(v => reply({ ok: true, ...v }), e => reply({ ok: false, error: String(e.message || e) })); return true; };
  if (msg.type === 'scan') return run(scan(msg.tabId));
  if (msg.type === 'readWaiting') return run(readWaiting());
  if (msg.type === 'api') return run(api(msg.path, msg.body).then(r => ({ data: r })));
  if (msg.type === 'resetSettingsCache') { settingsCache = null; reply({ ok: true }); return false; }
  if (msg.type === 'resume') { runQueue(); reply({ ok: true }); return false; }
  if (msg.type === 'clearQueue') { store.set({ queue: [] }).then(() => reply({ ok: true })); return true; }
  if (msg.type === 'passive') {
    settings().then(s => s.scan.passive ? api('/api/scout/page', { ...msg.job, via: 'passive' }) : null)
      .then(() => updateBadge()).catch(() => {});
    return false;
  }
  return false;
});

// Links pasted into CV Tailor are read by themselves once you allowed "any site" (one try per link, so a page
// that cannot be read never loops). Without that permission they wait for the "Read them now" button.
async function autoReadWaiting() {
  try {
    const { queue = [], readPaused, autoTried = {} } = await store.get(['queue', 'readPaused', 'autoTried']);
    if (readPaused || queue.length) return;
    if (!(await chrome.permissions.contains({ origins: ['https://*/*', 'http://*/*'] }))) return;
    const s = await settings();
    if (s.scan.paused) return;
    const { jobs } = await api('/api/scout/needs-page?limit=' + (s.scan.max_per_scan || 40));
    const fresh = jobs.filter(j => !autoTried[j.url]);
    if (!fresh.length) return;
    fresh.forEach(j => { autoTried[j.url] = Date.now(); });
    const keep = Object.entries(autoTried).sort((a, b) => b[1] - a[1]).slice(0, 2000);
    await store.set({ autoTried: Object.fromEntries(keep),
                      scan: { at: new Date().toLocaleTimeString(), found: 0, added: 0, toRead: fresh.length, read: 0, failed: 0 } });
    await enqueue(fresh);
  } catch (_) {}
}
chrome.permissions.onAdded.addListener(() => autoReadWaiting());

chrome.alarms.create('badge', { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener(a => { if (a.name === 'badge') { updateBadge(); runQueue(); autoReadWaiting(); } });
chrome.runtime.onStartup.addListener(() => { updateBadge(); runQueue(); });
chrome.runtime.onInstalled.addListener(() => { updateBadge(); });
runQueue();     // resume a queue left over from before the worker restarted
autoReadWaiting();
