const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const send = msg => new Promise(res => chrome.runtime.sendMessage(msg, r => res(r || { ok: false, error: 'No answer' })));
const api = async (path, body) => { const r = await send({ type: 'api', path, body }); if (!r.ok) throw new Error(r.error); return r.data; };
const ANY_SITE = { origins: ['https://*/*', 'http://*/*'] };

// The few filters most people change. Everything else is in CV Tailor (same settings file, kept in sync).
const FIELDS = [
  ['prefs.title_keywords', 'Job titles (comma separated)', 'list', 'e.g. AI Engineer, Backend Developer'],
  ['prefs.locations', 'Locations', 'list', 'e.g. Lahore, Pakistan, Remote'],
  ['prefs.work_modes', 'Work type', 'modes'],
  ['prefs.threshold', 'Show jobs that fit me at least (%)', 'number', '70 is a good start'],
];
const MODE_LABEL = { remote: 'Remote', hybrid: 'Hybrid', onsite: 'On-site' };
let S = null, REV = null, PAUSED = false, QLEN = 0;
const queueLen = () => QLEN;
const getP = (o, p) => p.split('.').reduce((a, k) => a && a[k], o);
const fid = p => 'f_' + p.replace('.', '_');
const server = async () => ((await chrome.storage.local.get('server')).server || 'http://127.0.0.1:8765').replace(/\/$/, '');
const openApp = async hash => chrome.tabs.create({ url: (await server()) + '/' + (hash || '') });
const plural = (n, one, many) => `${n} ${n === 1 ? one : (many || one + 's')}`;

function drawForm() {
  $('form').innerHTML = FIELDS.map(([p, label, type, ph]) => {
    const v = getP(S, p), id = fid(p);
    if (type === 'modes') return `<label class="lbl">${label}</label><div class="modes" id="${id}">${Object.entries(MODE_LABEL).map(([m, l]) => `<label><input type="checkbox" value="${m}" ${(v || []).includes(m) ? 'checked' : ''}> ${l}</label>`).join('')}</div>`;
    const val = type === 'list' ? (v || []).join(', ') : v;
    return `<label class="lbl">${label}</label><input type="text" id="${id}" value="${esc(val)}" placeholder="${esc(ph || '')}">`;
  }).join('');
}
function readForm() {
  const patch = {};
  const put = (p, v) => { const [a, b] = p.split('.'); (patch[a] = patch[a] || {})[b] = v; };
  FIELDS.forEach(([p, , type]) => {
    const el = $(fid(p));
    put(p, type === 'modes' ? [...el.querySelectorAll('input:checked')].map(i => i.value) : el.value);
  });
  return patch;
}

// ---------- one-click job searches built from your filters
function searchTerms() {
  const pr = (S && S.prefs) || {};
  const kws = (pr.title_keywords || []).filter(Boolean);
  const locs = (pr.locations || []).filter(l => l && !/^remote$/i.test(l.trim()));
  const modes = pr.work_modes || [];
  const remoteOnly = modes.length === 1 && modes[0] === 'remote';
  const days = Math.min(Math.max(+pr.max_age_days || 14, 1), 30);
  return { kws, kw: kws[0] || '', loc: locs[0] || (remoteOnly ? 'Remote' : ''), modes, days };
}
function searchUrl(site) {
  const t = searchTerms(), e = encodeURIComponent;
  if (site === 'linkedin') {
    const q = t.kws.slice(0, 3).map(k => `"${k}"`).join(' OR ');
    const wt = t.modes.map(m => ({ onsite: 1, remote: 2, hybrid: 3 })[m]).filter(Boolean).join(',');
    return `https://www.linkedin.com/jobs/search/?keywords=${e(q)}` + (t.loc && t.loc !== 'Remote' ? `&location=${e(t.loc)}` : '') +
      (wt && t.modes.length < 3 ? `&f_WT=${e(wt)}` : '') + `&f_TPR=r${t.days * 86400}`;
  }
  if (site === 'indeed') {
    const pk = /pakistan|lahore|karachi|islamabad|rawalpindi|faisalabad|multan|peshawar/i.test((S.prefs.locations || []).join(' '));
    const age = [1, 3, 7, 14].find(d => d >= t.days) || 14;
    return `https://${pk ? 'pk' : 'www'}.indeed.com/jobs?q=${e(t.kw)}` + (t.loc ? `&l=${e(t.loc)}` : '') + `&fromage=${age}`;
  }
  return t.kw ? `https://www.rozee.pk/job/jsearch/q/${e(t.kw.toLowerCase())}` : 'https://www.rozee.pk/jobs';
}
document.querySelectorAll('[data-site]').forEach(b => b.onclick = async () => {
  await chrome.tabs.create({ url: searchUrl(b.dataset.site) });
  window.close();
});

// ---------- the Scan button follows the page you are on
async function drawScanButton() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = (tab && tab.url) || '';
  const web = /^https?:/.test(url) && !url.startsWith(await server());
  const b = $('scanBtn');
  b.disabled = !web;
  if (!$('scanNote').dataset.msg)
    $('scanNote').textContent = web
      ? 'Works on a job search results page or a single job posting.'
      : 'Open a job website first (or use the buttons below), then click this.';
}

async function refresh() {
  try {
    const st = await api('/api/scout/status');
    if (!S || st.settings_rev !== REV) {
      const editing = document.activeElement && document.activeElement.closest && document.activeElement.closest('#form');
      if (!S || !editing) {
        const set = await api('/api/settings');
        S = set.settings; REV = set.rev; drawForm();
      }
    }
    $('offline').classList.add('hidden'); $('main').classList.remove('hidden');
    $('setupBox').classList.toggle('hidden', !S.setup || !!S.setup.done);

    const c = st.counts || {};
    const fit = c.shortlisted || 0, checking = (c.queued || 0) + (c.processing || 0);
    const waiting = c.needs_page || 0, skipped = (c.filtered || 0) + (c.low_fit || 0);
    PAUSED = !!st.paused;
    $('pause').checked = PAUSED;
    $('state').textContent = PAUSED ? 'Paused' : checking ? 'Checking jobs…' : 'Ready';
    $('state').className = 'state ' + (PAUSED ? 'paused' : 'on');
    $('bigLine').textContent = fit ? `${plural(fit, 'new job fits', 'new jobs fit')} you` : (checking ? 'Checking jobs…' : 'No new matching jobs yet');
    const bits = [];
    if (checking) bits.push(`${checking} being checked`);
    if (c.tailored) bits.push(`${c.tailored} CV${c.tailored > 1 ? 's' : ''} ready`);
    if (skipped) bits.push(`${skipped} didn't match`);
    if (c.error) bits.push(`${c.error} couldn't be read`);
    $('smallLine').textContent = bits.join(' · ') || 'Find jobs on a job site and the ones that fit you will show up here.';

    // Pages waiting to be read (pasted links) and the one-time "any site" permission
    const anySite = await chrome.permissions.contains(ANY_SITE);
    $('waitBox').classList.toggle('hidden', !waiting);
    $('waitBtn').classList.toggle('hidden', anySite && !!queueLen());
    $('waitTxt').innerHTML = `<b>${plural(waiting, 'job link')}</b> waiting to be read.` + (anySite
      ? ' They are read automatically, one by one.'
      : ' Click below and choose <b>Allow</b> once; after that links are read by themselves.');

    const w = [];
    if (!st.has_cv) w.push('Upload your CV in CV Tailor first, so jobs can be matched to you.');
    if (!st.screen_wanted_ok && !st.screen_engine) w.push('No AI engine is set up for checking jobs. Open CV Tailor → setup.');
    $('warn').innerHTML = w.map(x => `<div class="box warn">${esc(x)}</div>`).join('');

    const t = searchTerms();
    $('searchFor').textContent = t.kw ? `Searches for: ${t.kws.slice(0, 3).join(', ')}${t.loc ? ' · ' + t.loc : ''}` : 'Tip: set the job titles you want below, and these buttons search for them.';

    if (fit) {
      const { jobs } = await api('/api/scout/jobs?view=inbox');
      const top = jobs.filter(j => j.state === 'shortlisted').slice(0, 3);
      $('top').innerHTML = top.map(j => `<div class="job" data-id="${j.id}">
        <div><div class="jt">${esc(j.title || 'Job')}</div><div class="jm">${esc([j.company, j.location].filter(Boolean).join(' · '))}</div></div>
        <span class="fit ${j.fit >= 85 ? 'hi' : ''}">${j.fit ?? '-'}%</span></div>`).join('');
      document.querySelectorAll('.job').forEach(el => el.onclick = () => openApp('#job=' + el.dataset.id));
      $('topWrap').classList.toggle('hidden', !top.length);
    } else $('topWrap').classList.add('hidden');
  } catch (e) {
    $('state').textContent = 'Offline'; $('state').className = 'state off';
    $('offline').classList.remove('hidden'); $('main').classList.add('hidden');
  }

  const { scan, queue = [] } = await chrome.storage.local.get(['scan', 'queue']);
  QLEN = queue.length;
  if (scan && queue.length) {
    $('prog').classList.remove('hidden');
    $('prog').innerHTML = `Reading job pages in the background: <b>${scan.read || 0}</b> done, <b>${queue.length}</b> left.` +
      `<br><small>You can close this and keep browsing.</small>` +
      (scan.lastError ? `<br><small style="color:var(--red)">${esc(scan.lastError)}</small>` : '');
  } else $('prog').classList.add('hidden');
  drawScanButton();
}

$('scanBtn').onclick = async () => {
  const b = $('scanBtn'); b.disabled = true;
  const note = t => { $('scanNote').textContent = t; $('scanNote').dataset.msg = '1'; };
  note('Looking for jobs on this page…');
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const r = await send({ type: 'scan', tabId: tab.id });
    if (!r.ok) throw new Error(r.error);
    note(r.found
      ? `Found ${plural(r.found, 'job')} (${r.added} new). ` + (r.reading ? `Reading ${plural(r.reading, 'job page')} in the background — matches will appear above.` : 'Matches will appear above in a moment.')
      : r.detail ? 'Got it. This job is being checked against your profile.' : 'No jobs found on this page.');
  } catch (e) { note(e.message); }
  finally { b.disabled = false; refresh(); }
};
$('waitBtn').onclick = async () => {
  // Chrome may close this popup while it asks; the background then picks the waiting pages up by itself.
  if (!(await chrome.permissions.contains(ANY_SITE))) { try { await chrome.permissions.request(ANY_SITE); } catch (_) {} }
  const r = await send({ type: 'readWaiting' });
  $('waitTxt').textContent = r.ok ? `Reading ${plural(r.reading, 'page')} one by one…` : r.error;
  refresh();
};
$('setupLink').onclick = () => openApp('#setup');
$('inboxBtn').onclick = () => openApp('#inbox');
$('moreBtn').onclick = () => openApp('#settings');
$('pause').onchange = async () => {
  const on = $('pause').checked;
  await chrome.storage.local.set({ readPaused: on });
  await api('/api/settings', { patch: { scan: { paused: on } } }).catch(() => {});
  if (!on) send({ type: 'resume' });
  refresh();
};
$('saveBtn').onclick = async () => {
  try {
    const r = await api('/api/settings', { patch: readForm() });
    S = r.settings; REV = r.rev; drawForm(); await send({ type: 'resetSettingsCache' });
    const ev = r.reevaluated;
    $('saveNote').textContent = 'Saved.' + (ev ? ` Your jobs were checked again: ${ev.shortlisted} fit you.` : '');
    refresh();
  } catch (e) { $('saveNote').textContent = e.message; }
};
$('connBtn').onclick = () => $('conn').classList.toggle('hidden');
$('serverBtn').onclick = async () => {
  await chrome.storage.local.set({ server: $('server').value.trim() || 'http://127.0.0.1:8765', token: '' });
  S = null; await send({ type: 'resetSettingsCache' }); refresh();
};

(async () => {
  $('server').value = await server();
  await refresh();
  if (!$('offline').classList.contains('hidden')) $('conn').classList.remove('hidden');
})();
setInterval(refresh, 3000);
