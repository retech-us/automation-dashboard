/*
 * Constance copilot: answers questions about the settings from the guide's own
 * knowledge base (the same records the list and details show). No language model
 * and no external service is used; ranking is a weighted keyword search.
 */
(function (window, document) {
  'use strict';

  const STOP = new Set([
    'a', 'an', 'the', 'is', 'are', 'was', 'were', 'be', 'what', 'which', 'who', 'how', 'do', 'does', 'did',
    'of', 'to', 'in', 'on', 'for', 'and', 'or', 'my', 'i', 'it', 'its', 'this', 'that', 'with', 'should',
    'when', 'can', 'if', 'at', 'by', 'from', 'me', 'show', 'tell', 'about', 'setting', 'settings', 'value',
    'values', 'default', 'why', 'there', 'any', 'some', 'we', 'our', 'you', 'your', 'not'
  ]);
  // How much each field counts for a match. Titles and names say what a setting is; the rest explain it.
  const FIELDS = { title: 4, name: 3, category_title: 2, areas: 2, plain: 2, impact: 2, help: 1 };
  const EXAMPLES = ['blurry photos', 'compliance', 'SFTP', 'product matching'];
  // Plain words for the short forms the guide's glossary defines. Must match SYNONYMS in kb_search.py.
  const SYNONYMS = [['out of stock', ['oos']], ['on shelf availability', ['osa']], ['ftp', ['sftp']], ['fingerprint', ['feature', 'vector']]];
  const MAX_HITS = 5;

  let docs = [];        // [{ rec, terms: Map<token, weight> }]
  let df = new Map();   // token -> number of settings that contain it
  let byName = new Map();
  let ready = false;
  let api = null;
  let slot = null;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function stem(t) { return t.length > 4 && t.endsWith('s') && !t.endsWith('ss') ? t.slice(0, -1) : t; }
  // The same word, or two words that share their start (blurry / blur / blurriness). Same rule as kb_search.py.
  const MIN_SHARED = 4;
  const VARIANT_WEIGHT = 0.6;
  function wordVariant(q, t) {
    if (q === t) return 1;
    const n = Math.min(q.length, t.length);
    let p = 0;
    while (p < n && q[p] === t[p]) p++;
    return p >= MIN_SHARED && p >= n - 2 ? VARIANT_WEIGHT : 0;
  }
  function tokens(text) {
    return String(text == null ? '' : text).toLowerCase()
      .split(/[^a-z0-9]+/)
      .filter(t => t.length > 1 && !STOP.has(t))
      .map(stem);
  }
  function fieldText(rec, f) {
    const v = rec[f];
    return Array.isArray(v) ? v.join(' ') : v;
  }
  function firstSentence(text, max) {
    const s = String(text || '').replace(/\s+/g, ' ').trim();
    const m = s.match(/^.*?[.!?](\s|$)/);
    let out = m ? m[0].trim() : s;
    if (out.length > max) out = out.slice(0, max - 1).trimEnd() + '…';
    return out;
  }
  function clip(text, max) {
    const s = String(text || '').replace(/\s+/g, ' ').trim();
    return s.length > max ? s.slice(0, max - 1).trimEnd() + '…' : s;
  }
  function fmtVal(v) { return typeof v === 'string' ? v : JSON.stringify(v); }

  function buildIndex(settings) {
    docs = [];
    df = new Map();
    byName = new Map();
    settings.forEach(rec => {
      byName.set(rec.name, rec);
      const terms = new Map();
      Object.keys(FIELDS).forEach(f => {
        tokens(fieldText(rec, f)).forEach(t => terms.set(t, (terms.get(t) || 0) + FIELDS[f]));
      });
      terms.forEach((_, t) => df.set(t, (df.get(t) || 0) + 1));
      docs.push({ rec, terms });
    });
  }

  // A word in the question that is exactly a setting name answers it directly.
  function exactName(raw) {
    for (const w of raw.split(/\s+/)) {
      const c = w.replace(/[^A-Za-z0-9_]/g, '');
      if (c && byName.has(c)) return byName.get(c);
      if (c && byName.has(c.toUpperCase())) return byName.get(c.toUpperCase());
    }
    return null;
  }

  function search(raw) {
    const exact = exactName(raw);
    const qTerms = [...new Set(tokens(raw))];
    const lowered = raw.toLowerCase();
    SYNONYMS.forEach(([phrase, terms]) => {
      if (lowered.includes(phrase)) terms.forEach(t => { if (!qTerms.includes(t)) qTerms.push(t); });
    });
    const N = docs.length || 1;
    // Each question word maps to the index words it matches (itself, and variants such as blur for blurry).
    const vocab = [...df.keys()];
    const expansion = new Map(qTerms.map(q => {
      const found = new Map();
      vocab.forEach(t => { const f = wordVariant(q, t); if (f) found.set(t, f); });
      return [q, found];
    }));
    const hits = [];
    docs.forEach(d => {
      let score = 0;
      const matched = [];
      expansion.forEach((found, q) => {
        let best = 0;
        d.terms.forEach((w, t) => {
          const f = found.get(t);
          if (f) best = Math.max(best, w * f * Math.log(1 + N / df.get(t)));
        });
        if (best > 0) { score += best; matched.push(q); }
      });
      if (score > 0) hits.push({ rec: d.rec, score, matched });
    });
    hits.sort((a, b) => b.score - a.score || a.rec.name.localeCompare(b.rec.name));
    return { exact, qTerms, total: hits.length, hits: hits.slice(0, MAX_HITS) };
  }

  function instanceLine(rec) {
    if (!api || !api.instanceValues) return '';
    const vals = api.instanceValues() || {};
    if (!(rec.name in vals)) return '';
    return `<div class="cg-ask-meta">Your value for ${esc(api.instanceName())}: <code>${esc(fmtVal(vals[rec.name]))}</code> (default <code>${esc(rec.default_text)}</code>)</div>`;
  }

  function exactCard(rec) {
    return `<article class="cg-ask-card">
      <h4>${esc(rec.title)}</h4>
      <div class="cg-ask-meta"><code>${esc(rec.name)}</code> · ${esc(rec.category_title)}</div>
      <p><strong>Default:</strong> <code>${esc(rec.default_text)}</code></p>
      <p>${esc(clip(rec.plain, 400))}</p>
      <p><strong>Changes in the app:</strong> ${esc(clip(rec.impact, 400))}</p>
      ${instanceLine(rec)}
      <button type="button" class="btn btn--ghost btn--sm" data-open="${esc(rec.name)}">Open full details</button>
    </article>`;
  }

  function hitCard(h) {
    const rec = h.rec;
    return `<article class="cg-ask-card">
      <h4>${esc(rec.title)}</h4>
      <div class="cg-ask-meta"><code>${esc(rec.name)}</code> · ${esc(rec.category_title)} · default <code>${esc(rec.default_text)}</code></div>
      <p>${esc(firstSentence(rec.plain, 240))}</p>
      <p><strong>Changes in the app:</strong> ${esc(firstSentence(rec.impact, 240))}</p>
      ${instanceLine(rec)}
      <button type="button" class="btn btn--ghost btn--sm" data-open="${esc(rec.name)}">Open full details</button>
    </article>`;
  }

  function safeUrl(u) { return /^https?:\/\//i.test(String(u || '')) ? String(u) : ''; }

  function kbInstanceLine(item) {
    const inst = item.instance;
    if (!inst) return '';
    const label = esc(inst.slug);
    if (inst.live) {
      if (!inst.stored) return `<div class="cg-ask-meta">Not set in ${label} (live), so the default applies.</div>`;
      return `<div class="cg-ask-meta">${label} value (live): <code>${esc(inst.value)}</code>${inst.changed ? ' (differs from default)' : ' (same as default)'}, read ${esc(inst.refreshed_at || 'just now')}</div>`;
    }
    if (inst.status === 'ok' || inst.status === 'stale') {
      // Older daily snapshot: shown only when live values are not available, and labelled as such.
      if (!inst.stored) return `<div class="cg-ask-meta">Not in the daily snapshot for ${label}, so the default applies.</div>`;
      return `<div class="cg-ask-meta">${label} value: <code>${esc(inst.value)}</code>${inst.changed ? ' (differs from default' : ' (same as default'}, daily snapshot), as of ${esc(inst.refreshed_at || 'unknown')}${inst.status === 'stale' ? ' — stale, last good read' : ''}</div>`;
    }
    if (inst.status === 'unknown') return `<div class="cg-ask-meta">Read live values for ${label} in the Constance tab to see its current value.</div>`;
    return `<div class="cg-ask-meta">Live values for ${label} are not available (${esc(inst.status)}).</div>`;
  }

  // Live values the guide has read from the instance (username and password entered in the Constance tab).
  function liveSnapshot() {
    return api && api.instanceLive ? api.instanceLive() : null;
  }
  function withLive(item) {
    const live = liveSnapshot();
    if (!live || live.status !== 'ok' || !item.instance) return item;
    const stored = Object.prototype.hasOwnProperty.call(live.values, item.name);
    const value = stored ? fmtVal(live.values[item.name]) : '';
    const changed = stored && value.trim().toLowerCase() !== String(item.default || '').trim().toLowerCase();
    const instance = { slug: item.instance.slug, status: 'ok', live: true, stored, value, changed, refreshed_at: live.fetchedAt };
    return Object.assign({}, item, { instance });
  }
  function liveNote(slug) {
    const live = liveSnapshot();
    if (!live) return `<div class="cg-ask-meta">Read live values for ${esc(slug)} in the Constance tab (Live values) to see its current values.</div>`;
    if (live.status === 'loading') return `<div class="cg-ask-meta">Reading live values for ${esc(slug)}…</div>`;
    if (live.status !== 'ok') return `<div class="cg-ask-meta">${esc(live.message || 'Live values are not available.')}</div>`;
    return `<div class="cg-ask-meta">Live values for ${esc(slug)} read ${esc(live.fetchedAt || 'just now')}.</div>`;
  }

  // The Confluence pages that write this setting's name out in full (the same list the details panel shows).
  function confLine(name) {
    const pages = api && api.confPages ? api.confPages(name) : [];
    if (!pages.length) return '';
    const links = pages.slice(0, 2).map(p => {
      const link = safeUrl(p.url);
      return link ? `<a href="${esc(link)}" target="_blank" rel="noopener">${esc(p.title)}</a>` : esc(p.title);
    }).join(' · ');
    const more = pages.length > 2 ? ` (+${pages.length - 2} more in the details)` : '';
    return `<div class="cg-ask-meta">Confluence: ${links}${more}</div>`;
  }

  function kbSettingCard(item) {
    return `<article class="cg-ask-card">
      <h4>${esc(item.title)}</h4>
      <div class="cg-ask-meta"><code>${esc(item.name)}</code> · ${esc(item.category)} · default <code>${esc(item.default)}</code></div>
      <p>${esc(clip(item.explanation, 400))}</p>
      <p><strong>Changes in the app:</strong> ${esc(clip(item.impact, 400))}</p>
      ${kbInstanceLine(item)}
      ${confLine(item.name)}
      <button type="button" class="btn btn--ghost btn--sm" data-open="${esc(item.name)}">Open full details</button>
    </article>`;
  }

  function kbPassageCard(p) {
    const link = safeUrl(p.url);
    const title = link ? `<a href="${esc(link)}" target="_blank" rel="noopener">${esc(p.title)}</a>` : esc(p.title);
    return `<article class="cg-ask-card">
      <h4>${title}</h4>
      <div class="cg-ask-meta">Confluence${p.space ? ' · ' + esc(p.space) : ''}${p.updated ? ' · updated ' + esc(String(p.updated).slice(0, 10)) : ''}</div>
      <p>${esc(p.snippet)}</p>
    </article>`;
  }

  function renderKb(data, q) {
    const footer = '<div class="cg-ask-meta">Answers come only from the knowledge base and the instance\u2019s live values. No AI language model is used.</div>';
    data = Object.assign({}, data, { settings: (data.settings || []).map(withLive) });
    const conf = (data.sources || {}).confluence || {};
    const built = data.built_at ? `Knowledge base built ${esc(data.built_at)}` : 'Knowledge base';
    const confNote = conf.status === 'ok' ? '' : ` · Confluence ${esc(conf.status || 'unknown')}`;
    const slug = api && api.instanceSlug ? api.instanceSlug() : '';
    const head = `<div class="cg-ask-meta">${built}${confNote}</div>` + (slug ? liveNote(slug) : '');
    if (data.empty) {
      return head + `<div class="cg-ask-card"><p>Nothing in the knowledge base matches those words. Try words from a setting title or a Confluence page title.</p></div>` + footer;
    }
    const parts = [head];
    if (data.settings.length) parts.push(`<div class="cg-ask-meta">Settings for <strong>${esc(q)}</strong>:</div>`, ...data.settings.map(kbSettingCard));
    if (data.passages.length) parts.push(`<div class="cg-ask-meta">Confluence passages:</div>`, ...data.passages.map(kbPassageCard));
    return parts.join('') + footer;
  }

  function answerLocal(q, note) {
    const res = search(q);
    const footer = '<div class="cg-ask-meta">Answers come only from the guide\u2019s records. No AI language model is used.</div>';
    if (res.exact) return note + exactCard(res.exact) + footer;
    if (!res.hits.length) {
      return note + `<div class="cg-ask-card"><p>No setting matches those words. Try words from a setting title, such as ${EXAMPLES.map(e => `<em>${esc(e)}</em>`).join(', ')}, or a setting name.</p></div>${footer}`;
    }
    const more = res.total > res.hits.length ? ` (showing the top ${res.hits.length} of ${res.total})` : '';
    return note + `<div class="cg-ask-meta">Best matches for <strong>${esc(q)}</strong>${more}:</div>` + res.hits.map(hitCard).join('') + footer;
  }

  // "Which settings differ from default?" is answered from the instance's live values, which only the page holds.
  const CHANGED_Q = /\b(which|list|show|how many)\b[^.?!]*\b(differ\w*|changed|non-?default|not (?:the )?default|modified)\b/i;
  const CHANGED_LIMIT = 40;
  function renderChanged(q) {
    const footer = '<div class="cg-ask-meta">Compared with the default in the code, for the live values read from the instance. Settings with no default in the code are not listed.</div>';
    const res = api.changedSettings ? api.changedSettings() : null;
    const name = api.instanceName ? api.instanceName() : 'this instance';
    if (!res) return `<div class="cg-ask-card"><p>Read the live values for ${esc(name)} in the Constance tab first, then ask again.</p></div>${footer}`;
    if (res.status !== 'ok') return `<div class="cg-ask-card"><p>${esc(res.message || 'Live values are not available for ' + name + '.')}</p></div>${footer}`;
    if (!res.items.length) return `<div class="cg-ask-meta">Live values for <strong>${esc(name)}</strong>, read ${esc(res.fetchedAt || 'just now')}</div><div class="cg-ask-card"><p>No setting differs from its default on ${esc(name)}.</p></div>${footer}`;
    const shown = res.items.slice(0, CHANGED_LIMIT).map(i => `<li><strong>${esc(i.rec.title)}</strong> <code>${esc(i.rec.name)}</code>: default <code>${esc(i.rec.default_text)}</code>, now <code>${esc(fmtVal(i.value))}</code></li>`).join('');
    const more = res.items.length > CHANGED_LIMIT ? `<div class="cg-ask-meta">Showing ${CHANGED_LIMIT} of ${res.items.length}. Use the Changed filter in the guide for the full list.</div>` : '';
    return `<div class="cg-ask-meta">Live values for <strong>${esc(name)}</strong>, read ${esc(res.fetchedAt || 'just now')}: ${res.items.length} of ${res.total} settings differ from default.</div><div class="cg-ask-card"><ul>${shown}</ul></div>${more}${footer}`;
  }

  let askSeq = 0;
  function answer(raw) {
    const out = slot.querySelector('#cg-ask-answer');
    const q = String(raw || '').trim();
    if (!q) { out.innerHTML = ''; return; }
    if (!ready) { out.innerHTML = '<div class="cg-ask-meta">The guide data is still loading. Try again in a moment.</div>'; return; }
    if (CHANGED_Q.test(q)) { out.innerHTML = renderChanged(q); return; }
    const seq = ++askSeq;
    out.innerHTML = '<div class="cg-ask-meta">Looking up the answer…</div>';
    const slug = api.instanceSlug ? api.instanceSlug() : '';
    const url = `/api/runner/kb_search?q=${encodeURIComponent(q)}&instance=${encodeURIComponent(slug)}`;
    fetch(url, { cache: 'no-cache' })
      .then(res => res.json().then(body => ({ ok: res.ok, status: res.status, body })))
      .then(({ ok, status, body }) => {
        if (seq !== askSeq) return;
        if (ok) { out.innerHTML = renderKb(body, q); return; }
        const note = status === 404
          ? '<div class="cg-ask-meta">The knowledge base is not built on this runner yet, so only the guide records are searched.</div>'
          : `<div class="cg-ask-meta">${esc(body.message || 'The knowledge base could not answer.')} Showing guide records only.</div>`;
        out.innerHTML = answerLocal(q, note);
      })
      .catch(() => {
        if (seq !== askSeq) return;
        out.innerHTML = answerLocal(q, '<div class="cg-ask-meta">The runner cannot be reached from this copy of the dashboard. Showing guide records only.</div>');
      });
  }

  // The copilot is a floating button and panel, placed like the Agent Center. Its box takes a question,
  // so it is a plain text box, not a search field.
  function mount(target, options) {
    slot = target;
    api = options || {};
    const chips = EXAMPLES.map(e => `<button type="button" class="cg-chip" data-ex="${esc(e)}">${esc(e)}</button>`).join(' ');
    slot.innerHTML = `
      <button type="button" class="agent-center-toggle" id="cg-copilot-toggle" aria-expanded="false" aria-controls="cg-copilot-panel">🤖 Ask the copilot</button>
      <aside class="agent-center-panel" id="cg-copilot-panel" hidden aria-label="Ask the settings copilot">
        <header class="agent-center-panel__header">
          <div>
            <p class="chat-kicker">Settings copilot</p>
            <h2>Ask the copilot</h2>
            <p>Ask in your own words about any setting, for example what a setting changes or what it is set to. The answer comes from the settings guide.</p>
          </div>
          <button id="cg-copilot-close" class="btn btn--ghost" type="button">Close</button>
        </header>
        <form class="agent-center-controls" id="cg-ask-form">
          <label for="cg-ask">Your question</label>
          <textarea id="cg-ask" class="ir-flow-input agent-center-question" rows="2" placeholder="e.g. what happens to blurry photos?"></textarea>
          <div class="cg-copilot__examples">Try: ${chips}</div>
          <button type="submit" class="btn btn--primary">Ask</button>
        </form>
        <div id="cg-ask-answer" class="cg-copilot__answer agent-center-result" aria-live="polite"></div>
      </aside>`;

    const panel = slot.querySelector('#cg-copilot-panel');
    const toggle = slot.querySelector('#cg-copilot-toggle');
    const box = slot.querySelector('#cg-ask');
    function setOpen(open) {
      panel.hidden = !open;
      toggle.setAttribute('aria-expanded', String(open));
      if (open) box.focus();
    }
    toggle.addEventListener('click', () => setOpen(panel.hidden));
    slot.querySelector('#cg-copilot-close').addEventListener('click', () => { setOpen(false); toggle.focus(); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && !panel.hidden) setOpen(false); });

    slot.querySelector('#cg-ask-form').addEventListener('submit', e => {
      e.preventDefault();
      answer(box.value);
    });
    box.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        answer(box.value);
      }
    });
    slot.addEventListener('click', e => {
      const ex = e.target.closest('[data-ex]');
      if (ex) {
        box.value = ex.dataset.ex;
        answer(ex.dataset.ex);
        return;
      }
      const open = e.target.closest('[data-open]');
      if (open && api.open) {
        setOpen(false);
        api.open(open.dataset.open);
      }
    });
  }

  function setData(settings) {
    buildIndex(settings || []);
    ready = true;
  }

  window.ConstanceCopilot = { mount, setData, wordVariant };
})(window, document);
