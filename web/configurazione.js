// Pannello delle impostazioni (menu laterale, card): admin (mode "admin", scrive .env) e amministratore
// ("user", scrive nel database).
// I moduli si disegnano dallo schema del server (impostazioni.py); /api/check convalida mentre si
// scrive, /api/save salva. Pagine in più: window.CONFIG_PAGES. Mai innerHTML con dati.
(function () {
  'use strict';

  // --- Icone (tracciati 24x24 in stile Material) e colori delle sezioni ----------------------
  const ICONS = {
    dashboard: 'M3 13h8V3H3zm0 8h8v-6H3zm10 0h8V11h-8zm0-18v6h8V3z',
    people: 'M16 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zm-8 0a3 3 0 1 0 0-6 3 3 0 0 0 0 6zm0 2c-2.7 0-6 1.3-6 4v2h12v-2c0-2.7-3.3-4-6-4zm8 0-1 .1c1.2.9 2 2.1 2 3.9v2h5v-2c0-2.7-3.3-4-6-4z',
    database: 'M12 3c-4.4 0-8 1.3-8 3v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6c0-1.7-3.6-3-8-3zm0 2c3.6 0 6 .9 6 1s-2.4 1-6 1-6-.9-6-1 2.4-1 6-1zm6 13c0 .1-2.4 1-6 1s-6-.9-6-1v-2.5c1.5.6 3.6 1 6 1s4.500-.4 6-1zm0-5c0 .1-2.400 1-6 1s-6-.9-6-1v-2.500c1.500.6 3.600 1 6 1s4.500-.4 6-1z',
    contatti: 'M19 3H5a2 2 0 0 0-2 2v14h18V5a2 2 0 0 0-2-2zm-7 3a3 3 0 1 1 0 6 3 3 0 0 1 0-6zm6 12H6v-1c0-2 4-3.100 6-3.100s6 1.100 6 3.100z',
    generale: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm6.9 6h-2.9a15.7 15.7 0 0 0-1.4-3.6A8 8 0 0 1 18.9 8zM12 4c.8 1.2 1.5 2.5 1.9 4h-3.8c.4-1.5 1.1-2.8 1.9-4zM4.3 14a8.2 8.2 0 0 1 0-4h3.4a16.5 16.5 0 0 0 0 4zm.8 2h2.9c.3 1.3.8 2.5 1.4 3.6A8 8 0 0 1 5.1 16zM8 8H5.1a8 8 0 0 1 4.3-3.6C8.8 5.5 8.3 6.7 8 8zm4 12c-.8-1.2-1.5-2.5-1.9-4h3.8c-.4 1.5-1.1 2.8-1.9 4zm2.3-6H9.7a14.7 14.7 0 0 1 0-4h4.6a14.7 14.7 0 0 1 0 4zm.3 5.6c.6-1.1 1.1-2.3 1.4-3.6h2.9a8 8 0 0 1-4.3 3.6zm1.8-5.6a16.5 16.5 0 0 0 0-4h3.4a8.2 8.2 0 0 1 0 4z',
    modello: 'M9 9h6v6H9zm12 2V9h-2V7a2 2 0 0 0-2-2h-2V3h-2v2h-2V3H9v2H7a2 2 0 0 0-2 2v2H3v2h2v2H3v2h2v2a2 2 0 0 0 2 2h2v2h2v-2h2v2h2v-2h2a2 2 0 0 0 2-2v-2h2v-2h-2v-2zm-4 6H7V7h10z',
    web: 'M20 2H4a2 2 0 0 0-2 2v18l4-4h14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2zM6 9h12v2H6zm8 5H6v-2h8zm4-6H6V6h12z',
    telegram: 'M2 21l21-9L2 3v7l15 2-15 2z',
    whatsapp: 'M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.25 11.4 11.4 0 0 0 3.6.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1z',
    cedhouse: 'M17 11V3H7v4H3v14h8v-4h2v4h8V11zM7 19H5v-2h2zm0-4H5v-2h2zm0-4H5V9h2zm4 4H9v-2h2zm0-4H9V9h2zm0-4H9V5h2zm4 8h-2v-2h2zm0-4h-2V9h2zm0-4h-2V5h2zm4 12h-2v-2h2zm0-4h-2v-2h2z',
    gestendo: 'M22.7 19l-9.1-9.1c.9-2.3.4-5-1.5-6.9-2-2-5-2.4-7.4-1.3L9 6 6 9 1.6 4.7C.4 7.1.9 10.1 2.9 12.1c1.9 1.9 4.6 2.4 6.9 1.5l9.1 9.1c.4.4 1 .4 1.4 0l2.3-2.3c.5-.4.5-1.1.1-1.4z',
    email: 'M20 4H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2zm0 4-8 5-8-5V6l8 5 8-5z',
    avanzate: 'M3 17v2h6v-2zM3 5v2h10V5zm10 16v-2h8v-2h-8v-2h-2v6zM7 9v2H3v2h4v2h2V9zm14 4v-2H11v2zm-6-4h2V7h4V5h-4V3h-2z',
    riepilogo: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm-2 15-5-5 1.4-1.4 3.6 3.6 7.6-7.6L19 8z',
    conversazioni: 'M20 2H4a2 2 0 0 0-2 2v18l4-4h14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2zM6 9h12v2H6zm8 5H6v-2h8zm4-6H6V6h12z',
    documenti: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zm2 16H8v-2h8zm0-4H8v-2h8zm-3-5V3.500L18.500 9z',
    sessioni: 'M3 13h2v-2H3zm0 4h2v-2H3zm0-8h2V7H3zm4 4h14v-2H7zm0 4h14v-2H7zM7 7v2h14V7z',
    canali: 'M21 6h-2v9H6v2a1 1 0 0 0 1 1h11l4 4V7a1 1 0 0 0-1-1zm-4 6V3a1 1 0 0 0-1-1H3a1 1 0 0 0-1 1v14l4-4h10a1 1 0 0 0 1-1z',
    connettori: 'M20.5 11H19V7a2 2 0 0 0-2-2h-4V3.5a2.5 2.5 0 0 0-5 0V5H4a2 2 0 0 0-2 2v3.8h1.5a2.7 2.7 0 0 1 0 5.4H2V20a2 2 0 0 0 2 2h3.8v-1.5a2.7 2.7 0 0 1 5.4 0V22H17a2 2 0 0 0 2-2v-4h1.5a2.5 2.5 0 0 0 0-5z',
    menu: 'M3 18h18v-2H3zm0-5h18v-2H3zm0-7v2h18V6z',
    save: 'M17 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V7zm-5 16a3 3 0 1 1 0-6 3 3 0 0 1 0 6zm3-10H5V5h10z',
    chevron: 'M10 6 8.6 7.4 13.2 12l-4.6 4.6L10 18l6-6z',
    back: 'M20 11H7.8l5.6-5.6L12 4l-8 8 8 8 1.4-1.4L7.8 13H20z',
    warning: 'M1 21h22L12 2zm12-3h-2v-2h2zm0-4h-2v-4h2z',
    info: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 15h-2v-6h2zm0-8h-2V7h2z',
    error: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 15h-2v-2h2zm0-4h-2V7h2z',
    power: 'M13 3h-2v10h2zm4.8 2.2-1.4 1.4A6.9 6.9 0 0 1 19 12a7 7 0 1 1-11.4-5.4L6.2 5.2A9 9 0 1 0 21 12c0-2.7-1.2-5.2-3.2-6.8z',
    bolt: 'M7 2v11h3v9l7-12h-4l4-8z',
    settings: 'M19.4 13a7.5 7.5 0 0 0 0-2l2.1-1.6-2-3.5-2.5 1a7.3 7.3 0 0 0-1.7-1L15 3h-4l-.4 2.6a7.3 7.3 0 0 0-1.7 1l-2.5-1-2 3.5L6.6 11a7.5 7.5 0 0 0 0 2l-2.1 1.6 2 3.5 2.5-1c.5.4 1.1.7 1.7 1L11 21h4l.4-2.6c.6-.3 1.2-.6 1.7-1l2.5 1 2-3.5zM13 15.5a3.5 3.5 0 1 1 0-7 3.5 3.5 0 0 1 0 7z',
    check: 'M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z',
    rocket: 'M12 2.5s4.5 2 4.5 9.5l2 3.5-3 1.5h-7l-3-1.5 2-3.5c0-7.5 4.5-9.5 4.5-9.5zm0 7a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3zM9.5 18h5l-1 3h-3z',
  };
  const COLORS = {
    generale: '#1976d2', database: '#1976d2', contatti: '#1976d2', modello: '#7b1fa2', web: '#00897b', telegram: '#229ed9', whatsapp: '#1faa53',
    cedhouse: '#5e35b1', gestendo: '#ef6c00', email: '#c62828', avanzate: '#546e7a', riepilogo: '#2e7d32',
  };
  const GROUP_PAGES = {
    Canali: { id: 'canali', title: 'Canali', icon: 'canali',
      subtitle: 'Come i condomini scrivono al bot: attiva i canali che vuoi offrire e configurali.' },
    Connettori: { id: 'connettori', title: 'Connettori', icon: 'connettori',
      subtitle: 'Sistemi esterni a cui il bot si collega con le credenziali dello studio.' },
  };

  const S = {
    sections: [], fields: {}, sectionOf: {}, values: {}, secretsSet: new Set(), clear: new Set(),
    touched: new Set(), result: { errors: {}, warnings: {}, status: {} }, meta: {}, mode: 'user', vars: {}, pages: [],
    current: 'benvenuto', sub: '', dirty: false, showAll: false, done: false, tests: {},
    openTrees: new Set(['canali', 'connettori']),
  };
  const $ = (id) => document.getElementById(id);
  const $page = $('page'), $nav = $('nav'), $crumbs = $('crumbs'), $saveState = $('save-state'), $saveBtn = $('save-btn');

  // --- Utilità -----------------------------------------------------------------------------
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'style' && typeof v === 'object') {
        for (const [p, val] of Object.entries(v)) {
          if (p.startsWith('--')) node.style.setProperty(p, val); else node.style[p] = val;
        }
      }
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else if (k in node && typeof v !== 'string') node[k] = v;
      else node.setAttribute(k, v === true ? '' : v);
    }
    for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) node.append(c);
    return node;
  }
  function icon(name, cls) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('class', 'i' + (cls ? ' ' + cls : ''));
    svg.setAttribute('aria-hidden', 'true');
    const p = document.createElementNS(ns, 'path');
    p.setAttribute('d', ICONS[name] || ICONS.settings);
    svg.append(p);
    return svg;
  }
  const colorOf = (id) => ({ '--card-color': COLORS[id] || 'var(--primary)' });
  function avatar(id, small, off) {
    return el('span', { class: 'avatar' + (small ? ' sm' : '') + (off ? ' off' : ''), style: colorOf(id) }, icon(id));
  }
  const on = (key) => String(S.values[key] || '').toLowerCase() === 'true';
  const matches = (cond) => Object.entries(cond || {}).every(([k, w]) => (Array.isArray(w) ? w : [w]).includes(S.values[k] || ''));
  const sectionOn = (s) => !s.toggle || on(s.toggle);
  const fieldVisible = (f) => f.key === S.sectionOf[f.key].toggle || (sectionOn(S.sectionOf[f.key]) && matches(f.show_if));
  const config = () => S.sections.filter((s) => !s.kind);
  const byGroup = (g) => S.sections.filter((s) => s.group === g);
  const errorCount = (s) => (s.fields || []).filter((f) => S.result.errors[f.key]).length;

  function random(kind) {
    const pick = (alphabet, n) => {
      const buf = new Uint32Array(n);
      crypto.getRandomValues(buf);
      return Array.from(buf, (x) => alphabet[x % alphabet.length]).join('');
    };
    if (kind === 'code5') return pick('ABCDEFGHJKLMNPQRSTUVWXYZ23456789', 5);
    if (kind === 'token') return pick('0123456789abcdef', 48);
    return pick('ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789', 32);
  }
  const template = (t) => t.replace(/\{([A-Z_]+)\}/g, (_, k) => S.values[k] || S.vars[k] || (k === 'PUBLIC_HOST' ? 'nome-di-dominio' : ''));
  let toastTimer;
  function toast(text, isErr) {
    const t = $('toast');
    t.textContent = text;
    t.className = 'toast' + (isErr ? ' err' : '');
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 3500);
  }
  async function copy(text) {
    try { await navigator.clipboard.writeText(text); toast('Copiato negli appunti'); } catch { toast('Copia non riuscita', true); }
  }

  // Stato di una sezione per badge e card: [classe, testo]
  function statusBadge(s) {
    const st = S.result.status[s.id];
    if (st === 'off') return ['secondary', 'Spento'];
    if (st === 'err') { const n = errorCount(s); return ['danger', n ? `${n} da completare` : 'Da completare']; }
    if (st === 'warn') return ['warning', s.toggle ? 'Attivo · avvisi' : 'Avvisi'];
    return ['success', s.toggle ? 'Attivo' : 'Completo'];
  }
  function badge(s, short) {
    const [cls, text] = statusBadge(s);
    const st = S.result.status[s.id];
    const label = short ? ({ off: 'off', err: String(errorCount(s) || '!'), warn: '!', ok: s.toggle ? 'on' : '✓' }[st] || '') : text;
    return el('span', { class: 'badge ' + cls, title: text, text: label });
  }

  // --- Server ------------------------------------------------------------------------------
  function payload() {
    const values = {};
    for (const f of Object.values(S.fields)) {
      if (f.type === 'info') continue;
      const v = S.values[f.key] ?? '';
      if (f.type === 'secret' && !v) continue;  // vuoto = conserva il valore salvato
      values[f.key] = v;
    }
    return { values, clear: [...S.clear] };
  }
  async function post(url, body) {
    const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (res.status === 401) { S.dirty = false; location.href = 'login'; }
    let data = {};
    try { data = await res.json(); } catch { /* risposta vuota */ }
    if (!res.ok && !data.errors) throw new Error(data.error || `Errore ${res.status}`);
    return data;
  }
  // Per le pagine aggiuntive (CONFIG_PAGES)
  async function request(method, url, body) {
    const res = await fetch(url, body === undefined ? { method } : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (res.status === 401) { S.dirty = false; location.href = 'login'; }
    const text = await res.text();
    let data = {};
    try { data = JSON.parse(text); } catch { data = { error: text }; }  // la dashboard risponde agli errori con testo
    if (!res.ok) throw Object.assign(new Error(data.error || `Errore ${res.status}`), { status: res.status });
    return data;
  }
  let checkTimer, checkSeq = 0;
  function scheduleCheck() {
    clearTimeout(checkTimer);
    checkTimer = setTimeout(async () => {
      const seq = ++checkSeq;
      try {
        const r = await post('api/check', payload());
        if (seq === checkSeq) { S.result = r; refreshStatus(); }
      } catch { /* si riprova alla prossima modifica */ }
    }, 350);
  }
  function setDirty(d) {
    S.dirty = d;
    $saveState.className = 'chip ' + (d ? 'dirty' : 'saved');
    $saveState.textContent = d ? 'Modifiche non salvate' : 'Tutto salvato';
    $saveBtn.disabled = !d;
  }
  async function save() {
    const btns = document.querySelectorAll('[data-save]');
    btns.forEach((b) => { b.disabled = true; });
    try {
      const r = await post('api/save', payload());
      S.result = { errors: r.errors || {}, warnings: r.warnings || {}, status: r.status || {} };
      if (!r.ok) {
        S.showAll = true;
        render();
        toast('Alcuni valori non si possono salvare', true);
        return;
      }
      S.secretsSet = new Set(r.secrets_set || []);
      S.clear.clear();
      for (const f of Object.values(S.fields)) if (f.type === 'secret') S.values[f.key] = '';
      setDirty(false);
      render();
      toast(S.mode === 'admin' ? 'Salvato in .env' : 'Salvato: vale da subito');
    } catch (e) {
      toast(e.message || 'Salvataggio non riuscito', true);
    } finally {
      btns.forEach((b) => { b.disabled = false; });
      $saveBtn.disabled = !S.dirty;
    }
  }
  async function runTest(s, out, btn) {
    btn.disabled = true;
    out.className = 'test-result';
    out.replaceChildren(el('span', { class: 'spin', 'aria-hidden': 'true' }), 'Prova in corso…');
    try { S.tests[s.id] = await post('api/test/' + s.test, payload()); } catch (e) { S.tests[s.id] = { ok: false, message: e.message }; }
    btn.disabled = false;
    showTest(s, out);
  }
  function showTest(s, out) {
    const r = S.tests[s.id];
    if (!r) { out.replaceChildren(); return; }
    out.className = 'test-result ' + (r.ok ? 'ok' : 'err');
    out.replaceChildren(icon(r.ok ? 'check' : 'error'), r.message);
  }

  // --- Navigazione -------------------------------------------------------------------------
  const groups = () => Object.entries(GROUP_PAGES).filter(([g]) => byGroup(g).length);
  const pageIds = () => [...groups().map(([, p]) => p.id), ...S.sections.map((s) => s.id), ...S.pages.map((p) => p.id)];
  // #pagina oppure #pagina/percorso: il percorso (già codificato) lo interpreta la pagina aggiuntiva
  let route = null;  // della pagina aggiuntiva aperta: riceve i cambi di percorso
  function go(hash) {
    let [, id, rest] = /^([^/]*)\/?(.*)$/.exec(hash);
    if (!pageIds().includes(id)) { id = 'benvenuto'; rest = ''; }
    if (!S.pages.some((p) => p.id === id)) rest = '';
    const target = '#' + id + (rest && '/' + rest);
    if (location.hash !== target) history.replaceState(null, '', target);
    document.body.classList.remove('nav-open');
    $('backdrop').hidden = true;
    const same = id === S.current && route;
    S.current = id;
    S.sub = rest;
    if (same) { renderNav(); route(rest); } else render();
    window.scrollTo(0, 0);
  }
  window.addEventListener('hashchange', () => go(location.hash.slice(1)));
  window.addEventListener('beforeunload', (e) => { if (S.dirty) { e.preventDefault(); e.returnValue = ''; } });
  $saveBtn.append(icon('save'), el('span', { text: 'Salva' }));
  $saveBtn.addEventListener('click', () => save(false));
  $('menu-btn').append(icon('menu'));
  $('menu-btn').addEventListener('click', () => {
    const open = document.body.classList.toggle('nav-open');
    $('backdrop').hidden = !open;
  });
  $('backdrop').addEventListener('click', () => { document.body.classList.remove('nav-open'); $('backdrop').hidden = true; });

  function navLink(id, label, iconName, tail) {
    return el('a', { href: '#' + id, 'aria-current': id === S.current ? 'page' : null },
      iconName ? icon(iconName) : null, el('span', { class: 'label', text: label }), tail);
  }
  function renderNav() {
    const items = [navLink('benvenuto', 'Panoramica', 'dashboard')];
    let header = null;
    for (const p of S.pages) {
      if (p.group && p.group !== header) items.push(el('div', { class: 'menu-header', text: p.group }));
      header = p.group || header;
      items.push(navLink(p.id, p.title, p.icon));
    }
    items.push(el('div', { class: 'menu-header', text: 'Impostazioni' }));
    for (const s of byGroup('Di base')) items.push(navLink(s.id, s.title, s.id, badge(s, true)));
    if (groups().length) items.push(el('div', { class: 'menu-header', text: 'Integrazioni' }));
    for (const [group, page] of groups()) {
      const children = byGroup(group);
      const active = children.filter((s) => S.result.status[s.id] !== 'off').length;
      const inGroup = S.current === page.id || children.some((s) => s.id === S.current);
      if (inGroup) S.openTrees.add(page.id);
      const tree = el('div', { class: 'tree', 'data-open': String(S.openTrees.has(page.id)) });
      const toggle = el('button', { type: 'button', class: 'tree-toggle', 'aria-expanded': String(S.openTrees.has(page.id)),
        onclick: () => {
          if (S.openTrees.has(page.id)) S.openTrees.delete(page.id); else S.openTrees.add(page.id);
          renderNav();
        } },
      icon(page.icon), el('span', { class: 'label', text: page.title }),
      el('span', { class: 'badge ' + (active ? 'success' : 'secondary'), text: `${active}/${children.length}` }),
      icon('chevron', 'caret'));
      tree.append(toggle, el('div', { class: 'tree-items' },
        navLink(page.id, 'Tutti i ' + page.title.toLowerCase(), null),
        children.map((s) => navLink(s.id, s.title, null, badge(s, true)))));
      items.push(tree);
    }
    if (byGroup('Altro').length) items.push(el('div', { class: 'menu-header', text: 'Sistema' }));
    for (const s of byGroup('Altro')) items.push(navLink(s.id, s.title, s.id, badge(s, true)));
    if (S.mode === 'user') {
      items.push(el('div', { class: 'menu-header', text: 'Account' }), el('a', { href: 'login', onclick: async (e) => {
        e.preventDefault();
        if (S.dirty && !confirm('Ci sono modifiche non salvate: uscire lo stesso?')) return;
        S.dirty = false;
        try { await fetch('api/logout', { method: 'POST' }); } finally { location.href = 'login'; }
      } }, icon('power'), el('span', { class: 'label', text: 'Esci' })));
    }
    $nav.replaceChildren(...items);

    const all = config(), complete = all.filter((s) => ['ok', 'warn', 'off'].includes(S.result.status[s.id])).length;
    $('sidebar-foot').replaceChildren(el('div', { text: `Configurazione: ${complete} di ${all.length} sezioni pronte` }),
      el('div', { class: 'bar' }, el('span', { style: { width: `${Math.round((100 * complete) / all.length)}%` } })));
  }
  function renderCrumbs(trail) {
    const out = [el('a', { href: '#benvenuto', text: S.mode === 'user' ? 'Dashboard' : 'Admin' })];
    trail.forEach((t, i) => {
      out.push(icon('chevron'));
      out.push(i === trail.length - 1 ? el('b', { text: t[1] }) : el('a', { href: '#' + t[0], text: t[1] }));
    });
    $crumbs.replaceChildren(...out);
  }

  function refreshStatus() {
    renderNav();
    if (S.pages.some((p) => p.id === S.current)) return;  // non sono moduli: si aggiornano da sole
    const s = S.sections.find((x) => x.id === S.current);
    if (!s || s.kind) { renderPage(); return; }  // pagine senza campi: si ridisegnano
    for (const node of $page.querySelectorAll('.form-group[data-key]')) {
      const key = node.dataset.key, msg = S.result.errors[key];
      const show = Boolean(msg && (S.showAll || S.touched.has(key)));
      node.classList.toggle('invalid', show);
      const err = node.querySelector('.invalid-feedback');
      if (err) { err.textContent = show ? msg : ''; err.hidden = !show; }
    }
    const w = $page.querySelector('[data-warnings]');
    if (w) w.replaceChildren(...alerts(S.result.warnings[s.id], 'warning'));
    const b = $page.querySelector('[data-badge]');
    if (b) b.replaceChildren(badge(s));
    for (const t of $page.querySelectorAll('[data-template]')) t.textContent = template(t.dataset.template);
  }

  // --- Campi -------------------------------------------------------------------------------
  function change(f, value, rerender) {
    S.values[f.key] = value;
    if (f.type === 'secret') S.clear.delete(f.key);
    setDirty(true);
    delete S.tests[S.sectionOf[f.key].id];
    if (rerender) render(); else refreshStatus();
    scheduleCheck();
  }
  function setToggle(s, value) { change(S.fields[s.toggle], value ? 'true' : 'false', true); }
  function switchNode(checked, label, onchange, textOn = 'Attivo', textOff = 'Spento') {
    const text = el('span', { class: 'text', text: checked ? textOn : textOff });
    return el('label', { class: 'switch' },
      el('input', { type: 'checkbox', role: 'switch', checked, 'aria-label': label, onchange: (e) => onchange(e.target.checked) }),
      el('span', { class: 'track' }), text);
  }
  const HALF = /(_USERNAME|_PASSWORD|email\.(username|password|host|port)|_PHONE_NUMBER_ID|ACME_EMAIL)$/;

  function fieldNode(f) {
    const id = 'f-' + f.key.replace(/\W/g, '-');
    const value = S.values[f.key] ?? '';
    const help = f.help ? el('p', { class: 'form-text', text: f.help }) : null;
    const err = el('p', { class: 'invalid-feedback', hidden: true });
    const half = ['number', 'bool'].includes(f.type) || (f.type === 'select' && f.display !== 'cards') || HALF.test(f.key);
    const group = (...c) => el('div', { class: 'form-group' + (half ? ' half' : ''), 'data-key': f.key }, ...c);
    const label = el('label', { class: 'form-label', for: id }, f.label,
      f.required ? el('span', { class: 'req', text: '*', title: 'Obbligatorio' }) : null);

    if (f.type === 'info') {
      const text = f.template || f.text;
      return el('div', { class: 'form-group' }, el('span', { class: 'form-label', text: f.label }),
        el('div', { class: 'readonly' }, el('span', { 'data-template': text, text: template(text) }),
          f.template ? el('button', { type: 'button', class: 'btn btn-text btn-sm', text: 'Copia', onclick: () => copy(template(text)) }) : null));
    }
    if (f.type === 'bool') {
      return group(el('div', { class: 'form-check' }, el('span', { class: 'form-label', text: f.label }),
        switchNode(value === 'true', f.label, (c) => change(f, c ? 'true' : 'false', true), 'Sì', 'No')), help);
    }
    if (f.type === 'select' && f.display === 'cards') {
      const options = [...f.options];
      if (value && !options.some((o) => o[0] === value)) options.push([value, value, 'Valore impostato a mano']);
      return group(el('span', { class: 'form-label', text: f.label }),
        el('div', { class: 'choices', role: 'radiogroup', 'aria-label': f.label },
          options.map(([v, l, d]) => el('label', { class: 'choice' },
            el('input', { type: 'radio', name: id, value: v, checked: v === value, onchange: () => change(f, v, true) }),
            el('span', { class: 'choice-body' }, el('b', { text: l }), d ? el('small', { text: d }) : null)))),
        help, err);
    }
    if (f.type === 'select') {
      return group(label, el('select', { id, class: 'form-control', onchange: (e) => change(f, e.target.value, true) },
        f.options.map(([v, l]) => el('option', { value: v, text: l, selected: v === value }))), help, err);
    }

    if (f.type === 'textarea') {
      return group(label, el('textarea', { id, class: 'form-control', rows: 6, value, placeholder: f.placeholder || '', spellcheck: true,
        oninput: (e) => change(f, e.target.value, false), onblur: () => { S.touched.add(f.key); refreshStatus(); } }), help, err);
    }
    const isSecret = f.type === 'secret';
    const stored = isSecret && S.secretsSet.has(f.key) && !S.clear.has(f.key);
    const input = el('input', {
      id, value, class: 'form-control' + (isSecret || f.generate || f.key.endsWith('_ID') ? ' mono' : ''),
      type: isSecret ? 'password' : f.type === 'number' ? 'number' : f.type === 'email' ? 'email' : 'text',
      placeholder: stored ? '•••••••• già impostato' : (f.placeholder || ''),
      autocomplete: isSecret ? 'new-password' : 'off', spellcheck: false, min: f.min, max: f.max,
      list: f.suggestions ? id + '-list' : null,
      oninput: (e) => change(f, f.upper ? e.target.value.toUpperCase() : e.target.value, false),
      onblur: () => { S.touched.add(f.key); refreshStatus(); },
    });
    if (f.upper) input.style.textTransform = 'uppercase';
    const buttons = [];
    if (isSecret) {
      buttons.push(el('button', { type: 'button', class: 'btn', text: 'Mostra', 'aria-controls': id, onclick: (e) => {
        const show = input.type === 'password';
        input.type = show ? 'text' : 'password';
        e.target.textContent = show ? 'Nascondi' : 'Mostra';
      } }));
    }
    if (f.generate) {
      buttons.push(el('button', { type: 'button', class: 'btn', text: 'Genera', onclick: () => {
        const v = random(f.generate);
        input.value = v;
        if (isSecret) input.type = 'text';
        change(f, v, false);
      } }));
    }
    const datalist = f.suggestions
      ? el('datalist', { id: id + '-list' }, (f.suggestions[S.values.PI_PROVIDER] || []).map((v) => el('option', { value: v }))) : null;
    let extra = null;
    if (stored) {
      extra = el('p', { class: 'isset' }, icon('check'), 'Valore salvato: lascia vuoto per non cambiarlo ·',
        el('button', { type: 'button', class: 'btn btn-text btn-sm', text: 'Rimuovi', onclick: () => {
          S.clear.add(f.key); S.values[f.key] = ''; setDirty(true); render(); scheduleCheck();
        } }));
    } else if (isSecret && S.clear.has(f.key)) {
      extra = el('p', { class: 'form-text warn', text: 'Il valore salvato verrà cancellato al prossimo salvataggio.' });
    }
    return group(label, buttons.length ? el('div', { class: 'input-group' }, input, buttons) : input, datalist, extra, help, err);
  }

  function alerts(list, kind) {
    if (!list || !list.length) return [];
    return [el('div', { class: 'alert ' + kind, role: kind === 'danger' ? 'alert' : null },
      icon(kind === 'warning' ? 'warning' : kind === 'danger' ? 'error' : 'info'),
      el('div', {}, list.length === 1 ? list[0] : el('ul', {}, list.map((w) => el('li', { text: w })))))];
  }
  function pageHead(title, subtitle, ...actions) {
    return el('div', { class: 'page-head' },
      el('div', {}, el('h1', { text: title }), subtitle ? el('p', { text: subtitle }) : null),
      actions.length ? el('div', { style: { display: 'flex', gap: '10px', flexWrap: 'wrap' } }, actions) : null);
  }
  function nextPrev(s) {
    const list = config();
    const i = list.indexOf(s);
    const prev = list[i - 1], next = list[i + 1];
    return el('div', { class: 'page-head', style: { marginTop: '4px' } },
      prev ? el('a', { class: 'btn btn-light', href: '#' + prev.id }, icon('back'), prev.title) : el('span'),
      next ? el('a', { class: 'btn btn-outline', href: '#' + next.id }, next.title, icon('chevron')) : null);
  }

  // --- Pagine ------------------------------------------------------------------------------
  function renderSection(s) {
    const group = GROUP_PAGES[s.group];
    renderCrumbs(group ? [[group.id, group.title], [s.id, s.title]] : [[s.id, s.title]]);
    const enabled = sectionOn(s);
    const head = el('div', { class: 'card-header' }, avatar(s.id, false, !enabled),
      el('div', { class: 'grow' }, el('h2', { text: s.title }), el('p', { text: s.subtitle || '' })),
      el('span', { 'data-badge': '', hidden: !enabled }, badge(s)),
      s.toggle ? switchNode(enabled, S.fields[s.toggle].label, (c) => setToggle(s, c)) : null);

    const body = el('div', { class: 'card-body' });
    if (s.intro) body.append(...alerts([s.intro], 'info'));
    body.append(el('div', { 'data-warnings': '' }, alerts(S.result.warnings[s.id], 'warning')));
    let advanced = null, footer = null;
    if (!enabled) {
      body.append(el('div', { class: 'empty' }, avatar(s.id, false, true), el('h3', { text: `${s.title} è spento` }),
        el('p', { text: 'Il sistema non userà questa funzione. Attivala per configurarla.' }),
        el('button', { type: 'button', class: 'btn btn-primary', onclick: () => setToggle(s, true) }, icon('power'), 'Attiva ' + s.title)));
    } else {
      const fields = s.fields.filter((f) => f.key !== s.toggle && fieldVisible(f));
      body.append(el('div', { class: 'form-grid' }, fields.filter((f) => !f.advanced).map(fieldNode)));
      const adv = fields.filter((f) => f.advanced);
      if (adv.length) {
        const openAdv = S.showAll && adv.some((f) => S.result.errors[f.key]);
        advanced = el('details', { class: 'card', open: openAdv },
          el('summary', { class: 'card-header' }, avatar('avanzate', true),
            el('div', { class: 'grow' }, el('h3', { text: 'Opzioni avanzate' }), el('p', { text: `${adv.length} impostazioni facoltative` })),
            icon('chevron', 'caret')),
          el('div', { class: 'card-body' }, el('div', { class: 'form-grid' }, adv.map(fieldNode))));
      }
      const testable = s.test && matches(s.test_if);
      const out = el('span', { class: 'test-result' });
      const testBtn = testable ? el('button', { type: 'button', class: 'btn btn-outline' }, icon('bolt'), 'Prova il collegamento') : null;
      if (testBtn) { testBtn.addEventListener('click', () => runTest(s, out, testBtn)); showTest(s, out); }
      footer = el('div', { class: 'card-footer' }, testBtn, testable ? out : null, el('span', { class: 'spacer' }),
        el('button', { type: 'button', class: 'btn btn-primary', 'data-save': '', onclick: () => save(false) }, icon('save'), 'Salva'));
    }
    $page.replaceChildren(
      group ? el('a', { class: 'btn btn-text', href: '#' + group.id, style: { marginBottom: '12px', marginLeft: '-10px' } },
        icon('back'), 'Tutti i ' + group.title.toLowerCase()) : el('span'),
      el('div', { class: 'card accent', style: colorOf(s.id) }, head, body, footer),
      ...[advanced, nextPrev(s)].filter(Boolean));
    refreshStatus();
  }

  function tile(s) {
    const enabled = sectionOn(s);
    const st = S.result.status[s.id];
    const test = S.tests[s.id];
    let note = null;
    if (test) note = el('p', { class: 'tile-note ' + (test.ok ? 'ok' : 'err') }, icon(test.ok ? 'check' : 'error'), test.ok ? 'Collegamento verificato' : 'Prova non riuscita');
    else if (st === 'err') note = el('p', { class: 'tile-note err' }, icon('error'), `${errorCount(s)} impostazioni da completare`);
    else if (st === 'warn') note = el('p', { class: 'tile-note warn' }, icon('warning'), (S.result.warnings[s.id] || [])[0] || 'Da controllare');
    else if (st === 'ok') note = el('p', { class: 'tile-note ok' }, icon('check'), 'Pronto');
    return el('div', { class: 'card accent', style: colorOf(s.id) },
      el('div', { class: 'tile-body' },
        el('div', { class: 'tile-top' }, avatar(s.id, false, !enabled),
          el('div', { class: 'grow' }, el('h3', { text: s.title }), badge(s))),
        el('p', { class: 'tile-desc', text: s.subtitle || '' }), note),
      el('div', { class: 'card-footer' },
        s.toggle ? switchNode(enabled, s.title, (c) => setToggle(s, c)) : null,
        el('span', { class: 'spacer' }),
        el('a', { class: 'btn btn-primary btn-sm', href: '#' + s.id }, icon('settings'), 'Configura')));
  }
  function renderGroup(page, group) {
    renderCrumbs([[page.id, page.title]]);
    const list = byGroup(group);
    const active = list.filter(sectionOn).length;
    $page.replaceChildren(pageHead(page.title, page.subtitle,
      el('span', { class: 'chip', text: `${active} di ${list.length} attivi` })),
    el('div', { class: 'grid' }, list.map(tile)));
  }

  function renderOverview(s) {
    renderCrumbs([[s.id, 'Panoramica']]);
    const all = config();
    const ready = all.filter((x) => ['ok', 'warn', 'off'].includes(S.result.status[x.id])).length;
    const count = (g) => byGroup(g).filter(sectionOn).length;
    const warnings = Object.entries(S.result.warnings).filter(([id]) => S.result.status[id] !== 'off')
      .reduce((n, [, l]) => n + l.length, 0);
    const stat = (href, color, value, label, ic) => el('a', { class: 'stat', href, style: { '--stat': color } },
      el('b', { text: value }), el('span', { text: label }), icon(ic));
    const todo = all.find((x) => S.result.status[x.id] === 'err');
    const intro = {
      admin: 'Queste impostazioni valgono per tutti gli amministratori e si applicano appena salvate (dominio e porte dopo ./condominio restart). Stanno nel file .env. I segreti già salvati non vengono '
        + 'mostrati: lascia vuoto un campo segreto per conservarlo.',
      user: 'Le modifiche si applicano appena salvate. I segreti già salvati non vengono mostrati: lascia vuoto un campo segreto per conservarlo.',
    }[S.mode];
    const status = S.mode === 'user' ? el('div', { class: 'card' }, el('div', { class: 'card-header' },
      el('h2', { text: 'Canali adesso' })), el('div', { 'data-channels': '', class: 'card-body muted', text: 'Lettura…' })) : null;
    $page.replaceChildren(
      pageHead('Panoramica', s.subtitle, todo
        ? el('a', { class: 'btn btn-primary', href: '#' + todo.id }, icon('rocket'), 'Completa le impostazioni') : null),
      ...alerts([intro], 'info'),
      ...(S.meta.database_ok === false ? alerts(['Il database non risponde: controlla la sezione Database.'], 'danger') : []),
      S.mode === 'user' ? el('div', { class: 'grid' }, S.pages.map((p) => el('a', { class: 'card shortcut', href: '#' + p.id },
        avatar(p.icon, true), el('div', {}, el('b', { text: p.title }), el('p', { text: p.text }))))) : '',
      el('div', { class: 'stats' },
        stat('#benvenuto', '#3f51b5', `${ready}/${all.length}`, 'Sezioni pronte', 'riepilogo'),
        ...groups().map(([g, p]) => stat('#' + p.id, g === 'Canali' ? '#00897b' : '#5e35b1', `${count(g)}/${byGroup(g).length}`, p.title + ' attivi', p.icon)),
        stat('#benvenuto', warnings ? '#ef6c00' : '#2e7d32', String(warnings), warnings === 1 ? 'Avviso' : 'Avvisi', 'warning')),
      el('div', { class: 'cols' },
        el('div', { class: 'card' },
          el('div', { class: 'card-header' }, el('div', { class: 'grow' }, el('h2', { text: 'Stato della configurazione' }),
            el('p', { text: `${Math.round((100 * ready) / all.length)}% completato` }))),
          el('div', { style: { padding: '0 20px 14px' } }, el('div', { class: 'progress' },
            el('span', { style: { width: `${Math.round((100 * ready) / all.length)}%` } }))),
          statusTable()), status));
    if (status) showChannels(status.lastChild);
  }
  const CHANNEL = { open: ['success', 'Collegato'], qr: ['warning', 'Da collegare'], connecting: ['warning', 'In connessione'],
    error: ['danger', 'Errore'], disabled: ['secondary', 'Spento'] };
  async function showChannels(box) {
    const row = (name, state, info) => {
      const [cls, text] = CHANNEL[state] || ['danger', state || 'Sconosciuto'];
      return el('tr', {}, el('td', {}, name, info ? el('div', { class: 'muted', text: info }) : null),
        el('td', { class: 'right' }, el('span', { class: 'badge ' + cls, text })));
    };
    try {
      const s = await request('GET', 'api/status');
      if (!box.isConnected) return;
      box.className = '';
      box.replaceChildren(el('table', { class: 'table channels' }, el('tbody', {}, row('Chat web', s.web && s.web.state),
        row('WhatsApp', s.state, s.state === 'open' ? s.me : ''),
        row('Telegram', s.telegram && s.telegram.state, s.telegram && s.telegram.username && '@' + s.telegram.username),
        row('Database', s.database ? 'open' : 'error'))));
    } catch { box.textContent = 'Stato non disponibile.'; }
  }

  function statusTable() {
    const rows = config().map((s) => {
      const tr = el('tr', { class: 'link', tabindex: '0', onclick: () => go(s.id),
        onkeydown: (e) => { if (e.key === 'Enter') go(s.id); } },
      el('td', {}, el('span', { class: 'name' }, avatar(s.id, true, S.result.status[s.id] === 'off'), s.title)),
      el('td', { class: 'muted', text: GROUP_PAGES[s.group] ? s.group : 'Impostazioni' }),
      el('td', { class: 'right' }, badge(s)));
      return tr;
    });
    return el('table', { class: 'table' },
      el('thead', {}, el('tr', {}, el('th', { text: 'Sezione' }), el('th', { text: 'Area' }), el('th', { class: 'right', text: 'Stato' }))),
      el('tbody', {}, rows));
  }

  let visits = 0;  // una pagina lasciata non ridisegna quella nuova
  function renderPage() {
    route = null;
    document.body.classList.toggle('data-page', S.pages.some((p) => p.id === S.current));
    const page = Object.entries(GROUP_PAGES).find(([, p]) => p.id === S.current);
    if (page) { visits++; document.title = `${page[1].title} · Configurazione`; renderGroup(page[1], page[0]); return; }
    const extra = S.pages.find((p) => p.id === S.current);
    if (extra) {
      document.title = `${extra.title} · ${S.mode === 'admin' ? 'Admin' : 'Assistente del Condominio'}`;
      renderCrumbs([[extra.id, extra.title]]);
      $page.replaceChildren(el('p', { class: 'muted', text: 'Caricamento…' }));
      const visit = ++visits;
      const r = extra.render({ el, icon, toast, request, page: $page, head: pageHead },
        () => S.current === extra.id && visit === visits, S.sub);
      route = typeof r === 'function' ? r : null;  // le pagine senza percorsi si ridisegnano intere
      return;
    }
    visits++;
    const s = S.sections.find((x) => x.id === S.current) || S.sections[0];
    document.title = `${s.kind === 'intro' ? 'Panoramica' : s.title} · Configurazione`;
    if (s.kind === 'intro') renderOverview(s);
    else renderSection(s);
  }
  function render() { renderNav(); renderPage(); }

  // --- Avvio -------------------------------------------------------------------------------
  (async function init() {
    try {
      const [schema, cfg] = await Promise.all([request('GET', 'api/schema'), request('GET', 'api/config')]);
      S.mode = schema.mode;
      S.vars = cfg.vars || {};
      S.pages = window.CONFIG_PAGES || [];
      S.sections = schema.sections;
      for (const s of S.sections) for (const f of s.fields || []) { S.fields[f.key] = f; S.sectionOf[f.key] = s; }
      S.values = cfg.values;
      S.secretsSet = new Set(cfg.secrets_set);
      S.meta = { database_ok: cfg.database_ok };
      if (S.mode === 'user') document.querySelector('.brand-text small').textContent = cfg.nome;
      S.result = { errors: cfg.errors, warnings: cfg.warnings, status: cfg.status };
      setDirty(false);
      go(location.hash.slice(1) || 'benvenuto');
    } catch (e) {
      $page.replaceChildren(...alerts(['Impossibile leggere la configurazione: ' + e.message], 'danger'));
    }
  })();
})();
