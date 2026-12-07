/* Framed: Shows tab.
   Loaded after the inline script in index.html and uses its globals ($, esc, toast, postJSON, openOverlay,
   closeOverlay, formatBytes, state, overlayStack, isAppFullscreen). Everything else lives in this file.
   Talks to the /api/shows/* routes in shows.py. */
(() => {
"use strict";

const STORE = 'framed.shows.v1';
const S = {
  tab: 'films', shows: [], loaded: false, loading: false, rootOnline: true, root: '', rev: -1,
  q: '', status: 'all', genre: 'all', primary: 'title_asc', secondary: 'none',
  detailId: null, detail: null, season: null,
  wasUpdating: false, conf: {}, busy: false
};
try { Object.assign(S, JSON.parse(localStorage.getItem(STORE) || '{}')); } catch (e) {}
S.detailId = null; S.detail = null; S.loading = false;
if (S.status !== 'all' && S.status !== 'needs_match') S.status = 'all';
// older versions stored a single sort name
{ const old = { title: 'title_asc', added: 'added_desc', rating: 'rating_desc', year: 'year_desc' }[(JSON.parse(localStorage.getItem(STORE) || '{}')).sort];
  if (old && S.primary === 'title_asc') S.primary = old; }
const save = () => { try { localStorage.setItem(STORE, JSON.stringify({ tab: S.tab, status: S.status, genre: S.genre, primary: S.primary, secondary: S.secondary })); } catch (e) {} };

/* Sort menu model: the same two-level menu as Films ("Sort by" / "Then by"). `field` stops the second level
   repeating the first one. Every comparator falls back to the title so the order is always stable. */
const SORT_OPTIONS = [
  { key: 'title_asc',     label: 'Title A–Z',      field: 'title' },
  { key: 'title_desc',    label: 'Title Z–A',      field: 'title' },
  { key: 'added_desc',    label: 'Recently added', field: 'added' },
  { key: 'rating_desc',   label: 'Highest rated',  field: 'rating' },
  { key: 'year_desc',     label: 'Newest release', field: 'year' },
  { key: 'year_asc',      label: 'Oldest release', field: 'year' },
  { key: 'episodes_desc', label: 'Most episodes',  field: 'episodes' },
  { key: 'duration_asc',  label: 'Shortest',       field: 'duration' },
  { key: 'duration_desc', label: 'Longest',        field: 'duration' },
  { key: 'size_desc',     label: 'Largest',        field: 'size' }
];
const SORT_LABELS = Object.fromEntries(SORT_OPTIONS.map(o => [o.key, o.label]));
const sortField = k => (SORT_OPTIONS.find(o => o.key === k) || {}).field || null;
if (!SORT_LABELS[S.primary]) S.primary = 'title_asc';
if (S.secondary !== 'none' && !SORT_LABELS[S.secondary]) S.secondary = 'none';
const STATUS_FILTERS = { all: 'All shows', needs_match: 'Needs match' };   // only reachable through the "Review" banner

/* ---------- small helpers ---------- */
const pad2 = n => String(n).padStart(2, '0');
const epCode = (s, e, end) => `S${pad2(s)}E${pad2(e)}` + (end && end > e ? `–E${pad2(end)}` : '');
const epShort = (e, end) => `E${pad2(e)}` + (end && end > e ? `–${pad2(end)}` : '');
function fmtDate(d) {
  if (!d) return '';
  const t = new Date(d + 'T00:00:00');
  return isNaN(t) ? d : t.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}
const plural = (n, w, p) => `${n} ${n === 1 ? w : (p || w + 's')}`;
const seasonName = s => (s === 0 ? 'Specials' : `Season ${s}`);
const cmp = (a, b) => (typeof collator !== 'undefined' ? collator : new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })).compare(a, b);
const keyOf = t => (typeof sortKey === 'function' ? sortKey(t) : String(t).toLowerCase());
const IC = {
  play: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>',
  check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>',
  trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>',
  restart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>',
  refresh: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M23 4v6h-6"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>',
  folder: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
  search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>'
};
const api = {
  get: async url => { const r = await fetch(url); if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); },
  post: (url, body) => postJSON(url, body)
};
const artUrl = (s, kind) => `/api/shows/art/${s.tmdb_id}/${kind}?v=${s.has_poster ? 1 : 0}`;

/* ---------- classify a show for filters and labels ---------- */
function classify(s) {
  return s.match_state === 'needs_match' ? 'needs_match' : 'other';
}
function subline(s) {
  if (classify(s) === 'needs_match') return ['Needs a TMDB match', 'warn'];
  return [plural(s.files_present, 'episode') + ' on disk', ''];
}

/* ====================================================================== */
/* Sort menu: a copy of the Films one (same markup, same classes, same placement)   */
/* ====================================================================== */
const CHECK_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12l5 5 9-10"/></svg>';
function buildSortPop() {
  const pop = $('sortPop').cloneNode(true);          // built from the Films panel so the two can never drift apart
  pop.id = 'shows-sort-pop'; pop.setAttribute('aria-label', 'Sort shows'); pop.hidden = true;
  pop.querySelectorAll('[id]').forEach(el => { el.id = el.id.replace(/^sort/, 'shows-sort-').replace('shows-sort-Primary', 'shows-sort-primary').replace('shows-sort-Secondary', 'shows-sort-secondary').replace('shows-sort-Reset', 'shows-sort-reset'); });
  document.body.appendChild(pop);
}
function renderSortMenu() {
  const row = (o, selected, disabled, group) =>
    `<button class="sort-row" type="button" data-group="${group}" data-key="${o.key}" aria-pressed="${selected}"${disabled ? ' disabled' : ''}><span>${esc(o.label)}</span>${CHECK_SVG}</button>`;
  $('shows-sort-primaryList').innerHTML = SORT_OPTIONS.map(o => row(o, o.key === S.primary, false, 'primary')).join('');
  const pf = sortField(S.primary);
  $('shows-sort-secondaryList').innerHTML =
    row({ key: 'none', label: 'None' }, S.secondary === 'none', false, 'secondary') +
    SORT_OPTIONS.map(o => row(o, o.key === S.secondary, o.field === pf, 'secondary')).join('');
}
function updateSortUI() {
  const custom = S.primary !== 'title_asc' || S.secondary !== 'none';
  const first = SORT_LABELS[S.primary] || SORT_LABELS.title_asc;
  $('shows-sort-label').textContent = S.secondary !== 'none' ? `${first} · ${SORT_LABELS[S.secondary] || ''}` : first;
  $('shows-sort-btn').classList.toggle('is-active', custom);
  $('shows-sort-reset').style.visibility = custom ? 'visible' : 'hidden';
  if (!$('shows-sort-pop').hidden) renderSortMenu();
}
function openSort() {
  renderSortMenu();
  const pop = $('shows-sort-pop'), r = $('shows-sort-btn').getBoundingClientRect();
  pop.hidden = false;
  pop.style.top = Math.round(r.bottom + 8) + 'px';
  pop.style.right = Math.max(12, Math.round(window.innerWidth - r.right)) + 'px';
  $('shows-sort-btn').setAttribute('aria-expanded', 'true');
}
function closeSort() {
  if ($('shows-sort-pop').hidden) return;
  $('shows-sort-pop').hidden = true;
  $('shows-sort-btn').setAttribute('aria-expanded', 'false');
}
function wireSort() {
  $('shows-sort-btn').addEventListener('click', () => ($('shows-sort-pop').hidden ? openSort() : closeSort()));
  document.addEventListener('pointerdown', e => {
    if (!$('shows-sort-pop').hidden && !$('shows-sort-pop').contains(e.target) && !$('shows-sort-btn').contains(e.target)) closeSort();
  });
  window.addEventListener('resize', closeSort);
  $('shows-sort-pop').addEventListener('click', e => {
    const b = e.target.closest('.sort-row');
    if (!b || b.disabled) return;
    if (b.dataset.group === 'primary') {
      S.primary = b.dataset.key;
      if (S.secondary !== 'none' && (S.secondary === S.primary || sortField(S.secondary) === sortField(S.primary))) S.secondary = 'none';
    } else {
      S.secondary = b.dataset.key;
    }
    save(); renderShows();
  });
  $('shows-sort-reset').addEventListener('click', () => { S.primary = 'title_asc'; S.secondary = 'none'; save(); renderShows(); });
}

/* ====================================================================== */
/* DOM that the Shows tab adds to index.html                               */
/* ====================================================================== */
function inject() {
  // tab switch
  const seg = document.createElement('div');
  seg.className = 'seg'; seg.id = 'tabSeg'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'Library section');
  seg.innerHTML = '<button type="button" data-tab="films">Films</button><button type="button" data-tab="shows">Shows</button>';
  document.querySelector('.nav-left').appendChild(seg);
  seg.addEventListener('click', e => { const b = e.target.closest('button[data-tab]'); if (b) setTab(b.dataset.tab); });

  // nav controls
  const nav = document.createElement('div');
  nav.id = 'shows-nav-controls'; nav.className = 'control-group'; nav.style.display = 'none';
  nav.innerHTML = `
    <div class="search-wrap">${IC.search}
      <input type="text" id="shows-search" class="search-box" placeholder="Search  /" aria-label="Search shows">
      <button class="search-clear" id="shows-search-clear" aria-label="Clear search">&times;</button>
    </div>
    <select id="shows-genre" aria-label="Filter by genre"><option value="all">All genres</option></select>
    <div class="nav-divider"></div>
    <button class="sort-btn" id="shows-sort-btn" type="button" aria-haspopup="dialog" aria-expanded="false" aria-controls="shows-sort-pop" aria-label="Sort shows">
      <span id="shows-sort-label">Title A–Z</span>
    </button>
    <div class="nav-divider"></div>`;
  $('library-nav-controls').after(nav);
  // active-filter chips, like the Films toolbar has
  $('navFilters').insertAdjacentHTML('beforeend', '<div class="chips" id="shows-chips"></div>');
  buildSortPop();
  $('shows-chips').addEventListener('click', e => {
    const key = e.target.dataset.clear; if (!key) return;
    if (key === 'search' || key === 'all') { S.q = ''; $('shows-search').value = ''; }
    if (key === 'genre' || key === 'all') S.genre = 'all';
    if (key === 'status' || key === 'all') S.status = 'all';
    save(); renderShows();
  });

  // main view and status pill
  const view = document.createElement('div');
  view.id = 'shows-view'; view.style.display = 'none';
  document.querySelector('.main-content').appendChild(view);
  const sb = document.createElement('div');
  sb.className = 'statusbar'; sb.id = 'shows-statusbar'; sb.hidden = true; sb.setAttribute('role', 'status');
  document.body.appendChild(sb);

  // modals
  document.body.insertAdjacentHTML('beforeend', `
  <div class="modal" id="show-modal" role="dialog" aria-modal="true" aria-label="Show details">
    <div class="modal-content" id="show-content">
      <div class="modal-toolbar">
        <div></div>
        <div>
          <button class="tool-btn" id="sh-refresh-btn" data-act="refresh" aria-label="Refresh metadata">
            <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M23 4v6h-6"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
          </button>
          <button class="tool-btn" data-act="close" aria-label="Close">
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M4 4l16 16"/><path d="M20 4L4 20"/></svg>
          </button>
        </div>
      </div>
      <div class="modal-banner-container"><img class="modal-banner-img" id="sh-banner" src="" alt=""></div>
      <div class="modal-scroll-area" id="sh-scroll" tabindex="-1">
        <div class="modal-hero" id="sh-hero"></div>
        <hr class="modal-divider">
        <div class="related-sections-container" id="sh-rows"></div>
      </div>
    </div>
  </div>
  <div class="modal" id="show-delete-modal" role="alertdialog" aria-modal="true" aria-labelledby="sh-del-title">
    <div class="confirm-content" style="width:520px">
      <h2 id="sh-del-title"></h2>
      <div id="sh-del-body" style="display:flex;flex-direction:column;gap:12px"></div>
      <div class="confirm-actions">
        <button class="btn-pill" id="sh-del-cancel" type="button">Cancel</button>
        <button class="btn-pill btn-danger" id="sh-del-ok" type="button">Delete permanently</button>
      </div>
    </div>
  </div>
  <div class="modal" id="shows-random-modal" role="dialog" aria-modal="true" aria-label="Random show">
    <div class="settings-content">
      <h2>Surprise me</h2>
      <div class="settings-sub">Pick a random show from what you have downloaded, within these limits.</div>
      <label class="settings-label" for="sr-genre">Genre</label>
      <select class="settings-input" id="sr-genre"><option value="any">Any genre</option></select>
      <div style="display:flex;gap:14px">
        <div style="flex:1"><label class="settings-label" for="sr-min-len">Min length downloaded</label><select class="settings-input" id="sr-min-len"></select></div>
        <div style="flex:1"><label class="settings-label" for="sr-max-len">Max length downloaded</label><select class="settings-input" id="sr-max-len"></select></div>
      </div>
      <div style="display:flex;gap:14px">
        <div style="flex:1"><label class="settings-label" for="sr-min-score">Min score</label><select class="settings-input" id="sr-min-score"></select></div>
        <div style="flex:1"><label class="settings-label" for="sr-max-score">Max score</label><select class="settings-input" id="sr-max-score"></select></div>
      </div>
      <div style="display:flex;gap:12px;justify-content:flex-end;margin-top:4px">
        <button class="settings-btn" id="sr-cancel" type="button">Cancel</button>
        <button class="settings-btn settings-btn-primary" id="sr-go" type="button">Roll 🎲</button>
      </div>
    </div>
  </div>
  <div class="modal" id="show-match-modal" role="dialog" aria-modal="true" aria-label="Fix match">
    <div class="settings-content">
      <h2>Fix match</h2>
      <div class="settings-sub" id="sh-match-sub">Search TMDB and pick the right show.</div>
      <div style="display:flex;gap:10px;margin-bottom:6px">
        <input type="text" class="settings-input" id="sh-match-input" style="margin-bottom:0;font-family:inherit" placeholder="Show title">
        <button class="settings-btn settings-btn-primary" id="sh-match-go" type="button">Search</button>
      </div>
      <div class="sh-match-results" id="sh-match-results"></div>
      <div style="display:flex;justify-content:flex-end"><button class="settings-btn" id="sh-match-cancel" type="button">Close</button></div>
    </div>
  </div>`);
  ['show-modal', 'show-delete-modal', 'show-match-modal', 'shows-random-modal'].forEach(id =>
    $(id).addEventListener('click', e => { if (e.target === $(id)) closeOverlay(id); }));
  $('sh-match-cancel').addEventListener('click', () => closeOverlay('show-match-modal'));
}

/* Settings hooks: index.html's readSettingsForm() spreads this in. */
window.showsSettingsForm = () => ({
  SHOWS_DIR: $('config-shows-dir').value.trim()
});
async function fillSettings() {
  try {
    const c = await api.get('/api/config');
    S.conf = c;
    labelHome();
    $('config-shows-dir').value = c.SHOWS_DIR || '';
    const cnt = $('shows-count-display');
    if (cnt) {
      let n = S.loaded ? S.shows.length : null;
      if (n === null) { try { n = (await api.get('/api/shows')).shows.length; } catch (e) {} }
      cnt.textContent = n === null ? '' : `${n} show${n === 1 ? '' : 's'}`;
    }
  } catch (e) {}
}

/* ====================================================================== */
/* Tab switching                                                           */
/* ====================================================================== */
function setTab(tab) {
  if (tab === S.tab && document.body.classList.contains('shows-mode') === (tab === 'shows')) { syncTab(); return; }
  if (tab === 'shows' && typeof state !== 'undefined' && state.view === 'discover' && typeof toggleMainView === 'function') toggleMainView();
  S.tab = tab; save(); syncTab();
  if (tab === 'shows') { if (!S.loaded) loadShows(); else renderShows(); poll(); }
  else if (typeof buildRail === 'function') { buildRail(); if (typeof renderStatus === 'function') renderStatus(); }
}
function syncTab() {
  const on = S.tab === 'shows';
  document.body.classList.toggle('shows-mode', on);
  $('tabSeg').querySelectorAll('button').forEach(b => b.classList.toggle('active', b.dataset.tab === S.tab));
  $('shows-view').style.display = on ? 'block' : 'none';
  $('shows-nav-controls').style.display = on ? 'flex' : 'none';
  $('shows-statusbar').hidden = !on;
  labelHome();
  $('randomBtn').setAttribute('aria-label', on ? 'Pick a random show' : 'Pick a random film');
  if (typeof syncNavHeight === 'function') syncNavHeight();
  if (on) { window.scrollTo(0, 0); }
}

/* The path next to the logo names the folder of the active tab. */
function labelHome() {
  const b = $('homeBtn'); if (!b) return;
  if (S.tab === 'shows') b.textContent = (S.root || S.conf.SHOWS_DIR || '').trim() || 'Shows';
  else if (typeof appConf !== 'undefined') b.textContent = appConf.FILMS_DIR || 'Framed';
}

/* ====================================================================== */
/* Loading                                                                 */
/* ====================================================================== */
async function loadShows() {
  if (S.loading) return;
  S.loading = true;
  if (!S.loaded) $('shows-view').innerHTML = '<div class="grid">' + Array.from({ length: 12 }, () => '<div class="skeleton" style="aspect-ratio:2/3"></div>').join('') + '</div>';
  try {
    const d = await api.get('/api/shows');
    S.shows = d.shows || []; S.rootOnline = d.root_online !== false; S.root = d.root || ''; S.rev = d.rev; S.loaded = true;
    labelHome();
    fillGenres();
  } catch (e) {
    if (!S.loaded) $('shows-view').innerHTML = '<div class="empty-state"><div class="em-icon">⚠</div><h3>Could not load shows</h3><p>The app backend did not answer. Try again in a moment.</p></div>';
  } finally { S.loading = false; }
  if (S.tab === 'shows') renderShows();
}
function fillGenres() {
  const set = new Set();
  S.shows.forEach(s => ((s.metadata || {}).genres || []).forEach(g => set.add(g)));
  const sel = $('shows-genre');
  sel.innerHTML = '<option value="all">All genres</option>' + [...set].sort(cmp).map(g => `<option value="${esc(g)}">${esc(g)}</option>`).join('');
  if (S.genre !== 'all' && !set.has(S.genre)) S.genre = 'all';
  sel.value = S.genre;
}

/* ====================================================================== */
/* Grid                                                                    */
/* ====================================================================== */
function visibleShows() {
  const q = S.q.trim().toLowerCase();
  let list = S.shows.filter(s => {
    if (q && !(s.title || '').toLowerCase().includes(q)) return false;
    if (S.genre !== 'all' && !((s.metadata || {}).genres || []).includes(S.genre)) return false;
    const c = classify(s);
    if (S.status === 'all') return true;
    return c === S.status;
  });
  const byTitle = (a, b) => cmp(keyOf(a.title), keyOf(b.title)) || cmp(a.title || '', b.title || '');
  const by = {
    title_asc: byTitle,
    title_desc: (a, b) => -byTitle(a, b),
    added_desc: (a, b) => (b.first_seen_at || 0) - (a.first_seen_at || 0),
    rating_desc: (a, b) => ((b.metadata || {}).rating || 0) - ((a.metadata || {}).rating || 0),
    year_desc: (a, b) => (b.year || 0) - (a.year || 0),
    year_asc: (a, b) => (a.year || 0) - (b.year || 0),
    episodes_desc: (a, b) => (b.files_present || 0) - (a.files_present || 0),
    duration_asc: (a, b) => (a.total_seconds || 0) - (b.total_seconds || 0),
    duration_desc: (b, a) => (a.total_seconds || 0) - (b.total_seconds || 0),
    size_desc: (a, b) => (b.total_size || 0) - (a.total_size || 0)
  };
  const f1 = by[S.primary] || byTitle, f2 = S.secondary !== 'none' ? by[S.secondary] : null;
  return list.sort((a, b) => f1(a, b) || (f2 ? f2(a, b) : 0) || byTitle(a, b));
}

function cardHtml(s) {
  const c = classify(s), [sub] = subline(s);
  const poster = s.has_poster && s.tmdb_id
    ? `<img class="poster" loading="lazy" alt="" src="${artUrl(s, 'poster')}" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'poster-empty',textContent:this.dataset.t}))" data-t="${esc(s.title)}">`
    : `<div class="poster-empty">${esc(s.title)}</div>`;
  // posters carry only the quality label, like film cards
  const badges = s.resolution ? [s.resolution] : [];
  // same three rows as a film card: title / year · episodes (+ tag) / genres + score
  const m = s.metadata || {};
  const metaText = [s.year || '', s.files_present ? plural(s.files_present, 'ep') : ''].filter(Boolean).join(' · ') || '\u00a0';
  const genres = m.genres || [];
  const genreStr = genres.slice(0, 2).join(', ') + (genres.length > 2 ? ' +' : '');
  const rating = m.rating ? Number(m.rating).toFixed(1) : '—';
  const tag = c === 'needs_match' ? `<span class="cc-tag sh-tag-warn" title="${esc(sub)}">Match?</span>` : '';
  const offline = !S.rootOnline;
  return `<button type="button" class="card sh-card${offline ? ' is-offline' : ''}" data-open="${s.id}" aria-label="${esc(s.title)}">
    <div class="poster-container">${poster}
      ${badges.length ? `<div class="card-badges">${badges.map(b => `<span class="badge">${esc(b)}</span>`).join('')}</div>` : ''}
    </div>
    <div class="info"><div class="title" title="${esc(s.title)}">${esc(s.title)}</div>
    <div class="meta"><span>${esc(metaText)}</span>${tag}</div>
    <div class="card-bottom"><span class="genre-text">${esc(genreStr)}</span><span class="card-rating">${rating}</span></div></div></button>`;
}

function renderShows() {
  const v = $('shows-view');
  $('shows-genre').value = S.genre;
  $('shows-search-clear').style.display = S.q ? 'block' : 'none';
  updateSortUI();
  $('shows-genre').classList.toggle('is-active', S.genre !== 'all');
  const dirSet = !!(S.root || '').trim();
  if (!dirSet && !S.shows.length) {
    v.innerHTML = `<div class="empty-state"><div class="em-icon">📺</div><h3>Add your shows folder</h3>
      <p>Open settings (⚙) and set the Shows folder, then press Rescan. Framed reads the folder without renaming or moving anything.</p></div>`;
    renderStatusPill(); return;
  }
  let html = '';
  if (dirSet && !S.rootOnline) {
    html += `<div class="sh-banner">⚠ <span>The shows folder <b>${esc(S.root)}</b> can't be reached (drive disconnected?). Showing your last scan. Nothing has been removed.</span></div>`;
  }
  const needs = S.shows.filter(s => s.match_state === 'needs_match').length;
  if (needs && S.status !== 'needs_match') {
    html += `<div class="sh-banner"><span>${plural(needs, 'show')} couldn't be matched to TMDB automatically.</span><span class="sh-spacer"></span>
      <button type="button" data-act="filter-needs">Review</button></div>`;
  }
  const list = visibleShows();
  if (!S.shows.length) {
    html += `<div class="empty-state"><div class="em-icon">📺</div><h3>No shows found yet</h3>
      <p>Nothing was found in ${esc(S.root)}. Press Rescan in settings once your downloads have finished. Partial downloads are ignored until they are complete.</p></div>`;
  } else if (!list.length) {
    html += `<div class="empty-state"><div class="em-icon">🔎</div><h3>No shows match</h3><p>Try a different search or clear the filters.</p></div>`;
  } else {
    html += `<div class="grid" id="shows-grid">${list.map(cardHtml).join('')}</div>`;
  }
  v.innerHTML = html;
  $('resultCount').textContent = '';
  renderShowChips(list);
  renderStatusPill();
}

function renderShowChips(list) {
  const chips = [];
  if (S.q) chips.push({ key: 'search', label: `<b>Search</b> ${esc(S.q)}` });
  if (S.genre !== 'all') chips.push({ key: 'genre', label: `<b>Genre</b> ${esc(S.genre)}` });
  if (S.status !== 'all') chips.push({ key: 'status', label: `<b>Filter</b> ${esc(STATUS_FILTERS[S.status] || S.status)}` });
  $('shows-chips').innerHTML = chips.map(c =>
    `<span class="chip">${c.label}<button data-clear="${c.key}" aria-label="Remove filter">&times;</button></span>`).join('') +
    (chips.length > 1 ? '<button class="chip-clear" data-clear="all">Clear all</button>' : '');
}

function renderStatusPill() {
  const bar = $('shows-statusbar'), items = [];
  const st = (kind, icon, text) => `<span class="st st-${kind}">${ICONS[icon]}<span>${esc(text)}</span></span>`;
  const n = S.shows.length;
  if (!S.rootOnline && (S.root || '').trim()) items.push(st('warn', 'drive', `Offline · last scan of ${plural(n, 'show')}`));
  else items.push(st('ok', 'drive', plural(n, 'show')));
  if (statusData && statusData.is_updating) {
    const p = statusData.progress || {};
    items.push(st('busy', 'sync', p.total ? `${p.phase} ${p.done}/${p.total}` : (p.phase || 'Scanning…')));
  }
  bar.innerHTML = items.join('');
}

/* ====================================================================== */
/* Random show picker: the 🎬 button, same dialog as the film one            */
/* ====================================================================== */
const LEN_STEPS = [1, 2, 4, 6, 10, 15, 20, 30, 50];                       // hours
const lenLabel = h => `${h} h`;
function openRandom() {
  const pool = S.shows.filter(s => s.files_present > 0);
  const genres = new Set();
  pool.forEach(s => ((s.metadata || {}).genres || []).forEach(g => genres.add(g)));
  $('sr-genre').innerHTML = '<option value="any">Any genre</option>' + [...genres].sort(cmp).map(g => `<option value="${esc(g)}">${esc(g)}</option>`).join('');
  $('sr-min-len').innerHTML = '<option value="0">Any</option>' + LEN_STEPS.map(h => `<option value="${h}">${lenLabel(h)}</option>`).join('');
  $('sr-max-len').innerHTML = '<option value="99999">Any</option>' + LEN_STEPS.map(h => `<option value="${h}">${lenLabel(h)}</option>`).join('');
  const scores = [...new Set(pool.map(s => Math.floor((s.metadata || {}).rating || 0)).filter(Boolean))].sort((a, b) => a - b);
  $('sr-min-score').innerHTML = '<option value="0">Any</option>' + scores.map(v => `<option value="${v}">${v}.0 +</option>`).join('');
  $('sr-max-score').innerHTML = '<option value="10">Any</option>' + scores.map(v => `<option value="${v + 1}">under ${v + 1}.0</option>`).join('');
  openOverlay('shows-random-modal');
}
function rollShow() {
  const genre = $('sr-genre').value;
  let minL = +$('sr-min-len').value || 0, maxL = +$('sr-max-len').value || 99999;
  let minS = +$('sr-min-score').value || 0, maxS = +$('sr-max-score').value || 10;
  if (minL > maxL) [minL, maxL] = [maxL, minL];
  if (minS > maxS) [minS, maxS] = [maxS, minS];
  const pool = S.shows.filter(s => {
    if (s.files_present <= 0) return false;                                  // only what is on disk right now
    const m = s.metadata || {}, hours = (s.total_seconds || 0) / 3600;
    if (genre !== 'any' && !(m.genres || []).includes(genre)) return false;
    if (hours < minL || hours > maxL) return false;
    const r = m.rating || 0;
    return r >= minS && r <= maxS;
  });
  if (!pool.length) return toast('Nothing matches those limits. Loosen them a little.', 'err');
  closeOverlay('shows-random-modal');
  openShow(pool[Math.floor(Math.random() * pool.length)].id);
}

/* ====================================================================== */
/* Details                                                                 */
/* ====================================================================== */
async function openShow(id) {
  S.detailId = id;
  try { S.detail = await api.get('/api/shows/' + id); } catch (e) { toast('Could not open that show.', 'err'); return; }
  const d = S.detail, seasons = d.seasons.map(s => s.season);
  const withFiles = d.seasons.filter(s => s.season > 0 && s.in_library > 0).map(s => s.season);
  S.season = [(d.first_episode || {}).season, withFiles[0], seasons.find(x => x > 0), seasons[0]]
    .find(x => x != null && seasons.includes(x));
  if (S.season === undefined) S.season = null;
  renderDetail(true);
  openOverlay('show-modal');
  if (typeof fitHero === 'function') fitHero($('show-modal'));
  $('sh-scroll').focus({ preventScroll: true });
}
async function reloadDetail() {
  if (S.detailId == null) return;
  try { S.detail = await api.get('/api/shows/' + S.detailId); }
  catch (e) {
    // the show has nothing left on disk and was removed
    if (!S.shows.some(x => x.id === S.detailId)) { closeOverlay('show-modal'); S.detailId = null; S.detail = null; }
    return;
  }
  if (S.season != null && !S.detail.seasons.some(s => s.season === S.season)) S.season = (S.detail.seasons[0] || {}).season ?? null;
  renderDetail(false);
}
async function afterChange() {
  await Promise.all([loadShows(), reloadDetail()]);
}
/* Left/right arrows page through the shows of the current grid, exactly like they page through films. */
function stepShow(dir) {
  const list = visibleShows(); if (list.length < 2) return;
  const i = list.findIndex(s => s.id === S.detailId);
  const next = list[(i + dir + list.length) % list.length];
  if (next) openShow(next.id);
}
function pickSeason(n) {
  if (n == null || n === S.season || !S.detail) return;
  S.season = n; renderDetail(false, true);
}

/* Play opens the first episode on disk, in order. Any other episode has its own play button. */
function primaryAction(d) {
  const f = d.first_episode;
  return f ? { label: `Play ${epCode(f.season, f.episode)}`, file: f.file_id } : null;
}

/* The details view is laid out like the film view: toolbar, banner, a hero that fills the window,
   then rows underneath (here: the episodes of one season in a sideways-scrolling row). */
function renderDetail(resetScroll, resetRow) {
  const d = S.detail; if (!d) return;
  if (resetRow === undefined) resetRow = resetScroll;
  const sc = $('sh-scroll'), rows = $('sh-rows');
  const prevTop = sc.scrollTop;
  const prevLeft = (rows.querySelector('.related-list') || {}).scrollLeft || 0;
  const src = d.tmdb_id && (d.has_backdrop ? artUrl(d, 'backdrop') : (d.has_poster ? artUrl(d, 'poster') : ''));
  const banner = $('sh-banner');
  banner.style.display = src ? 'block' : 'none';
  if (src && banner.getAttribute('src') !== src) banner.src = src;
  $('sh-hero').innerHTML = heroHtml(d);
  if (typeof fitHero === 'function') { fitHero($('show-modal')); const im = $('sh-hero').querySelector('.modal-main-poster'); if (im && !im.complete) im.addEventListener('load', () => fitHero($('show-modal')), { once: true }); }
  rows.innerHTML = rowsHtml(d);
  const list = rows.querySelector('.related-list');
  if (list) {
    enhanceRow(list);
    if (resetRow) {
      list.scrollLeft = 0;
    } else list.scrollLeft = prevLeft;
  }
  sc.style.scrollBehavior = 'auto';           // the film view smooth-scrolls; restoring the position must not animate
  sc.scrollTop = resetScroll ? 0 : prevTop;
  requestAnimationFrame(() => { sc.style.scrollBehavior = ''; });
}

const FOLDER_SVG = '<svg viewBox="0 0 24 24" width="1.1em" height="1.1em" fill="currentColor" aria-hidden="true"><path d="M10 4H4c-1.1 0-1.99.9-1.99 2L2 18c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V8c0-1.1-.9-2-2-2h-8l-2-2z"/></svg>';

function heroHtml(d) {
  const m = d.metadata || {};
  const pa = primaryAction(d);
  const pills = [`<span class="detail-pill score-bubble">★ ${m.rating ? Number(m.rating).toFixed(1) : '—'}</span>`];
  if (d.year) pills.push(`<span class="detail-pill">${esc(d.year)}</span>`);
  const nSeasons = m.number_of_seasons || d.seasons.filter(x => x.season > 0).length;
  if (nSeasons) pills.push(`<span class="detail-pill">${plural(nSeasons, 'season')}</span>`);
  const genres = (m.genres || []).slice(0, 3).map(g => {
    const st = typeof getGenreStyles === 'function' ? getGenreStyles(g) : { bg: 'transparent', border: 'var(--chip-border)', text: '#fff' };
    return `<button type="button" class="detail-pill" data-genre="${esc(g)}" style="background:linear-gradient(${st.bg},${st.bg}),rgba(22,22,22,.62);border-color:${st.border};color:${st.text};cursor:pointer">${esc(g)}</button>`;
  }).join('');
  const poster = d.has_poster && d.tmdb_id
    ? `<img class="modal-main-poster" alt="" src="${artUrl(d, 'poster')}">`
    : `<div class="modal-main-poster poster-empty">${esc(d.title)}</div>`;

  let note = '';
  if (d.match_state === 'needs_match') note = `No TMDB match yet. Use 🔍 to pick the right show.`;

  // Created by (the TV equivalent of Director) and Cast, like the film view's two crew lines
  const crew = [];
  if (m.creators && m.creators.length) crew.push(`<div class="sh-crew-line"><span class="crew-label">Created by:</span> ${esc(m.creators.slice(0, 3).join(', '))}</div>`);
  if (m.cast && m.cast.length) crew.push(`<div class="sh-crew-line"><span class="crew-label">Cast:</span> ${esc(m.cast.slice(0, 8).join(', '))}</div>`);

  const left = [
    pa ? `<button class="play-btn" type="button" data-act="play" data-file="${pa.file}" title="${esc(pa.label)}">▶ Play</button>`
       : `<button class="play-btn" type="button" disabled style="opacity:.5;cursor:not-allowed">▶ Nothing to play</button>`,
    `<button class="folder-btn" type="button" data-act="folder">${FOLDER_SVG}Open</button>`,
    `<button class="delete-btn" type="button" data-act="del-show">🗑 Delete</button>`
  ];
  const right = [
    `<button class="icon-action-btn" type="button" data-act="subs" title="Find subtitles">💬</button>`,
    `<button class="icon-action-btn" type="button" data-act="fix" title="Fix match">🔍</button>`,
    m.trailer_url ? `<button class="icon-action-btn" type="button" data-act="trailer" title="Trailer">🍿</button>` : ''
  ].join('');

  return `<div class="modal-top-section">
    <div class="modal-poster-wrapper">${poster}</div>
    <div class="modal-info-wrapper">
      <div class="sh-info-top">
      <h1 class="modal-title">${esc(d.title)}</h1>
      <div class="modal-details">${pills.join('')}</div>
      <div class="modal-details sh-genres">${genres}</div>
      <div class="modal-overview">${esc(m.overview || '')}</div>
      ${note ? `<div class="sh-hero-note">${note}</div>` : ''}
      </div>
      <div class="modal-bottom-actions">
        <div class="modal-crew">${crew.join('')}</div>
        <div style="display:flex;width:100%;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap">
          <div style="display:flex;gap:14px;align-items:center">${left.join('')}</div>
          <div style="display:flex;gap:10px;align-items:center;margin-left:auto">${right}</div>
        </div>
      </div>
    </div>
  </div>`;
}

function rowsHtml(d) {
  if (!d.seasons.length) return `<div class="related-section" style="display:block"><p class="sh-note">No episodes to show yet. If this show was just added, press the refresh button at the top.</p></div>`;
  const cur = d.seasons.find(s => s.season === S.season) || d.seasons[0];
  const tabs = d.seasons.map(s =>
    `<button type="button" class="sh-stab${s.season === cur.season ? ' active' : ''}" data-act="season" data-s="${s.season}">${seasonName(s.season)}</button>`).join('');
  const rows = cur.episodes;
  const present = rows.filter(r => r.state === 'present');
  const act = [];
  if (present.length) act.push(`<button class="sh-link danger" type="button" data-act="s-del" data-s="${cur.season}">🗑 Delete season</button>`);
  const body = rows.length ? `<div class="row-wrap"><div class="related-list sh-eplist">${rows.map(r => ecardHtml(d, r)).join('')}</div></div>`
    : `<p class="sh-note">Nothing in this season is on disk.</p>`;
  return `<div class="related-section" style="display:block">
      <div class="related-title sh-row-head"><span class="sh-stabs">${tabs}</span><span class="sh-row-actions">${act.join('')}</span></div>
      ${body}${footHtml(d)}</div>${extrasHtml(d)}`;
}

/* Under the episodes: the next episode to air, on the right. */
function footHtml(d) {
  const m = d.metadata || {};
  const ne = m.next_episode;
  const right = ne && ne.air_date ? `<span class="crew-label">Next episode:</span> ${esc(epCode(ne.season, ne.episode))} · ${esc(fmtDate(ne.air_date))}` : '';
  if (!right) return '';
  return `<div class="sh-foot"><span class="sh-foot-l"></span><span class="sh-foot-r">${right}</span></div>`;
}

function ecardHtml(d, r) {
  const f = r.file;
  const img = r.has_still && d.tmdb_id
    ? `<img loading="lazy" alt="" src="/api/shows/still/${d.id}/${r.season}/${r.episode}" onerror="this.remove()">` : '';
  const mins = r.runtime || (f && f.duration ? Math.round(f.duration / 60) : 0);
  const line1 = [r.air_date ? fmtDate(r.air_date) : '', mins ? `${mins}m` : ''].filter(Boolean).map(esc).join(' · ');
  let line2 = '';
  if (r.state === 'present') line2 = esc([f.resolution, f.hdr ? 'HDR' : '', f.has_subs ? 'CC' : '', formatBytes(f.size)].filter(Boolean).join(' · '));
  else if (r.state === 'missing') line2 = 'Not in library';
  else if (r.state === 'unaired') line2 = r.air_date ? 'Not aired yet' : 'No air date yet';
  const badges = [`<span class="badge">${esc(epShort(r.episode, r.ep_end))}</span>`];
  const thumbInner = `${img}<div class="card-badges">${badges.join('')}</div>${f ? '<span class="sh-thumb-play">▶</span>' : ''}`;
  const thumb = f
    ? `<button type="button" class="sh-thumb" data-act="play" data-file="${f.id}" aria-label="Play ${esc(epCode(r.season, r.episode))}" title="Play">${thumbInner}</button>`
    : `<div class="sh-thumb">${thumbInner}</div>`;
  const btns = [];
  if (f) btns.push(`<button type="button" class="icon-action-btn sh-eb" data-act="play" data-file="${f.id}" title="Play">▶</button>`);
  if (f) btns.push(`<button type="button" class="icon-action-btn sh-eb" data-act="del-ep" data-file="${f.id}" data-label="${esc(epCode(r.season, r.episode, r.ep_end))}" title="Delete this episode">🗑</button>`);
  return `<div class="related-card sh-ecard is-${r.state}" title="${esc(r.overview || r.title)}">
    ${thumb}
    <div class="related-card-title">${esc(r.title)}</div>
    <div class="related-card-meta">${line1 || '&nbsp;'}</div>
    <div class="related-card-meta">${line2 || '&nbsp;'}</div>
    <div class="sh-eact">${btns.join('')}</div>
  </div>`;
}

/* Same sideways arrows as the film view's rows: right while there is more, left once scrolled. */
function enhanceRow(list) {
  const wrap = list.parentElement;
  const make = dir => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'row-arrow ' + (dir < 0 ? 'prev' : 'next');
    b.setAttribute('aria-label', dir < 0 ? 'Scroll left' : 'Scroll right');
    b.innerHTML = typeof ARROW_SVG === 'function' ? ARROW_SVG(dir) : (dir < 0 ? '‹' : '›');
    b.addEventListener('click', () => list.scrollBy({ left: dir * Math.max(240, list.clientWidth * 0.85), behavior: 'smooth' }));
    return b;
  };
  const prev = make(-1), next = make(1);
  wrap.append(prev, next);
  let raf = 0;
  const update = () => {
    raf = 0;
    const max = list.scrollWidth - list.clientWidth;
    prev.classList.toggle('show', list.scrollLeft > 2);
    next.classList.toggle('show', list.scrollLeft < max - 2);
  };
  const kick = () => { if (!raf) raf = requestAnimationFrame(update); };
  list.addEventListener('scroll', kick, { passive: true });
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(kick).observe(list);
  kick();
}

function extrasHtml(d) {
  let h = '';
  if (d.unmatched_files && d.unmatched_files.length) {
    h += `<div class="related-section" style="display:block"><div class="related-title">Files that could not be placed in an episode (${d.unmatched_files.length})</div><div class="sh-extras">` +
      d.unmatched_files.map(f => `<div class="sh-unmatched-row"><span>${esc(f.name)} <code>${formatBytes(f.size)}</code></span>
        <span><button class="icon-action-btn sh-eb" type="button" data-act="play" data-file="${f.id}" title="Play">▶</button>
        <button class="icon-action-btn sh-eb" type="button" data-act="del-ep" data-file="${f.id}" data-label="${esc(f.name)}" title="Delete">🗑</button></span></div>`).join('') + '</div></div>';
  }
  if (d.extras && d.extras.length) {
    h += `<div class="related-section" style="display:block"><div class="related-title">Extras and samples (${d.extras.length})</div><div class="sh-extras"><code>${esc(d.extras.slice(0, 6).map(x => x.name).join(' · '))}${d.extras.length > 6 ? ' …' : ''}</code>
      <div class="sh-note">They are not shown as episodes. “Delete season” also removes them.</div></div></div>`;
  }
  return h;
}

/* ====================================================================== */
/* Actions                                                                 */
/* ====================================================================== */
async function playFile(file) {
  const { ok, data } = await api.post('/api/shows/play', { file_id: Number(file), app_fullscreen: typeof isAppFullscreen !== 'undefined' ? isAppFullscreen : false });
  if (!ok) { toast(data.message || 'Could not start playback.', 'err'); return; }
  if (typeof data.fullscreen === 'boolean') isAppFullscreen = data.fullscreen;
  toast(data.dual ? 'Playing on your main display' : 'Playing in MPV', 'ok');
}

/* One confirm dialog for every destructive step. Resolves { ok }. */
function askConfirm({ title, bodyHtml, okLabel, danger = true, disableOk = false }) {
  return new Promise(resolve => {
    $('sh-del-title').textContent = title;
    $('sh-del-body').innerHTML = bodyHtml;
    const ok = $('sh-del-ok'), cancel = $('sh-del-cancel');
    ok.textContent = okLabel; ok.disabled = disableOk;
    ok.classList.toggle('btn-danger', danger);
    let done = false;
    const finish = res => {
      if (done) return; done = true;
      ok.onclick = cancel.onclick = null; obs.disconnect();
      closeOverlay('show-delete-modal'); resolve(res);
    };
    ok.onclick = () => finish({ ok: true });
    cancel.onclick = () => finish({ ok: false });
    // Esc or a click outside closes the overlay through index.html's own handlers; treat that as Cancel.
    const obs = new MutationObserver(() => { if ($('show-delete-modal').style.display === 'none') finish({ ok: false }); });
    obs.observe($('show-delete-modal'), { attributes: true, attributeFilter: ['style'] });
    openOverlay('show-delete-modal');
    setTimeout(() => cancel.focus(), 30);     // focus starts on Cancel: a stray Enter can never delete anything
  });
}

async function deleteFlow(scope, { season = null, file = null, label = '' } = {}) {
  const sid = S.detailId;
  const body = { scope, show_id: sid, season, file_id: file };
  const { ok, data: pv } = await api.post('/api/shows/delete_preview', body);
  if (!ok) return toast(pv.message || 'Could not prepare the delete.', 'err');
  if (!pv.count && scope !== 'show') return toast('Nothing to delete.');
  const title = scope === 'episode' ? `Delete ${label || 'this episode'} permanently?`
    : scope === 'season' ? `Delete ${seasonName(season).toLowerCase()} permanently?`
    : `Delete every file of “${pv.title}” permanently?`;
  const names = pv.files.slice(0, 8).map(f => esc(f.name.split('/').slice(-2).join('/')));
  const more = pv.count - names.length;
  let h = `<p>${plural(pv.count, 'file')} will be deleted, freeing <b>${formatBytes(pv.size)}</b>. This does not go to the Recycle Bin and cannot be undone.</p>`;
  if (pv.files.length) h += `<div class="sh-del-list">${names.join('<br>')}${more > 0 ? `<br>…and ${more} more` : ''}</div>`;
  if (pv.folders_removed && pv.folders_removed.length) h += `<p style="font-size:.82rem;color:var(--text-muted)">Emptied folders are removed too: ${esc(pv.folders_removed.slice(0, 4).join(', '))}${pv.folders_removed.length > 4 ? '…' : ''}</p>`;
  if (pv.leftover_count) h += `<p style="font-size:.82rem;color:var(--text-muted)">${plural(pv.leftover_count, 'leftover file')} (${formatBytes(pv.leftover_size)}, such as release notes or NFOs) in those folders will go as well.</p>`;
  if (pv.release_hint) h += `<div class="sh-del-warn">This looks like a downloaded release. If it is still being shared, stop it in your download client first, or the client will report missing files.</div>`;
  if (scope === 'show') h += `<p style="font-size:.82rem;color:var(--text-muted)">The show disappears from Framed once its files are gone.</p>`;
  const res = await askConfirm({ title, bodyHtml: h, okLabel: scope === 'show' ? 'Delete all files' : 'Delete permanently' });
  if (!res.ok) return;
  S.busy = true;
  const { ok: dok, data } = await api.post('/api/shows/delete', body);
  S.busy = false;
  if (!dok) { toast(data.message || 'Delete failed.', 'err'); await afterChange(); return; }
  toast(`Deleted ${plural(data.deleted, 'file')}, freed ${formatBytes(data.freed)}`, 'ok');
  await afterChange();
}

/* Fix match */
let matchTarget = null;
function openMatch() {
  const d = S.detail; if (!d) return;
  matchTarget = d.id;
  $('sh-match-input').value = d.title;
  $('sh-match-results').innerHTML = '<div style="color:var(--text-dim);padding:14px;text-align:center">Search to see candidates.</div>';
  openOverlay('show-match-modal');
  setTimeout(() => { $('sh-match-input').select(); searchMatch(); }, 40);
}
async function searchMatch() {
  const q = $('sh-match-input').value.trim(); if (!q) return;
  const box = $('sh-match-results');
  box.innerHTML = '<div style="color:var(--text-dim);padding:14px;text-align:center">Searching…</div>';
  let res = [];
  try { res = await api.get('/api/shows/search_tmdb?query=' + encodeURIComponent(q)); } catch (e) {}
  if (!res.length) { box.innerHTML = '<div style="color:var(--text-dim);padding:14px;text-align:center">No results. Check the TMDB key in settings, or try another spelling.</div>'; return; }
  box.innerHTML = res.slice(0, 12).map(r => `<button type="button" class="sh-match-row" data-tmdb="${r.id}">
    ${r.poster_path ? `<img alt="" src="https://image.tmdb.org/t/p/w92${r.poster_path}">` : '<div class="sh-noimg"></div>'}
    <div><b>${esc(r.name || '')}${r.first_air_date ? ` (${esc(r.first_air_date.slice(0, 4))})` : ''}</b>
    <span>${esc((r.origin_country || []).join(', '))}</span><span class="sh-ov">${esc(r.overview || '')}</span></div></button>`).join('');
}
async function applyMatch(tmdbId) {
  const box = $('sh-match-results');
  box.innerHTML = '<div style="color:var(--text-dim);padding:14px;text-align:center">Fetching episodes…</div>';
  const { ok, data } = await api.post('/api/shows/fix_match', { show_id: matchTarget, tmdb_id: Number(tmdbId) });
  if (!ok) { toast(data.message || 'Could not apply that match.', 'err'); searchMatch(); return; }
  closeOverlay('show-match-modal');
  toast('Match updated', 'ok');
  await loadShows();
  // the show may have been merged into another entry with the same TMDB id, so reopen by id if it still exists
  if (S.shows.some(s => s.id === matchTarget)) { await openShowRefresh(); }
  else { closeOverlay('show-modal'); S.detailId = null; }
}
async function openShowRefresh() { await reloadDetail(); }

/* ====================================================================== */
/* Event wiring                                                            */
/* ====================================================================== */
function wire() {
  // grid + continue row
  $('shows-view').addEventListener('click', e => {
    const p = e.target.closest('[data-play-file]');
    if (p) { e.stopPropagation(); playFile(p.dataset.playFile); return; }
    if (e.target.closest('[data-act="filter-needs"]')) { S.status = 'needs_match'; save(); renderShows(); return; }
    const o = e.target.closest('[data-open]'); if (o) openShow(Number(o.dataset.open));
  });

  // the path beside the logo resets the Shows filters, like it does for Films
  $('homeBtn').addEventListener('click', () => {
    if (S.tab !== 'shows') return;
    S.q = ''; S.status = 'all'; S.genre = 'all'; S.primary = 'title_asc'; S.secondary = 'none'; $('shows-search').value = ''; save(); renderShows();
  });

  // nav controls
  const deb = debounce(() => renderShows(), 120);
  $('shows-search').addEventListener('input', e => { S.q = e.target.value; deb(); });
  $('shows-search-clear').addEventListener('click', () => { S.q = ''; $('shows-search').value = ''; renderShows(); });
  $('shows-genre').addEventListener('change', e => { S.genre = e.target.value; save(); renderShows(); });
  wireSort();

  // details modal
  $('show-content').addEventListener('click', async e => {
    const gp = e.target.closest('[data-genre]');
    if (gp) {
      closeOverlay('show-modal'); S.detailId = null;
      S.genre = gp.dataset.genre; save(); $('shows-genre').value = S.genre; renderShows();
      window.scrollTo({ top: 0, behavior: 'smooth' });
      return;
    }
    const el = e.target.closest('[data-act]'); if (!el) return;
    const a = el.dataset.act, d = S.detail; if (!d) return;
    const s = el.dataset.s != null ? Number(el.dataset.s) : null, ep = el.dataset.e != null ? Number(el.dataset.e) : null;
    switch (a) {
      case 'close': closeOverlay('show-modal'); S.detailId = null; break;
      case 'play': playFile(el.dataset.file); break;
      case 'season': pickSeason(s); break;
      case 'subs': window.open(`https://www.opensubtitles.com/en/search-all/q-${encodeURIComponent(d.title)}`, '_blank'); break;
      case 'del-ep': deleteFlow('episode', { file: Number(el.dataset.file), label: el.dataset.label }); break;
      case 's-del': deleteFlow('season', { season: s }); break;
      case 'del-show': deleteFlow('show'); break;
      case 'folder': {
        const r = await api.post('/api/shows/folder', { show_id: d.id });
        if (!r.ok) toast(r.data.message || 'Could not open the folder.', 'err');
        break;
      }
      case 'refresh': {
        el.disabled = true; const svg = el.querySelector('svg'); if (svg) svg.classList.add('spinning');
        const r = await api.post('/api/shows/refresh', { show_id: d.id });
        toast(r.ok ? 'Show info refreshed' : (r.data.message || 'Could not refresh.'), r.ok ? 'ok' : 'err');
        await afterChange(); break;
      }
      case 'fix': openMatch(); break;
      case 'trailer': if ((d.metadata || {}).trailer_url) window.open(d.metadata.trailer_url, '_blank'); break;
      case 'tmdb': window.open(`https://www.themoviedb.org/tv/${d.tmdb_id}`, '_blank'); break;
    }
  });

  // mouse back button closes the details, like the film view
  window.addEventListener('mouseup', e => { if (e.button === 3 && overlayStack[overlayStack.length - 1] === 'show-modal') { e.preventDefault(); closeOverlay('show-modal'); S.detailId = null; } });

  // 🎬 button: on the Shows tab it picks a random show instead of a random film
  window.addEventListener('click', e => {
    if (S.tab === 'shows' && e.target.closest && e.target.closest('#randomBtn')) {
      e.stopPropagation(); e.preventDefault(); openRandom();
    }
  }, true);
  $('sr-cancel').addEventListener('click', () => closeOverlay('shows-random-modal'));
  $('sr-go').addEventListener('click', rollShow);

  // fix match
  $('sh-match-go').addEventListener('click', searchMatch);
  $('sh-match-input').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); searchMatch(); } });
  $('sh-match-results').addEventListener('click', e => { const b = e.target.closest('[data-tmdb]'); if (b) applyMatch(b.dataset.tmdb); });

  // settings: fill our fields when the dialog opens; rescan the shows if the folder changed on save
  $('settingsBtn').addEventListener('click', fillSettings);
  $('settingsSave').addEventListener('click', () => {
    const before = (S.conf.SHOWS_DIR || '').trim(), after = $('config-shows-dir').value.trim();
    setTimeout(async () => {
      await fillSettings();
      if (after !== before) { await fetch('/api/shows/scan', { method: 'POST' }); toast('Scanning shows…'); }
      loadShows();
    }, 700);
  });

  // keyboard: runs before index.html's own handler (capture), only for what changes on the Shows tab
  document.addEventListener('keydown', e => {
    const typing = isTyping(document.activeElement);
    if (e.key === 'Escape' && S.tab === 'shows' && !$('shows-sort-pop').hidden) { closeSort(); $('shows-sort-btn').focus(); e.stopImmediatePropagation(); return; }
    if (e.key === 'Escape' && document.activeElement === $('shows-search')) { $('shows-search').blur(); e.stopImmediatePropagation(); return; }
    if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
    const top = overlayStack[overlayStack.length - 1];
    if (top === 'show-modal') {
      // same keys as the film view: arrows page through the grid, Space plays, Backspace closes
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') { e.preventDefault(); stepShow(e.key === 'ArrowRight' ? 1 : -1); e.stopImmediatePropagation(); }
      else if (e.key === ' ') { const b = $('sh-hero').querySelector('.play-btn:not(:disabled)'); if (b) { e.preventDefault(); b.click(); } e.stopImmediatePropagation(); }
      else if (e.key === 'Backspace') { e.preventDefault(); closeOverlay('show-modal'); S.detailId = null; e.stopImmediatePropagation(); }
      else if (e.key === '[' || e.key === ']') {
        const list = (S.detail ? S.detail.seasons : []).map(x => x.season), i = list.indexOf(S.season);
        pickSeason(list[i + (e.key === ']' ? 1 : -1)]); e.stopImmediatePropagation();
      }
      return;
    }
    if (S.tab !== 'shows' || overlayStack.length) return;
    if (e.key === '/') { e.preventDefault(); $('shows-search').focus(); e.stopImmediatePropagation(); }
    else if (e.key.toLowerCase() === 'r') { e.preventDefault(); e.stopImmediatePropagation(); openRandom(); }
    else if (e.key.toLowerCase() === 'd') { e.preventDefault(); e.stopImmediatePropagation(); }   // Discover is Films-only
  }, true);
}

/* ====================================================================== */
/* Polling: refresh when the backend says something changed                */
/* ====================================================================== */
let pollBusy = false;
async function poll() {
  if (pollBusy) return;
  pollBusy = true;
  try {
    const st = await api.get('/api/status');
    labelHome();
    const modalOpen = overlayStack.includes('show-modal');
    if (!modalOpen && S.detailId != null) { S.detailId = null; S.detail = null; }
    if (S.tab === 'shows' || modalOpen) {
      const changed = st.shows_rev != null && st.shows_rev !== S.rev;
      const scanDone = S.wasUpdating && !st.is_updating;
      S.wasUpdating = !!st.is_updating;
      if (S.tab === 'shows') renderStatusPill();
      if ((changed || scanDone) && !S.busy) {
        S.rev = st.shows_rev;
        await afterChange();
      }
    }
  } catch (e) { /* backend restarting; next tick recovers */ }
  finally { pollBusy = false; }
}

/* ====================================================================== */
inject();
wire();
syncTab();
fillSettings();
setInterval(poll, 2500);
if (S.tab === 'shows') loadShows();
window.__shows = { S, setTab, openShow };
})();
