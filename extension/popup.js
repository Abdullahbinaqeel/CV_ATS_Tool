const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const send = msg => new Promise(res => chrome.runtime.sendMessage(msg, r => res(r || { ok: false, error: 'No answer' })));
const api = async (path, body) => { const r = await send({ type: 'api', path, body }); if (!r.ok) throw new Error(r.error); return r.data; };

// Same filter fields as the Job search page in CV Tailor (kept in one settings file on the server).
const FIELDS = [
  ['prefs.title_keywords', 'Job title must contain one of', 'list'],
  ['prefs.exclude_title_words', 'Skip titles containing', 'list'],
  ['prefs.locations', 'Locations you accept', 'list'],
  ['prefs.work_modes', 'Work modes', 'modes'],
  ['prefs.years_experience', 'Your real years of experience', 'number'],
  ['prefs.years_slack', 'Also show jobs asking up to N more years', 'number'],
  ['prefs.threshold', 'Inbox: minimum job fit %', 'number'],
  ['prefs.max_age_days', 'Skip jobs older than (days)', 'number'],
  ['scan.max_per_scan', 'Max jobs opened per scan', 'number'],
  ['prefs.blocklist_companies', 'Never show these companies', 'list'],
  ['prefs.avoid_keywords', 'Skip jobs that mention', 'list'],
  ['scan.passive', 'Also send jobs I just open', 'bool'],
  ['scan.deep_check', 'Deep-check good jobs', 'bool'],
  ['engines.screen', 'Screening engine (every job)', 'engine'],
  ['engines.deep', 'Deep-check engine', 'engine'],
  ['engines.tailor', 'Tailoring engine', 'engine'],
];
const STATE = { shortlisted: 'In inbox', queued: 'Queued', processing: 'Screening', needs_page: 'Waiting for page', low_fit: 'Low fit', filtered: 'Filtered', tailored: 'Tailored', error: 'Errors' };
let S = null, PROV = [], CLAUDE = false, REV = null;
const getP = (o, p) => p.split('.').reduce((a, k) => a && a[k], o);
const fid = p => 'f_' + p.replace('.', '_');

function engineOpts(sel) {
  const cl = [['', 'Claude (default)'], ['opus', 'Claude Opus'], ['sonnet', 'Claude Sonnet'], ['haiku', 'Claude Haiku']];
  return cl.map(([v, l]) => `<option value="${v}" ${CLAUDE ? '' : 'disabled'} ${v === sel ? 'selected' : ''}>${l}</option>`).join('') +
    PROV.map(p => `<option value="${p.id}" ${p.id === sel ? 'selected' : ''}>${esc(p.label)}${p.available ? '' : ' (no key)'}</option>`).join('');
}
function drawForm() {
  $('form').innerHTML = FIELDS.map(([p, label, type]) => {
    const v = getP(S, p), id = fid(p);
    if (type === 'bool') return `<label class="chk" style="margin-top:10px"><input type="checkbox" id="${id}" ${v ? 'checked' : ''}> ${label}</label>`;
    if (type === 'modes') return `<label class="lbl">${label}</label><div class="modes" id="${id}">${['remote', 'hybrid', 'onsite'].map(m => `<label><input type="checkbox" value="${m}" ${(v || []).includes(m) ? 'checked' : ''}> ${m}</label>`).join('')}</div>`;
    if (type === 'engine') return `<label class="lbl">${label}</label><select id="${id}">${engineOpts(v)}</select>`;
    const val = type === 'list' ? (v || []).join(', ') : v;
    return `<label class="lbl">${label}</label><input type="text" id="${id}" value="${esc(val)}">`;
  }).join('');
}
function readForm() {
  const patch = {};
  const put = (p, v) => { const [a, b] = p.split('.'); (patch[a] = patch[a] || {})[b] = v; };
  FIELDS.forEach(([p, , type]) => {
    const el = $(fid(p));
    put(p, type === 'bool' ? el.checked : type === 'modes' ? [...el.querySelectorAll('input:checked')].map(i => i.value) : el.value);
  });
  return patch;
}

async function refresh() {
  try {
    const st = await api('/api/scout/status');
    // Settings changed in CV Tailor (or another window)? Reload them, unless you are typing in the form right now.
    const editing = document.activeElement && document.activeElement.closest && document.activeElement.closest('#form');
    if (!S || (st.settings_rev !== REV && !editing)) {
      const set = await api('/api/settings');
      S = set.settings; PROV = set.providers; CLAUDE = set.claude; REV = set.rev; drawForm();
      if (S.setup) $('setupBox').classList.toggle('hidden', !!S.setup.done);
    }
    $('dot').className = 'dot on'; $('offline').classList.add('hidden'); $('main').classList.remove('hidden');
    const c = st.counts;
    $('counts').innerHTML = Object.entries(STATE).filter(([k]) => c[k]).map(([k, l]) => `<span><b>${c[k]}</b> ${l}</span>`).join('') || '<span>No jobs yet</span>';
    $('waitN').textContent = c.needs_page ? `(${c.needs_page})` : '';
    $('waitBtn').disabled = !c.needs_page;
    $('pauseScreen').checked = !!st.paused;
    const w = [];
    if (!st.has_cv) w.push('Upload your CV in CV Tailor first.');
    if (!st.screen_wanted_ok) w.push(`"${st.screen_wanted}" has no API key; using ${st.screen_engine || 'nothing'} for screening.`);
    $('warn').innerHTML = w.map(x => `<div class="box warn">${esc(x)}</div>`).join('');
  } catch (e) {
    $('dot').className = 'dot off'; $('offline').classList.remove('hidden'); $('main').classList.add('hidden');
    if (!$('conn').dataset.auto) { $('conn').open = true; $('conn').dataset.auto = '1'; }
  }
  const { scan, queue = [], readPaused, server } = await chrome.storage.local.get(['scan', 'queue', 'readPaused', 'server']);
  $('pauseRead').checked = !!readPaused;
  $('server').value = server || 'http://127.0.0.1:8765';
  if (scan && (queue.length || scan.toRead)) {
    $('prog').classList.remove('hidden');
    $('prog').innerHTML = `Scan ${esc(scan.at)}: ${scan.found ?? 0} found, ${scan.added ?? 0} new.` +
      (scan.toRead ? `<br>Reading pages: ${scan.read || 0} done, ${scan.failed || 0} failed, ${queue.length} left` : '') +
      (scan.current ? `<br><small>${esc(scan.current.slice(0, 70))}</small>` : '') +
      (scan.lastError ? `<br><small style="color:#f2868f">${esc(scan.lastError)}</small>` : '');
  }
}

$('scanBtn').onclick = async () => {
  const b = $('scanBtn'); b.disabled = true; $('scanNote').textContent = 'Reading the job list (scrolling to load all cards)...';
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const r = await send({ type: 'scan', tabId: tab.id });
    if (!r.ok) throw new Error(r.error);
    $('scanNote').textContent = r.found
      ? `${r.found} jobs found, ${r.added} new, ${r.known} already known.` + (r.reading ? ` Opening ${r.reading} job pages one by one in the background.` : ' New LinkedIn jobs are fetched and screened by CV Tailor.')
      : r.detail ? 'This job was sent for screening.' : 'No jobs found here.';
  } catch (e) { $('scanNote').textContent = e.message; }
  finally { b.disabled = false; refresh(); }
};
$('waitBtn').onclick = async () => {
  // Pages from sites without a built-in reader need permission for their address first.
  const { jobs } = await api('/api/scout/needs-page?limit=100');
  const origins = [...new Set(jobs.map(j => { try { const u = new URL(j.url); return `${u.protocol}//${u.host}/*`; } catch (_) { return null; } }).filter(Boolean))];
  if (origins.length) { try { await chrome.permissions.request({ origins }); } catch (_) {} }
  const r = await send({ type: 'readWaiting' });
  $('scanNote').textContent = r.ok ? `Opening ${r.reading} waiting pages one by one.` : r.error;
  refresh();
};
$('setupLink').onclick = async () => {
  const { server } = await chrome.storage.local.get('server');
  chrome.tabs.create({ url: (server || 'http://127.0.0.1:8765') + '/#setup' });
};
$('inboxBtn').onclick = async () => {
  const { server } = await chrome.storage.local.get('server');
  chrome.tabs.create({ url: (server || 'http://127.0.0.1:8765') + '/#inbox' });
};
$('pauseScreen').onchange = async () => { await api('/api/settings', { patch: { scan: { paused: $('pauseScreen').checked } } }); refresh(); };
$('pauseRead').onchange = async () => {
  await chrome.storage.local.set({ readPaused: $('pauseRead').checked });
  if (!$('pauseRead').checked) send({ type: 'resume' });
};
$('saveBtn').onclick = async () => {
  try {
    const r = await api('/api/settings', { patch: readForm() });
    S = r.settings; REV = r.rev; drawForm(); await send({ type: 'resetSettingsCache' });
    const ev = r.reevaluated;
    $('saveNote').textContent = 'Saved. CV Tailor uses the same filters.' + (ev ? ` Scanned jobs re-checked: ${ev.shortlisted} in inbox, ${ev.filtered} filtered.` : '');
  } catch (e) { $('saveNote').textContent = e.message; }
};
$('serverBtn').onclick = async () => {
  await chrome.storage.local.set({ server: $('server').value.trim() || 'http://127.0.0.1:8765', token: '' });
  S = null; await send({ type: 'resetSettingsCache' }); refresh();
};

refresh();
setInterval(refresh, 3000);
