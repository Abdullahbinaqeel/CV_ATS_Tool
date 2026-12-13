// CV Tailor Job Scout - reads job cards and job descriptions from the page. Read-only: never clicks or types.
// Site adapters first; JSON-LD JobPosting and "largest text block" as fallbacks. Add a site = add an adapter.
(() => {
  if (window.__cvtLoaded) return;
  window.__cvtLoaded = true;

  const T = el => (el ? (el.innerText || el.textContent || '').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim() : '');
  const q = (root, sels) => { for (const s of sels) { try { const e = root.querySelector(s); if (e && T(e)) return e; } catch (_) {} } return null; };
  const firstLine = s => (s || '').split('\n').map(x => x.trim()).filter(Boolean)[0] || '';
  const cleanTitle = s => firstLine(s).replace(/\s+with verification$/i, '').trim();
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  // Rozee writes "Company, City, Pakistan" in one element: split the place off the company name.
  const splitCo = s => { const m = (s || '').match(/^(.+?),\s*((?:[^,]+,\s*)*(?:Pakistan|All Cities|Remote)[^,]*)$/i); return m ? [m[1].trim(), m[2].trim()] : [s || '', '']; };
  const timeLabel = el => { const t = el && el.querySelector('time'); return t ? (t.getAttribute('datetime') || T(t)) : ''; };

  const ADAPTERS = [
    {
      id: 'linkedin', host: /(^|\.)linkedin\.com$/,
      isDetail: () => /\/jobs\/view\/\d+|\/jobs\/view\/[^/]*-\d{6,}/.test(location.pathname) || /currentJobId=\d+/.test(location.search),
      detailUrl: () => {
        const m = location.href.match(/currentJobId=(\d+)/) || location.pathname.match(/\/jobs\/view\/(?:[^/]*?-)?(\d{6,})/);
        return m ? `https://www.linkedin.com/jobs/view/${m[1]}/` : location.href.split('#')[0];
      },
      title: ['.job-details-jobs-unified-top-card__job-title h1', '.job-details-jobs-unified-top-card__job-title', '.jobs-unified-top-card__job-title', '.top-card-layout__title', 'main h1'],
      company: ['.job-details-jobs-unified-top-card__company-name a', '.job-details-jobs-unified-top-card__company-name', '.jobs-unified-top-card__company-name', '.topcard__org-name-link'],
      location: ['.job-details-jobs-unified-top-card__primary-description-container .tvm__text', '.job-details-jobs-unified-top-card__bullet', '.jobs-unified-top-card__bullet', '.topcard__flavor--bullet'],
      desc: ['#job-details', '.jobs-description__content', '.jobs-description-content__text', '.jobs-box__html-content', '.show-more-less-html__markup', '.description__text'],
      extra: () => {
        const top = q(document, ['.job-details-jobs-unified-top-card__primary-description-container', '.job-details-jobs-unified-top-card__tertiary-description-container', '.jobs-unified-top-card__subtitle-primary-grouping']);
        const t = T(top);
        const posted = (t.match(/(Reposted\s+)?\d+\s+\w+\s+ago|Just now|Today/i) || [''])[0];
        const apps = (t.match(/(Over\s+)?[\d,]+\s+(applicants|people clicked apply)|Be among the first \d+ applicants/i) || [''])[0];
        const easy = !!document.querySelector('.jobs-apply-button--top-card, .jobs-apply-button') && /Easy Apply/i.test(T(q(document, ['.jobs-apply-button--top-card', '.jobs-apply-button'])));
        const mode = T(q(document, ['.job-details-preferences-and-skills', '.job-details-fit-level-preferences']));
        return { posted_label: posted, applicants: apps, easy_apply: easy, work_mode: /remote/i.test(mode) ? 'remote' : /hybrid/i.test(mode) ? 'hybrid' : /on-?site/i.test(mode) ? 'onsite' : '' };
      },
      cards: () => {
        const out = new Map();
        document.querySelectorAll('[data-occludable-job-id], [data-job-id], .base-card, [data-entity-urn*="jobPosting"]').forEach(el => {
          let id = el.getAttribute('data-occludable-job-id') || el.getAttribute('data-job-id');
          const a = el.querySelector('a[href*="/jobs/view/"]');
          if ((!id || !/^\d+$/.test(id)) && a) { const m = a.href.match(/\/jobs\/view\/(?:[^/?]*?-)?(\d{6,})/); id = m && m[1]; }
          if (!id) { const m = (el.getAttribute('data-entity-urn') || '').match(/(\d{6,})/); id = m && m[1]; }
          if (!id || !/^\d+$/.test(id) || out.has(id)) return;
          const txt = T(el);
          out.set(id, {
            url: `https://www.linkedin.com/jobs/view/${id}/`,
            title: cleanTitle(T(q(el, ['.job-card-list__title--link', '.job-card-list__title', '.artdeco-entity-lockup__title', '.base-search-card__title', 'a[href*="/jobs/view/"]']))),
            company: firstLine(T(q(el, ['.artdeco-entity-lockup__subtitle', '.job-card-container__primary-description', '.base-search-card__subtitle']))),
            location: firstLine(T(q(el, ['.job-card-container__metadata-wrapper li', '.artdeco-entity-lockup__caption', '.job-search-card__location']))),
            posted_label: timeLabel(el), easy_apply: /Easy Apply/i.test(txt),
            applicants: (txt.match(/(Over\s+)?[\d,]+\s+applicants/i) || [''])[0],
          });
        });
        document.querySelectorAll('a[href*="/jobs/view/"]').forEach(a => {
          const m = a.href.match(/\/jobs\/view\/(?:[^/?]*?-)?(\d{6,})/);
          if (m && !out.has(m[1])) out.set(m[1], { url: `https://www.linkedin.com/jobs/view/${m[1]}/`, title: cleanTitle(T(a)) });
        });
        return [...out.values()];
      },
    },
    {
      id: 'indeed', host: /(^|\.)indeed\.[a-z.]+$/,
      isDetail: () => !!document.querySelector('#jobDescriptionText'),
      detailUrl: () => {
        const u = new URL(location.href), jk = u.searchParams.get('jk') || u.searchParams.get('vjk');
        return jk ? `${location.origin}/viewjob?jk=${jk}` : location.href.split('#')[0];
      },
      title: ['[data-testid="jobsearch-JobInfoHeader-title"]', 'h1.jobsearch-JobInfoHeader-title', '.jobsearch-JobInfoHeader-title', 'h2.jobsearch-JobInfoHeader-title', 'h1'],
      company: ['[data-testid="inlineHeader-companyName"]', '[data-company-name="true"]', '.jobsearch-CompanyInfoContainer a', '.jobsearch-InlineCompanyRating div'],
      location: ['[data-testid="inlineHeader-companyLocation"]', '[data-testid="job-location"]', '[data-testid="jobsearch-JobInfoHeader-companyLocation"]', '#jobLocationText'],
      desc: ['#jobDescriptionText'],
      extra: () => ({ easy_apply: /easily apply|apply now/i.test(T(q(document, ['#indeedApplyButton', '.jobsearch-IndeedApplyButton-newDesign', '#applyButtonLinkContainer']))) && !!document.querySelector('#indeedApplyButton, .jobsearch-IndeedApplyButton-newDesign') }),
      cards: () => {
        const out = new Map();
        document.querySelectorAll('[data-jk]').forEach(el => {
          const jk = el.getAttribute('data-jk');
          if (!jk || out.has(jk)) return;
          const card = el.closest('.job_seen_beacon, .cardOutline, li, td') || el;
          const txt = T(card);
          out.set(jk, {
            url: `${location.origin}/viewjob?jk=${jk}`,
            title: firstLine(T(q(card, ['h2.jobTitle span[title]', '[id^="jobTitle-"]', 'h2.jobTitle', 'h2 a span', 'a[data-jk]']))),
            company: firstLine(T(q(card, ['[data-testid="company-name"]', '.companyName', '.company_location span']))),
            location: firstLine(T(q(card, ['[data-testid="text-location"]', '.companyLocation']))),
            posted_label: firstLine(T(q(card, ['[data-testid="myJobsStateDate"]', '.date']))).replace(/^(Posted|Employer)\s*/i, ''),
            easy_apply: /Easily apply/i.test(txt),
          });
        });
        return [...out.values()];
      },
    },
    {
      id: 'rozee', host: /(^|\.)rozee\.pk$/,
      isDetail: () => /-\d{5,}\/?$/.test(location.pathname) && !!(ldJob() || document.querySelector('h1')),
      detailUrl: () => location.origin + location.pathname.replace(/\/$/, ''),
      title: ['.jbody h1', '.job-dtl h1', 'h1'],
      company: ['.jbody .cname', '.cname a', '.cname', '.company-name', 'h2 a[href*="company"]'],
      location: ['.jbody .loc', '.job-dtl .loc', '[class*="location"]'],
      desc: ['.jblk', '.jcnt', '.job-description', '.jdesc', '.job-dtl', '[class*="jobDescription"]'],
      extra: () => ({}),
      cards: () => {
        const out = new Map();
        document.querySelectorAll('a[href]').forEach(a => {
          const m = a.href.match(/^https?:\/\/(?:www\.)?rozee\.pk\/([^?#]*?-(\d{5,}))\/?(?:[?#]|$)/);
          if (!m || out.has(m[2]) || /company|employer|login|signup/i.test(m[1])) return;
          const card = a.closest('.job, .jlist, li, article, .card, [class*="job"]') || a.parentElement;
          const title = firstLine(T(q(card, ['h3', 'h2', '.jtitle', 'bdi'])) || T(a));
          if (!title || title.length < 3) return;
          const [co, place] = splitCo(firstLine(T(q(card, ['.cname', '.company', '[class*="company"]']))));
          out.set(m[2], {
            url: `https://www.rozee.pk/${m[1]}`, title, company: co,
            location: firstLine(T(q(card, ['.loc', '[class*="loc"]', '[class*="city"]']))) || place,
            posted_label: firstLine(T(q(card, ['.date', '[class*="date"]', '[class*="posted"]']))),
          });
        });
        return [...out.values()];
      },
    },
  ];

  const adapter = () => ADAPTERS.find(a => a.host.test(location.hostname));

  function ldJob() {
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
      let d; try { d = JSON.parse(s.textContent); } catch (_) { continue; }
      const stack = Array.isArray(d) ? [...d] : [d];
      while (stack.length) {
        const x = stack.pop();
        if (!x || typeof x !== 'object') continue;
        if (Array.isArray(x)) { stack.push(...x); continue; }
        if (x['@graph']) stack.push(...[].concat(x['@graph']));
        const t = x['@type'];
        if (t === 'JobPosting' || (Array.isArray(t) && t.includes('JobPosting'))) return x;
      }
    }
    return null;
  }
  const htmlText = html => { const d = document.createElement('div'); d.innerHTML = html || ''; return T(d) || d.textContent || ''; };
  function ldLocation(j) {
    const locs = [].concat(j.jobLocation || []);
    const parts = locs.map(l => { const a = (l && l.address) || {}; return [a.addressLocality, a.addressRegion, a.addressCountry].filter(x => typeof x === 'string').join(', '); });
    if (j.jobLocationType) parts.push(String(j.jobLocationType));
    return parts.filter(Boolean).join('; ');
  }
  function largestBlock() {
    // Score every ancestor by the paragraph / list / heading text it holds (forms, nav and footers ignored),
    // then take the deepest block holding at least 60% of it: the description, not a sidebar or one section.
    const skip = 'form, nav, header, footer, aside, [role=navigation], [aria-hidden=true], script, style, noscript';
    const parts = [...document.querySelectorAll('p, li, h2, h3, h4, dd, td, pre, div > span, div > strong')]
      .filter(e => !e.closest(skip) && (e.innerText || '').trim().length > 25 && !e.querySelector('p, li'));
    const total = parts.reduce((n, e) => n + e.innerText.length, 0);
    if (total < 300) return null;
    const score = new Map();
    parts.forEach(e => { const n = e.innerText.length; for (let a = e.parentElement; a && a !== document.documentElement; a = a.parentElement) score.set(a, (score.get(a) || 0) + n); });
    let best = null, bestLen = Infinity;
    score.forEach((v, el) => { const len = (el.innerText || '').length; if (v >= total * 0.6 && len < bestLen && !el.closest(skip)) { best = el; bestLen = len; } });
    return best;
  }
  const BLOCK_RE = /^(just a moment|attention required|security check|blocked|access denied|verify you are human|checking your browser)/i;
  const isBlocked = () => BLOCK_RE.test(document.title.trim()) || !!document.querySelector('#challenge-form, #cf-challenge-running, .cf-turnstile, #px-captcha');
  const isLogin = () => /authwall|\/login|\/signup|\/checkpoint/.test(location.pathname + location.search) || /^(LinkedIn: )?(Log In|Sign Up|Sign in)/i.test(document.title);

  function readJob() {
    if (isBlocked()) return { url: location.href.split('#')[0], blocked: true, text: '', title: document.title };
    const ad = adapter();
    let title = '', company = '', loc = '', text = '', extra = {}, fallback = false;
    const health = {};
    if (ad && ad.isDetail()) {
      title = cleanTitle(T(q(document, ad.title)));
      company = firstLine(T(q(document, ad.company)));
      loc = firstLine(T(q(document, ad.location)));
      text = T(q(document, ad.desc));
      try { extra = ad.extra() || {}; } catch (_) {}
      if (ad.id === 'rozee') { const [co, place] = splitCo(company); company = co; loc = loc || place; }
      Object.assign(health, { title: !!title, company: !!company, description: text.length >= 200 });
    }
    const ld = ldJob();
    if (ld) {
      title = title || cleanTitle(htmlText(ld.title));
      company = company || (ld.hiringOrganization && (ld.hiringOrganization.name || '')) || '';
      loc = loc || ldLocation(ld);
      if (text.length < 200) text = htmlText(ld.description);
      if (!extra.posted_label && ld.datePosted) extra.posted_label = String(ld.datePosted);
    }
    if (text.length < 200) { const b = largestBlock(); if (b) { text = T(b); fallback = true; } }
    if (!title) { const h1 = document.querySelector('h1'); title = cleanTitle(T(h1)) || cleanTitle((document.querySelector('meta[property="og:title"]') || {}).content || '') || cleanTitle(document.title.split(/[|–]| - /)[0]); }
    if (!company) {   // e.g. "Job Application for X at Acme", "X - Acme | Careers", og:site_name
      const m = document.title.match(/\bat\s+([^|–-]+?)\s*(?:[|–-]|$)/);
      company = (m && m[1].trim()) || ((document.querySelector('meta[property="og:site_name"]') || {}).content || '');
    }
    return {
      url: ad && ad.isDetail() ? ad.detailUrl() : location.href.split('#')[0],
      title, company, location: loc, text: text.slice(0, 20000), ...extra,
      adapter: ad ? ad.id : 'generic', health: ad ? { ...health, fallback } : { fallback: true },
    };
  }

  async function scrollList() {
    const first = document.querySelector('[data-occludable-job-id], [data-job-id], [data-jk], .base-card, a[href*="/jobs/view/"]');
    let box = first;
    while (box && box !== document.body) {
      const st = getComputedStyle(box);
      if (/(auto|scroll)/.test(st.overflowY) && box.scrollHeight > box.clientHeight + 50) break;
      box = box.parentElement;
    }
    const target = box && box !== document.body ? box : document.scrollingElement;
    for (let i = 0; i < 30; i++) {
      const before = target.scrollTop;
      target.scrollBy(0, 650);
      await sleep(300 + Math.random() * 250);
      if (Math.abs(target.scrollTop - before) < 5) break;
    }
  }

  async function collect() {
    if (isBlocked()) return { error: 'This site is showing a bot check / security page. Solve it (or reload), then scan again.' };
    if (isLogin()) return { error: 'This page is a login page. Log in to the site in this browser, open a job search, then scan again.' };
    const ad = adapter();
    if (ad) await scrollList();
    let items = ad ? ad.cards() : [];
    const health = { adapter: ad ? ad.id : 'generic', cards: items.length };
    const detail = (!ad || ad.isDetail()) ? readJob() : null;
    if (!items.length && detail && detail.text.length >= 200) items = [];
    return { items, detail: detail && detail.text.length >= 200 ? detail : null, adapter: health.adapter, health, page: location.href };
  }

  window.__cvtRead = readJob;
  chrome.runtime.onMessage.addListener((msg, _s, reply) => {
    if (msg.type === 'collect') { collect().then(reply, e => reply({ error: String(e) })); return true; }
    if (msg.type === 'read') { reply(readJob()); return false; }
    return false;
  });

  // Passive mode: when you open a job, send it once (the background checks the "passive" setting).
  const sent = new Set();
  let lastUrl = '';
  async function checkPassive() {
    const ad = adapter();
    if (!ad || location.href === lastUrl) return;
    lastUrl = location.href;
    if (!ad.isDetail()) return;
    await sleep(2500);
    const job = readJob();
    if (job.text.length < 200 || sent.has(job.url)) return;
    sent.add(job.url);
    try { chrome.runtime.sendMessage({ type: 'passive', job }); } catch (_) {}
  }
  setInterval(checkPassive, 1500);
  checkPassive();
})();
