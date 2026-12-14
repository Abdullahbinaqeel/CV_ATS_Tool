// Sur Mesure themes. Runs in <head> before the page paints, so there is no flash of the wrong colours.
// - Every visit starts with a random theme (never the same one twice in a row), unless the user picked a default.
// - Appearance: Light, Dark or Auto (follows Windows). Saved in this browser only.
(function () {
  var THEMES = [
    { id: 'ocean', style: 'Clean', name: 'Ocean', sw: 'linear-gradient(135deg,#1877f2,#00b2ff)' },
    { id: 'sunset', style: 'Glass', name: 'Sunset', sw: 'linear-gradient(135deg,#f58529,#dd2a7b 55%,#8134af)' },
    { id: 'emerald', style: 'Bold', name: 'Emerald', sw: 'linear-gradient(135deg,#1ed760,#14833c)' },
    { id: 'crimson', style: 'Cinema', name: 'Crimson', sw: 'linear-gradient(135deg,#ff3d47,#b20710 70%,#141414)' },
    { id: 'graphite', style: 'Minimal', name: 'Graphite', sw: 'linear-gradient(135deg,#0f1419,#536471 60%,#e7e9ea)' },
    { id: 'violet', style: 'Dreamy', name: 'Violet', sw: 'linear-gradient(135deg,#7c3aed,#c026d3)' },
    { id: 'aurora', style: 'Flow', name: 'Aurora', sw: 'linear-gradient(135deg,#06b6d4,#3b82f6 50%,#6366f1)' },
  ];
  var ls = window.localStorage, root = document.documentElement;
  var ids = THEMES.map(function (t) { return t.id; });
  var mode = ls.getItem('cvt-mode') || ls.getItem('cvt-theme') || 'auto';     // cvt-theme: the old light/dark switch
  var def = ls.getItem('cvt-palette-default') || 'random';
  if (def !== 'random' && ids.indexOf(def) < 0) def = 'random';
  function pickRandom() {
    var last = ls.getItem('cvt-palette-last'), pool = ids.filter(function (i) { return i !== last; });
    return pool[Math.floor(Math.random() * pool.length)];
  }
  var pal = def === 'random' ? pickRandom() : def;
  var dark = window.matchMedia ? matchMedia('(prefers-color-scheme: dark)') : null;
  function resolved() { return mode === 'auto' ? (dark && dark.matches ? 'dark' : 'light') : mode; }
  function apply() {
    root.dataset.theme = resolved();
    root.dataset.palette = pal;
    ls.setItem('cvt-palette-last', pal);
    var m = document.querySelector('meta[name=theme-color]');
    if (m) m.content = getComputedStyle(root).getPropertyValue('--card').trim() || '#fff';
    draw();
  }
  if (dark && dark.addEventListener) dark.addEventListener('change', function () { if (mode === 'auto') apply(); });

  var nameOf = function (id) { var t = THEMES.filter(function (t) { return t.id === id; })[0]; return t ? t.name + ' · ' + t.style : id; };
  var API = window.CVT_THEME = {
    themes: THEMES,
    get: function () { return { palette: pal, mode: mode, theme: resolved(), def: def }; },
    setPalette: function (id) { pal = id; if (def !== 'random') { def = id; ls.setItem('cvt-palette-default', id); } apply(); },
    setMode: function (m) { mode = m === 'system' ? 'auto' : m; ls.setItem('cvt-mode', mode); ls.setItem('cvt-theme', resolved()); apply(); },
    setDefault: function (v) { def = v === 'random' ? 'random' : pal; ls.setItem('cvt-palette-default', def); draw(); },
    surprise: function () { pal = pickRandom(); apply(); },
    toggle: function () { var p = document.getElementById('thPop'); if (p) { p.classList.toggle('hidden'); draw(); } },
  };

  // ---- the theme menu (built once the page exists)
  function draw() {
    var pop = document.getElementById('thPop'); if (!pop) return;
    pop.querySelectorAll('.th-card').forEach(function (b) { b.classList.toggle('on', b.dataset.id === pal); });
    pop.querySelectorAll('.th-seg button').forEach(function (b) { b.classList.toggle('on', b.dataset.m === mode); });
    pop.querySelector('input[value=random]').checked = def === 'random';
    pop.querySelector('input[value=fixed]').checked = def !== 'random';
    pop.querySelector('#thCur').textContent = nameOf(pal);
  }
  function build() {
    var btn = document.getElementById('themeBtn'); if (!btn) return;
    btn.title = 'Theme';
    btn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a9 9 0 1 0 0 18c1.1 0 1.7-.8 1.7-1.7 0-.5-.2-.9-.5-1.2-.3-.3-.5-.7-.5-1.2 0-.9.8-1.7 1.7-1.7H16a5 5 0 0 0 5-5c0-3.9-4-7.2-9-7.2z"/><circle cx="7.5" cy="11" r="1.2" fill="currentColor"/><circle cx="10.5" cy="7.5" r="1.2" fill="currentColor"/><circle cx="15" cy="7.5" r="1.2" fill="currentColor"/></svg>';
    var wrap = document.createElement('div'); wrap.className = 'thwrap';
    btn.parentNode.insertBefore(wrap, btn); wrap.appendChild(btn);
    var pop = document.createElement('div'); pop.className = 'thpop hidden'; pop.id = 'thPop';
    pop.innerHTML = '<div class="th-h">Theme</div><div class="th-grid">' +
      THEMES.map(function (t) { return '<button class="th-card" data-id="' + t.id + '"><i style="background:' + t.sw + '"></i>' + t.name + '<small>' + t.style + '</small></button>'; }).join('') +
      '<button class="th-card rand" data-id="__random" title="Pick another random theme"><i></i>Shuffle<small>Random</small></button></div>' +
      '<div class="th-h">Appearance</div><div class="th-seg"><button data-m="light">Light</button><button data-m="dark">Dark</button><button data-m="auto">Auto</button></div>' +
      '<div class="th-h">When Sur Mesure opens</div>' +
      '<label class="th-opt"><input type="radio" name="thdef" value="random"><span>Surprise me<small>A different random theme every time</small></span></label>' +
      '<label class="th-opt"><input type="radio" name="thdef" value="fixed"><span>Always use <b id="thCur"></b><small>Pick a theme above to change it</small></span></label>';
    wrap.appendChild(pop);
    btn.onclick = function (e) { e.stopPropagation(); API.toggle(); };
    pop.onclick = function (e) { e.stopPropagation(); };
    pop.querySelectorAll('.th-card').forEach(function (b) {
      b.onclick = function () { if (b.dataset.id === '__random') API.surprise(); else API.setPalette(b.dataset.id); };
    });
    pop.querySelectorAll('.th-seg button').forEach(function (b) { b.onclick = function () { API.setMode(b.dataset.m); }; });
    pop.querySelectorAll('input[name=thdef]').forEach(function (r) { r.onchange = function () { API.setDefault(r.value); }; });
    document.addEventListener('click', function () { pop.classList.add('hidden'); });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') pop.classList.add('hidden'); });
    draw();
    if (def === 'random') toast();
  }
  function toast() {      // tells the user which theme they got today, and where to change it
    var t = document.createElement('div'); t.className = 'th-toast';
    t.innerHTML = '<i></i><span>Today\'s theme: <b>' + nameOf(pal) + '</b></span><button>Change</button>';
    document.body.appendChild(t);
    t.querySelector('button').onclick = function (e) { e.stopPropagation(); API.toggle(); t.remove(); };
    setTimeout(function () { t.classList.add('out'); setTimeout(function () { t.remove(); }, 450); }, 4200);
  }
  apply();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', build); else build();
})();
