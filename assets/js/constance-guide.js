/* Constance settings guide, shown as the "Constance Settings" dashboard tab.
 *
 * Data: assets/data/constance-settings.json (plain-language explanations checked against the code).
 * Instances: the same list as the Intelligent Reset instance picker (#ir-instance-picker), so both
 * tabs name the instances the same way. Choosing an instance here does not change the Intelligent
 * Reset tab, and it does not load any tasks.
 * Instance values are read live from the instance when someone enters that instance's username and
 * password. Nothing about them is stored in the browser or on the server.
 */
(function (window, document) {
  'use strict';

  // Served by the automation runner, not as a static file: the repo is published to GitHub Pages.
  const DATA_URL = '/api/runner/constance_settings';
  const MOBILE_QUERY = '(max-width: 900px)';
  const KIND_LABEL = { switch: 'On / Off', number: 'Number', text: 'Text', list: 'List', secret: 'Secret', other: 'Setting' };
  const CHIPS = [
    ['switch', 'On / Off only'], ['number', 'Numbers only'], ['text', 'Text'],
    ['read', 'Read by the code'], ['linked', 'Linked to other settings'], ['changed', 'Changed for my instance'],
    ['confluence', 'Named in Confluence'],
  ];
  const GLOSSARY = [
    ['Setting', 'One option the system reads. The name is shown in grey under the title.'],
    ['On / Off', 'A switch. On turns the feature on, Off turns it off.'],
    ['Number or threshold', 'A limit or cut-off. A threshold is the level a value must pass before the system acts.'],
    ['Default', 'The value the system uses when nobody has changed it.'],
    ['Planogram', 'The planned layout of products on a shelf, used as the reference for checks.'],
    ['Bay', 'One fixed section of shelving in an aisle.'],
    ['Scan / capture', 'A set of photos taken of a shelf, which the system then analyses.'],
    ['OOS / OSA', 'Out of stock, and on-shelf availability (is the product on the shelf when it should be).'],
    ['Task', 'A piece of work for a store visit, such as checking one shelf or one category.'],
    ['Wandering / invader', 'A product found in a place it does not belong on the planned layout.'],
    ['SFTP', 'A file-transfer connection used to send reports to another system.'],
    ['Feature vector (FV)', "A stored fingerprint of a product's look, used to recognise it again in photos."],
  ];

  const S = {
    loaded: false,
    loading: null,
    settings: [],
    byName: {},
    cats: [],
    cat: 'all',
    q: '',
    chips: new Set(),
    sel: null,
    mobileOpen: false,
    inst: '',
    live: {}, // { slug: { status, values: {NAME: value}, fetchedAt, message, at } }, read from the instance
    promptShown: {}, // instances whose sign-in box has been opened once on this page
    confIndex: null, // setting name -> Confluence pages that write it out in full; null until read
    confSources: {}, // what the knowledge base says about Confluence (status, error)
    confErr: '', // the index could not be read
  };
  let searchTimer = null;

  // ---------- small helpers ----------
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  // Break long setting names only after underscores so they stay readable in narrow boxes.
  function nameHtml(n) { return esc(n).replace(/_/g, '_\u200B'); }
  function fmtVal(v) { return typeof v === 'string' ? v : JSON.stringify(v); }
  function isMobile() { return window.matchMedia(MOBILE_QUERY).matches; }
  function $(id) { return document.getElementById(id); }
  function counts() {
    const c = {};
    S.settings.forEach(r => { c[r.category] = (c[r.category] || 0) + 1; });
    return c;
  }

  // ---------- instances (shared with the Intelligent Reset picker) ----------
  function instanceOptions() {
    const src = $('ir-instance-picker');
    if (!src) return [];
    return [...src.options].filter(o => o.value && o.value !== 'custom').map(o => ({ value: o.value, label: o.textContent.trim() }));
  }
  function instLabel() {
    const o = instanceOptions().find(x => x.value === S.inst);
    return o ? o.label : (S.inst || 'Instance');
  }
  function setupInstances() {
    const opts = instanceOptions();
    const src = $('ir-instance-picker');
    const preferred = src && src.value && src.value !== 'custom' ? src.value : '';
    S.inst = opts.some(o => o.value === S.inst) ? S.inst : (opts.some(o => o.value === preferred) ? preferred : (opts[0] ? opts[0].value : ''));
    $('cg-inst').innerHTML = opts.map(o => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join('');
    $('cg-inst').value = S.inst;
  }
  function instValues() { return (S.live[S.inst] && S.live[S.inst].values) || {}; }
  // Read the selected instance's values live. With a username and password the runner signs in, reads the
  // Constance page and returns the values. Without them it reuses the sign-in it already holds for the
  // instance. The password and verification code are sent for this read only and are never kept here.
  function readLive(slug, username, password, code) {
    const previous = S.live[slug] || {};
    S.live[slug] = { status: 'loading', values: previous.values || {}, fetchedAt: previous.fetchedAt || '', message: '', at: Date.now() };
    renderValuesStatus();
    const body = { instance: slug };
    if (username) Object.assign(body, { username, password, verification_code: code || '' });
    return fetch('/api/runner/constance_read', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      cache: 'no-store',
    })
      .then(res => res.json().catch(() => ({ status: 'error', message: `The runner answered HTTP ${res.status}.` })))
      .catch(() => ({ status: 'error', message: 'The automation runner cannot be reached from this copy of the dashboard.' }))
      .then(res => {
        S.live[slug] = { status: res.status || 'error', values: res.values || {}, fetchedAt: res.fetched_at || '', message: res.message || '', at: Date.now() };
        render();
      });
  }
  // Read the values when an instance is opened, if no read is running and the last one is over a minute old.
  function autoRead(slug) {
    if (!slug) return;
    const live = S.live[slug];
    if (live && live.status === 'loading') return;
    if (live && live.at && Date.now() - live.at < 60000) return;
    readLive(slug);
  }
  function signOut(slug) {
    fetch('/api/runner/constance_forget', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ instance: slug }),
      cache: 'no-store',
    })
      .catch(() => { /* the runner cannot be reached: nothing to end */ })
      .then(() => {
        S.live[slug] = { status: 'sign_in_needed', values: {}, fetchedAt: '', message: 'Signed out. Sign in again to read this instance\'s live values.', at: Date.now() };
        render();
      });
  }
  function fmtTime(iso) {
    const d = new Date(iso);
    return isNaN(d) ? '' : d.toLocaleString();
  }
  function compare(r) {
    const vals = instValues();
    if (!(r.name in vals)) return { state: 'none' };
    const v = vals[r.name];
    if (r.kind === 'secret') return { state: 'hidden', v: '(hidden)' };
    if (r.default_value === null || r.default_value === undefined) return { state: 'unknown', v };
    // The live page gives values as text (a number arrives as "0.8"), so compare as text, as the copilot does.
    const same = fmtVal(r.default_value).trim().toLowerCase() === fmtVal(v).trim().toLowerCase();
    return { state: same ? 'same' : 'changed', v };
  }
  function instanceBadge(r) {
    const c = compare(r);
    if (c.state === 'none') return '';
    if (c.state === 'hidden') return `<span class="badge">Your value: hidden</span>`;
    if (c.state === 'unknown') return `<span class="badge">Your value: ${esc(fmtVal(c.v))} (no default in the code to compare)</span>`;
    if (c.state === 'same') return `<span class="badge same">Same as default</span>`;
    return `<span class="badge changed">Changed: ${esc(fmtVal(c.v))}</span>`;
  }
  function renderValuesStatus(message, isError) {
    const el = $('cg-status');
    if (!el) return;
    const live = S.live[S.inst];
    const signOutBtn = $('cg-values-signout');
    if (signOutBtn) signOutBtn.hidden = !(live && live.status === 'ok');
    if (message) {
      el.textContent = message;
      el.classList.toggle('cg-status--err', !!isError);
      return;
    }
    if (!S.inst) {
      el.textContent = 'Choose an instance to read its live values.';
      el.classList.remove('cg-status--err');
      return;
    }
    if (!live) {
      el.textContent = `Reading live values for ${instLabel()}…`;
      el.classList.remove('cg-status--err');
      return;
    }
    if (live.status === 'sign_in_needed') {
      // Not an error: the instance has no sign-in kept yet. Open the sign-in box once per instance.
      el.textContent = `${instLabel()}: ${live.message || 'Sign in to read its live values.'}`;
      el.classList.remove('cg-status--err');
      if (!S.promptShown[S.inst]) {
        S.promptShown[S.inst] = true;
        $('cg-values').hidden = false;
        $('cg-values-btn').setAttribute('aria-expanded', 'true');
      }
      return;
    }
    if (live.status === 'loading') {
      el.textContent = `Reading live values for ${instLabel()}…`;
      el.classList.remove('cg-status--err');
      return;
    }
    if (live.status !== 'ok') {
      el.textContent = `${instLabel()}: ${live.message || 'Live values are not available.'}`;
      el.classList.add('cg-status--err');
      return;
    }
    const vals = instValues();
    const keys = Object.keys(vals);
    const known = keys.filter(k => S.byName[k]);
    const unknown = keys.filter(k => !S.byName[k]);
    const differ = known.filter(k => compare(S.byName[k]).state === 'changed');
    const when = fmtTime(live.fetchedAt);
    let txt = `${instLabel()}: live values read${when ? ' ' + when : ''}. ${keys.length} value(s), ${differ.length} differ from the default.`;
    if (unknown.length) txt += `\nOn this instance but not in the guide yet (${unknown.length}): ${unknown.slice(0, 10).join(', ')}${unknown.length > 10 ? ' ...' : ''}. The guide needs text for them.`;
    el.textContent = txt;
    el.classList.toggle('cg-status--err', unknown.length > 0);
  }

  // ---------- markup pieces ----------
  function kindBadge(r) {
    if (r.kind === 'switch') return `<span class="badge ${r.default_value ? 'on' : 'off'}">${KIND_LABEL.switch}</span>`;
    const cls = r.kind === 'secret' ? 'secret' : (r.kind === 'number' ? 'num' : '');
    return `<span class="badge ${cls}">${esc(KIND_LABEL[r.kind] || 'Setting')}</span>`;
  }
  function defaultHtml(r) {
    if (r.kind === 'secret') return `<span class="val">(hidden)</span>`;
    if (r.kind === 'switch') return `<span class="val ${r.default_value ? 'on' : 'off'}">${r.default_value ? 'On' : 'Off'}</span>`;
    const empty = r.default_text === "''" || r.default_text === '""' || r.default_text === '';
    return `<span class="val">${empty ? '(empty)' : esc(r.default_text)}</span>`;
  }
  function rowHtml(r, active) {
    const c = compare(r);
    const dot = c.state === 'changed'
      ? '<span class="cg-dot" title="Differs from your instance value"></span>' : '';
    // The Confluence pages for a setting are shown in its details and in the "Named in Confluence" filter.
    return `<button type="button" class="cg-row" data-sel="${esc(r.name)}" aria-current="${active ? 'true' : 'false'}">
      <span class="cg-row__main"><span class="cg-row__title">${esc(r.title)}</span><span class="cg-row__name">${nameHtml(r.name)}</span></span>
      <span class="cg-row__end">${kindBadge(r)}${dot}</span>
    </button>`;
  }
  function detailHtml(r) {
    const reads = r.reads.length
      ? r.reads.map(x => `<div class="cg-snip">${esc(x.file)}:${x.line}\n${esc(x.code)}</div>`).join('') +
        (r.read_count > r.reads.length ? `<div>+ ${r.read_count - r.reads.length} more read(s) not shown</div>` : '')
      : '<div>No direct read found by the scanner. It may be used another way, so check before deciding it is unused.</div>';
    const links = r.links.length
      ? r.links.map(l => `<button type="button" class="cg-link" data-jump="${esc(l.name)}" title="${l.same_condition ? 'Read in the same condition' : 'Read in the same statement'}">${esc(l.name)}</button>`).join('')
      : '<div>No linked setting found in the code.</div>';
    const areas = r.areas.length
      ? r.areas.map(a => `<span class="cg-area">${esc(a)}</span>`).join('')
      : '<span class="cg-area cg-area--none">Area not found</span>';
    const c = compare(r);
    const yours = c.state === 'none' ? ''
      : `<div class="cg-sec"><h5>Your instance value</h5><div class="cg-line">${instanceBadge(r)}</div></div>`;
    return `
      <div class="cg-d-head">
        <h3>${esc(r.title)}</h3>
        <div class="cg-line">${kindBadge(r)}<span class="badge">${r.repo === 'hawkeye' ? 'Hawkeye' : 'Management'}</span></div>
        <div class="cg-name"><span class="cg-cname"><span class="cg-cname__nm">${nameHtml(r.name)}</span> <button type="button" class="cg-copy" data-copy="${esc(r.name)}">copy</button></span></div>
      </div>
      <div class="cg-sec"><h5>Default</h5><div class="cg-line">${defaultHtml(r)}</div></div>
      ${yours}
      <div class="cg-sec"><h5>What it does</h5><p class="cg-plain">${esc(r.plain)}</p></div>
      <div class="cg-sec cg-impact"><span class="cg-impact__lbl">What changes in the flow</span><p>${esc(r.impact)}</p></div>
      ${r.example ? `<div class="cg-sec cg-example"><h5>Example</h5><p>${esc(r.example)}</p></div>` : ''}
      ${r.risk ? `<div class="cg-sec cg-risk"><h5>Who should decide</h5><p>${esc(r.risk)}</p></div>` : ''}
      <div class="cg-sec"><h5>Used in</h5><div class="cg-areas">${areas}</div></div>
      <div class="cg-sec cg-conf"><h5>In Confluence</h5><div class="cg-conf__body">${confHtml(r)}</div></div>
      <details class="cg-sec cg-tech">
        <summary>Technical details <span class="cg-tech__hint">for developers: help text, code default, where it is read</span></summary>
        <div class="cg-tech__body">
          <div><h5>Developer help text</h5>${esc(r.help || '(none)')}</div>
          <div><h5>Code default</h5><span class="val">${esc(r.default_text)}</span> &middot; group ${esc(r.group)}</div>
          <div><h5>Read in code (${r.read_count})</h5>${reads}</div>
          <div><h5>Linked to (${r.links.length})</h5>${links}</div>
        </div>
      </details>`;
  }

  // ---------- filtering and rendering ----------
  function passes(r) {
    if (S.cat !== 'all' && !S.q && r.category !== S.cat) return false; // a search looks in every category
    if (S.chips.has('switch') && r.kind !== 'switch') return false;
    if (S.chips.has('number') && r.kind !== 'number') return false;
    if (S.chips.has('text') && r.kind !== 'text') return false;
    if (S.chips.has('read') && !r.read_count) return false;
    if (S.chips.has('linked') && !r.links.length) return false;
    if (S.chips.has('changed') && compare(r).state !== 'changed') return false;
    if (S.chips.has('confluence') && !((S.confIndex && S.confIndex[r.name]) || []).length) return false;
    if (!S.q) return true;
    const hay = [r.name, r.title, r.plain, r.impact, r.help, r.category_title, r.areas.join(' '), r.group].join(' ').toLowerCase();
    const words = hay.split(/[^a-z0-9]+/);
    const variant = window.ConstanceCopilot && window.ConstanceCopilot.wordVariant;
    return S.q.split(/\s+/).every(w => hay.includes(w) || (!!variant && words.some(t => variant(w, t))));
  }
  function renderCats() {
    const c = counts();
    const items = [{ id: 'all', title: 'All settings', icon: '\u2630', n: S.settings.length }]
      .concat(S.cats.filter(x => c[x.id]).map(x => ({ id: x.id, title: x.title, icon: x.icon, n: c[x.id] })));
    $('cg-cats').innerHTML = '<h4 class="cg-cats__title">Categories</h4>' + items.map(x => `
      <button type="button" class="cg-cat ${S.cat === x.id ? 'active' : ''}" data-cat="${x.id}" aria-pressed="${S.cat === x.id}">
        <span class="cg-cat__ico">${x.icon}</span><span class="cg-cat__name">${esc(x.title)}</span><span class="cg-cat__n">${x.n}</span>
      </button>`).join('');
  }
  function renderChips() {
    $('cg-chips').innerHTML = CHIPS.map(([k, label]) =>
      `<button type="button" class="cg-chip" data-chip="${k}" aria-pressed="${S.chips.has(k)}">${label}</button>`).join('');
  }
  function renderHero(list) {
    if (S.q) {
      $('cg-hero').innerHTML = `<section class="panel cg-hero"><h2>Search results</h2><p>Matches for <strong>${esc(S.q)}</strong> in every category. Clear the search to go back to the category on the left.</p><div class="cg-meta">${list.length} setting${list.length === 1 ? '' : 's'} found</div></section>`;
      return;
    }
    const cat = S.cats.find(c => c.id === S.cat);
    if (!cat) {
      $('cg-hero').innerHTML = `<section class="panel cg-hero"><h2>All settings</h2><p>Every setting in the guide, grouped by what it affects. Use the categories on the left or search above.</p><div class="cg-meta">${S.settings.length} settings across ${S.cats.length} categories</div></section>`;
      return;
    }
    const extra = cat.id === 'match'
      ? `<div class="cg-callout"><strong>About confidence and product identification.</strong> There is no single setting called "confidence for identifying products". The settings that decide how products are recognised and matched are listed here: matching thresholds, similarity thresholds and matching methods. <em>Enable retech confidence calculation</em> is the switch that turns on the confidence score itself.</div>`
      : '';
    $('cg-hero').innerHTML = `<section class="panel cg-hero"><h2>${cat.icon} ${esc(cat.title)}</h2><p>${esc(cat.desc)}</p><div class="cg-meta">${list.length} of ${counts()[cat.id] || 0} settings shown</div>${extra}</section>`;
  }
  function renderList(list) {
    if (!list.length) return '<div class="cg-empty">No settings match these filters. Clear the search or pick another category.</div>';
    if (S.cat !== 'all') return list.map(r => rowHtml(r, r.name === S.sel)).join('');
    return S.cats.map(c => {
      const items = list.filter(r => r.category === c.id);
      if (!items.length) return '';
      return `<div class="cg-group"><h3>${c.icon} ${esc(c.title)}</h3><span>${items.length}</span></div>` +
        items.map(r => rowHtml(r, r.name === S.sel)).join('');
    }).join('');
  }
  function renderDetail() {
    const pane = $('cg-detail');
    const r = S.sel ? S.byName[S.sel] : null;
    pane.classList.toggle('open', S.mobileOpen && !!r);
    if (!r) {
      pane.innerHTML = '<div class="cg-empty">Pick a setting from the list to see what it does and what changes when it is changed.</div>';
      return;
    }
    pane.innerHTML = '<button type="button" class="btn btn--ghost btn--sm cg-back" data-back>&larr; Back to list</button>' + detailHtml(r);
  }
  // The knowledge base lists, for each setting, the Confluence pages that write its name out in full.
  // Read once per page load. A setting with no such page says so; nothing is guessed from similar words.
  function confHtml(r) {
    if (S.confIndex === null) {
      return S.confErr ? `<p class="cg-conf__note">${esc(S.confErr)}</p>` : '<p class="cg-conf__note">Looking for Confluence pages about this setting…</p>';
    }
    const pages = S.confIndex[r.name] || [];
    if (pages.length) {
      return pages.map(p => `<div class="cg-conf__hit"><a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.title)}</a>
        <span class="cg-conf__space">${esc(p.space || '')}${p.updated ? ' · updated ' + esc(String(p.updated).slice(0, 10)) : ''}</span>
        <p>${esc(p.snippet || '')}</p></div>`).join('') +
        '<p class="cg-conf__note">These pages write the setting name out in full, so they are about this setting.</p>';
    }
    const c = S.confSources.confluence;
    if (c && c.status !== 'ok') {
      return `<p class="cg-conf__note">Confluence pages are not loaded on this runner yet${c.error ? ' (' + esc(c.error) + ')' : ''}. The guide is shown without them.</p>`;
    }
    return '<p class="cg-conf__note">No Confluence page names this setting yet.</p>';
  }
  function loadConfIndex() {
    fetch('/api/runner/kb_settings_index', { cache: 'no-store' })
      .then(res => res.json().catch(() => ({})))
      .then(body => {
        if (body.pages) {
          S.confIndex = body.pages;
          S.confSources = body.sources || {};
          S.confErr = '';
        } else {
          S.confIndex = {};
          S.confSources = {};
          S.confErr = 'Confluence is not connected on this runner yet, so only the guide is shown.';
        }
        render();
      })
      .catch(() => {
        S.confIndex = {};
        S.confSources = {};
        S.confErr = 'The runner could not be reached for Confluence pages.';
        render();
      });
  }

  function render() {
    renderCats();
    renderChips();
    const list = S.settings.filter(passes);
    $('cg-total').textContent = `${list.length} setting${list.length === 1 ? '' : 's'} shown.`;
    if (!list.some(r => r.name === S.sel)) S.sel = list.length ? list[0].name : null;
    renderHero(list);
    $('cg-list').innerHTML = renderList(list);
    renderDetail();
    renderValuesStatus();
  }
  function setHash() {
    try {
      window.history.replaceState(null, '', S.sel ? '#setting=' + encodeURIComponent(S.sel) : window.location.pathname + window.location.search);
    } catch (e) { /* file:// or blocked history */ }
  }
  function selectSetting(name, scrollRow) {
    S.sel = name;
    if (isMobile()) S.mobileOpen = true;
    document.querySelectorAll('#cg-list .cg-row').forEach(el => el.setAttribute('aria-current', String(el.dataset.sel === name)));
    renderDetail();
    $('cg-detail').scrollTop = 0;
    setHash();
    if (scrollRow) {
      const el = document.querySelector(`#cg-list [data-sel="${CSS.escape(name)}"]`);
      if (el) el.scrollIntoView({ block: 'center' });
    }
  }

  // Open one setting from anywhere (used by the copilot): clear the filters so it is in the list.
  function openSetting(name) {
    if (!S.byName[name]) return;
    S.cat = 'all';
    S.q = '';
    S.chips.clear();
    $('cg-q').value = '';
    S.sel = name;
    render();
    selectSetting(name, true);
  }

  // ---------- events ----------
  function wireEvents() {
    $('cg-cats').addEventListener('click', e => {
      const b = e.target.closest('[data-cat]');
      if (!b) return;
      S.cat = b.dataset.cat;
      render();
    });
    $('cg-chips').addEventListener('click', e => {
      const b = e.target.closest('[data-chip]');
      if (!b) return;
      const k = b.dataset.chip;
      S.chips.has(k) ? S.chips.delete(k) : S.chips.add(k);
      render();
    });
    $('cg-list').addEventListener('click', e => {
      const b = e.target.closest('[data-sel]');
      if (b) selectSetting(b.dataset.sel, false);
    });
    $('cg-detail').addEventListener('click', e => {
      if (e.target.closest('[data-back]')) { S.mobileOpen = false; renderDetail(); return; }
      const copy = e.target.closest('[data-copy]');
      if (copy) {
        try {
          navigator.clipboard.writeText(copy.dataset.copy);
          copy.textContent = 'copied';
          setTimeout(() => { copy.textContent = 'copy'; }, 1200);
        } catch (err) { /* clipboard blocked */ }
        return;
      }
      const jump = e.target.closest('[data-jump]');
      if (!jump) return;
      const target = jump.dataset.jump;
      const r = S.byName[target];
      if (!r) return;
      S.q = '';
      $('cg-q').value = '';
      S.cat = r.category;
      S.chips.clear();
      S.sel = target;
      render();
      selectSetting(target, true);
    });
    $('cg-q').addEventListener('input', e => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { S.q = e.target.value.trim().toLowerCase(); render(); }, 120);
    });
    $('cg-inst').addEventListener('change', e => {
      S.inst = e.target.value;
      render();
      autoRead(S.inst);
    });
    $('cg-values-btn').addEventListener('click', () => {
      const box = $('cg-values');
      const open = box.hidden;
      box.hidden = !open;
      $('cg-values-btn').setAttribute('aria-expanded', String(open));
    });
    $('cg-values-form').addEventListener('submit', e => {
      e.preventDefault();
      const user = $('cg-values-user').value.trim();
      const pass = $('cg-values-pass').value;
      const code = $('cg-values-code').value.trim();
      $('cg-values-pass').value = ''; // never keep the password or code in the page after it is sent
      $('cg-values-code').value = '';
      if (!user || !pass) {
        renderValuesStatus('Enter the username and password for this instance.', true);
        return;
      }
      readLive(S.inst, user, pass, code);
    });
    $('cg-values-signout').addEventListener('click', () => signOut(S.inst));
    document.addEventListener('keydown', e => {
      const panel = $('panel-constance');
      if (!panel || panel.hidden) return;
      if (e.target.matches('input, textarea, select')) return;
      if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
      const rows = [...document.querySelectorAll('#cg-list .cg-row')];
      if (!rows.length) return;
      const i = rows.findIndex(x => x.dataset.sel === S.sel);
      const j = Math.min(rows.length - 1, Math.max(0, i + (e.key === 'ArrowDown' ? 1 : -1)));
      e.preventDefault();
      selectSetting(rows[j].dataset.sel, false);
      rows[j].scrollIntoView({ block: 'nearest' });
    });
  }

  // ---------- shell and start-up ----------
  function buildShell() {
    const root = $('constance-root');
    const glossary = GLOSSARY.map(([t, d]) => `<div><dt>${esc(t)}</dt><dd>${esc(d)}</dd></div>`).join('');
    root.innerHTML = `
      <section class="panel cg-head">
        <div class="panel__header">
          <h2>📘 Constance settings guide</h2>
          <p>What each Constance setting does, in plain words, what changes in the app when it is changed, and the technical details for developers. <span id="cg-total"></span></p>
        </div>
        <div class="cg-toolbar">
          <input id="cg-q" class="cg-search" type="search" placeholder="Search by what you want to change, e.g. &quot;blurry photos&quot;, &quot;compliance&quot;, &quot;SFTP&quot;" aria-label="Search settings">
          <label class="cg-inst-label">Instance
            <select id="cg-inst" class="ir-flow-input" aria-label="Instance for live values"></select>
          </label>
          <button type="button" class="btn btn--ghost btn--sm" id="cg-values-btn" aria-expanded="false" aria-controls="cg-values">Live values</button>
        </div>
        <div id="cg-values" class="cg-values" hidden>
          <p>The values of the selected instance are shown next to each setting. Sign in with the same username and password you use for that instance. The password is used for the sign-in only and is not kept. The runner keeps the sign-in for up to 8 hours, so the values are read again on their own until then. Nothing is stored in this browser.</p>
          <form id="cg-values-form" class="cg-values__form" autocomplete="on">
            <label>Username <input id="cg-values-user" type="text" autocomplete="username" required></label>
            <label>Password <input id="cg-values-pass" type="password" autocomplete="current-password" required></label>
            <label>Verification code <span class="cg-hint">(only if this account asks for one)</span> <input id="cg-values-code" type="text" inputmode="numeric" autocomplete="one-time-code"></label>
            <button type="submit" class="btn btn--sm" id="cg-values-read">Sign in and read values</button>
            <button type="button" class="btn btn--ghost btn--sm" id="cg-values-signout" hidden>Sign out of this instance</button>
          </form>
          <div class="cg-status" id="cg-status"></div>
        </div>
        <details class="cg-intro">
          <summary>New here? How to read this page</summary>
          <p>Pick a category on the left, or search for what you want to change. Click a setting to open its details on the right: what it does, what changes in the app, and the technical part for developers at the bottom. Use the arrow keys to move through the list.</p>
          <dl class="cg-glossary">${glossary}</dl>
        </details>
        <div class="cg-chips" id="cg-chips"></div>
      </section>
      <div id="cg-copilot-slot"></div>
      <div class="cg-body">
        <nav class="panel cg-cats" id="cg-cats" aria-label="Categories"></nav>
        <div class="cg-main">
          <div id="cg-hero"></div>
          <div class="cg-explorer">
            <section class="panel cg-list" id="cg-list" aria-label="Settings in this category"></section>
            <section class="panel cg-detail" id="cg-detail" aria-live="polite"></section>
          </div>
        </div>
      </div>`;
    wireEvents();
    if (window.ConstanceCopilot) {
      window.ConstanceCopilot.mount($('cg-copilot-slot'), {
        open: openSetting,
        instanceSlug: () => S.inst,
        instanceName: instLabel,
        instanceValues: instValues,
        instanceLive: () => S.live[S.inst] || null,
        confPages: name => (S.confIndex && S.confIndex[name]) || [],
        // Settings whose live value differs from the code default, for "which settings differ" questions.
        changedSettings: () => {
          const live = S.live[S.inst];
          if (!live) return null;
          if (live.status !== 'ok') return { status: live.status, message: live.message };
          const items = S.settings.filter(r => compare(r).state === 'changed').map(r => ({ rec: r, value: compare(r).v }));
          return { status: 'ok', items, total: S.settings.length, fetchedAt: live.fetchedAt };
        },
      });
    }
  }

  function load() {
    if (S.loaded || S.loading) return S.loading;
    S.loading = fetch(DATA_URL, { cache: 'no-cache' })
      .then(res => { if (!res.ok) throw new Error(`HTTP ${res.status}`); return res.json(); })
      .then(json => {
        S.settings = json.settings || [];
        S.cats = json.categories || [];
        S.byName = Object.fromEntries(S.settings.map(r => [r.name, r]));
        S.loaded = true;
        if (window.ConstanceCopilot) window.ConstanceCopilot.setData(S.settings);
        // A link such as #setting=NAME opens that setting directly.
        let startName = '';
        try { startName = decodeURIComponent((window.location.hash.match(/setting=([^&]+)/) || [])[1] || ''); } catch (e) { /* bad encoding */ }
        if (S.byName[startName]) { S.sel = startName; S.cat = S.byName[startName].category; }
        setupInstances();
        render();
      })
      .catch(err => {
        S.loading = null;
        $('cg-list').innerHTML = `<div class="cg-empty">The guide reads its data from the automation runner, which this copy of the dashboard cannot reach (${esc(err.message)}). Open the dashboard on the runner server to use it.</div>`;
      });
    return S.loading;
  }

  function init() {
    if (!$('constance-root')) return;
    if (!$('cg-list')) buildShell();
    // Opening the tab reads the selected instance's values again, when a sign-in is kept for it.
    load().then(() => autoRead(S.inst));
    if (S.confIndex === null) loadConfIndex();
  }

  window.ConstanceGuide = { init, open: openSetting };
})(window, document);
