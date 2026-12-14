// Pagine della dashboard dell'amministratore che non sono impostazioni: conversazioni, condomini, documenti.
// configurazione.js le mette nel menu e chiama render(api, alive, percorso). Niente token, costi o passaggi
// interni: quelli li vede solo l'admin (sessioni.js). Mai innerHTML con dati.
window.CONFIG_PAGES = (function () {
  'use strict';
  const { h, add, md, search, split, poll, chatLabel, channelOf, path, parts, fmt } = window.COMUNE;
  const dateTime = fmt({ dateStyle: 'short', timeStyle: 'short' });
  const fullDay = fmt({ dateStyle: 'full' });
  const time = fmt({ timeStyle: 'short' });
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const FAILED = 'Nessuna risposta: il condomino ha ricevuto il messaggio di errore.';
  const atBottom = () => window.innerHeight + window.scrollY >= document.body.scrollHeight - 40;

  // --- Conversazioni -----------------------------------------------------------------------
  function conversazioni(api, alive, sub) {
    let items = [], lastList = null, selected = null, shownKey = null, lastDetail = null;
    const q = search('Filtra per chat o testo…', () => renderList());
    const v = split('Conversazioni', 'I messaggi scambiati tra i condomini e l\'assistente.', api, '#conversazioni', q);
    const url = () => path(selected.chat, selected.file);

    function renderList() {
      const f = q.value.trim().toLowerCase();
      const shown = items.filter((s) => !f || [s.chat, s.first_request].join(' ').toLowerCase().includes(f));
      v.tot.textContent = plural(shown.length, 'conversazione', 'conversazioni');
      v.list.replaceChildren(...shown.map((s) => {
        const a = h('a', 'pg-item');
        a.href = '#conversazioni/' + path(s.chat, s.file);
        if (selected && s.chat === selected.chat && s.file === selected.file) a.setAttribute('aria-current', 'true');
        a.append(h('div', 'name', [channelOf(s.chat), chatLabel(s.chat)].filter(Boolean).join(' · ')),
          h('div', 'snip', plainMarkdown(s.first_request) || '(nessun messaggio)'),
          h('div', 'sub', `${dateTime(s.updated)} · ${plural(s.user_messages, 'messaggio', 'messaggi')}` +
            (s.chiusura ? ` · chiusa (${closeLabel(s.chiusura.motivo)})` : '')));
        return a;
      }));
      if (!shown.length) v.list.append(h('div', 'pg-empty', items.length ? 'Nessuna corrispondenza.' : 'Ancora nessuna conversazione.'));
    }
    async function refreshList() {
      const data = await api.request('GET', 'api/conversations');
      const body = JSON.stringify(data);
      if (!alive() || body === lastList) return;
      lastList = body;
      items = data;
      renderList();
    }

    async function clear(what) {
      const { chat } = selected, label = chatLabel(chat);
      if (!confirm(what === 'identity'
        ? `Cancellare l'identità del condomino della chat ${label}?\n\nLa conversazione resta. Per avere i suoi dati personali il condomino dovrà identificarsi di nuovo.`
        : `Cancellare TUTTI i messaggi della chat ${label}?\n\nL'assistente dimentica la conversazione. L'identità e le segnalazioni restano. Non si può annullare.`)) return;
      try {
        const r = await api.request('DELETE', `api/chats/${encodeURIComponent(chat)}/${what}`);
        api.toast(what === 'identity' ? (r.removed ? 'Identità cancellata' : 'Nessuna identità da cancellare') : 'Messaggi cancellati');
        if (!alive()) return;
        if (what === 'messages') { await refreshList(); location.hash = '#conversazioni'; } else await refreshDetail(true);
      } catch (e) { api.toast(e.message, true); }
    }
    function identityBox(identity, canClear) {
      const box = h('div', 'pg-ident');
      if (identity && identity.soggetto) {
        add(box, add(h('span'), h('b', '', identity.soggetto), identity.condominio && ` · ${identity.condominio}`),
          identity.data && h('span', 'sub', 'identificato il ' + dateTime(identity.data)));
      } else if (identity && identity.invalid) box.append(h('span', 'sub', 'Identità non leggibile'));
      else box.append(h('span', 'sub', 'Condomino non identificato' + (identity && identity.tentativi ? ` · ${plural(identity.tentativi, 'tentativo', 'tentativi')}` : '')));
      if (canClear) {
        const button = (text, what, disabled) => {
          const b = h('button', 'btn btn-light btn-sm', text);
          b.type = 'button';
          b.disabled = disabled;
          b.addEventListener('click', () => clear(what));
          return b;
        };
        box.append(add(h('div', 'actions'), button('Cancella identità', 'identity', !identity), button('Cancella messaggi', 'messages', false)));
      }
      return box;
    }
    function renderDetail(data) {
      const nodes = [add(h('div', 'pg-title'), h('h2', '', 'Chat ' + chatLabel(selected.chat)), h('span', 'sub', channelOf(selected.chat))),
        identityBox(data.identity, data.can_clear)];
      let day = null;
      for (const m of data.messages) {
        const d = fullDay(m.timestamp);
        if (d && d !== day) { nodes.push(h('div', 'pg-day', d)); day = d; }
        const box = h('div', `pg-msg ${m.role}${m.error ? ' error' : ''}`);
        box.append(h('div', 'who', `${m.role === 'user' ? 'Condomino' : 'Assistente'} · ${time(m.timestamp)}`),
          m.error ? h('div', 'bubble', FAILED) : md('div', 'bubble', m.text));
        nodes.push(box);
      }
      if (!data.messages.length) nodes.push(h('div', 'pg-empty', 'Nessun messaggio in questa conversazione.'));
      v.detail.replaceChildren(...nodes);
    }
    async function refreshDetail(force) {
      if (!selected) return;
      const key = url();
      let data;
      try { data = await api.request('GET', 'api/conversations/' + key); } catch (e) {
        if (alive() && selected && key === url() && (force || e.status === 404)) {
          lastDetail = null;
          v.detail.replaceChildren(h('div', 'pg-empty', e.status === 404 ? 'Conversazione non trovata.' : e.message));
        }
        return;
      }
      const body = JSON.stringify(data);
      if (!alive() || !selected || key !== url() || (!force && body === lastDetail && shownKey === key)) return;
      const stick = !force && shownKey === key && atBottom();
      lastDetail = body;
      shownKey = key;
      renderDetail(data);
      if (stick) window.scrollTo(0, document.body.scrollHeight);
    }
    function route(sub) {
      const [chat, file] = parts(sub);
      selected = chat && file ? { chat, file } : null;
      v.select(Boolean(selected));
      renderList();
      if (selected) refreshDetail(true);
      else v.detail.replaceChildren(h('div', 'pg-empty', 'Seleziona una conversazione dall\'elenco.'));
    }
    route(sub);
    refreshList().catch((e) => { if (alive()) v.list.replaceChildren(h('div', 'pg-empty', e.message)); });
    poll(alive, 4000, async () => { await refreshList(); await refreshDetail(false); });
    return route;
  }

  // --- Per condominio: condomini -> condòmini -> tutte le loro chat --------------------------
  const ANON = '-';  // condominio delle chat senza identità
  const fold = (s) => String(s ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/\s+/g, ' ').trim();
  const weekday = fmt({ weekday: 'long' }), shortDay = fmt({ day: '2-digit', month: '2-digit', year: '2-digit' });
  const startOfDay = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const daysAgo = (ts) => Math.round((startOfDay(new Date()) - startOfDay(new Date(ts))) / 864e5);
  function when(ts) {
    if (!ts) return '';
    const days = daysAgo(ts);
    return days <= 0 ? time(ts) : days === 1 ? 'ieri' : days < 7 ? weekday(ts) : shortDay(ts);
  }
  const dayLabel = (ts) => ({ 0: 'Oggi', 1: 'Ieri' })[daysAgo(ts)] || fullDay(ts);
  const COLORS = ['#00897b', '#1976d2', '#5e35b1', '#c2185b', '#d84315', '#8d6e00', '#2e7d32', '#5d6d1e', '#00838f', '#3949ab'];
  function color(s) { let n = 0; for (const c of String(s)) n = (n * 31 + c.codePointAt(0)) >>> 0; return COLORS[n % COLORS.length]; }
  function initials(name) {
    const w = String(name || '').split(/\s+/).filter((x) => /\p{L}/u.test(x));
    return w.length > 1 ? w[0][0] + w[1][0] : (w[0] || '?').slice(0, 2);
  }
  const chatId = (chat) => (chat.startsWith('chat-') ? chat.slice(5) : chat);
  const channels = (p) => [...new Set(p.chats.map((c) => c.canale).filter(Boolean))].join(', ');
  function personName(p) {
    if (p.soggetto) return p.soggetto;
    const c = p.chats[0], id = chatId(c.chat);
    // Telegram: id numerico; WhatsApp: il numero; chat web: solo un pezzo del codice del browser
    const shown = id.startsWith('wa-') ? '+' + id.slice(3) : id.startsWith('web-') ? id.slice(4, 10) : id;
    return `Non identificato · ${c.canale ? c.canale + ' ' : ''}${shown}`;
  }
  const buildingKey = (p) => (p.condominio ? 'c:' + fold(p.condominio) : ANON);

  function condomini(api, alive, sub) {
    let people = [], last = null, where = [], lastChat = null, loaded = false;
    const q = search('Cerca un condominio o un nome…', () => render());
    const head = api.head('Per condominio', 'Le conversazioni raggruppate per condominio e per condomino identificato.');
    const tabs = h('div', 'pg-tabs'), title = h('div', 'pg-title'), tools = h('div', 'pg-tools'), list = h('div', 'pg-list'), chat = h('div', 'pg-chat');
    const back = h('a', 'pg-back', '← Indietro');
    for (const [key, label] of [['', 'Condomini'], ['persone', 'Condòmini']]) {
      const a = h('a', '', label);
      a.href = '#condomini' + (key && '/' + key);
      a.dataset.key = key;
      tabs.append(a);
    }
    add(tools, back, title, tabs, q);
    api.page.replaceChildren(head, add(h('div', 'pg pg-people card'), tools, list, chat));

    function buildings() {
      const map = new Map();
      for (const p of people) {
        const k = buildingKey(p);
        if (!map.has(k)) map.set(k, { key: k, name: p.condominio || 'Senza identità', people: [], updated: '', conv: 0 });
        const b = map.get(k);
        b.people.push(p);
        b.conv += p.conversazioni;
        if ((p.updated || '') > b.updated) b.updated = p.updated;
      }
      // In ordine alfabetico; in fondo le chat non identificate
      return [...map.values()].sort((a, b) => (a.key === ANON) - (b.key === ANON) || a.name.localeCompare(b.name, 'it'));
    }
    const people_ = (b) => plural(b.people.length, b.key === ANON ? 'chat' : 'condomino', b.key === ANON ? 'chat' : 'condòmini');
    function avatar(text, background) {
      const a = h('span', 'pg-avatar', text);
      a.style.background = background;
      return a;
    }
    function row(href, av, name, ts, ...lines) {
      const a = h('a', 'pg-item with-avatar');
      a.href = href;
      a.append(av, add(h('div', 'body'), add(h('div', 'row'), h('span', 'name', name), h('span', 'sub', when(ts))), ...lines));
      return a;
    }
    function personItem(p, showBuilding) {
      const u = p.ultimo;
      return row('#condomini/' + path('p', p.key), avatar(p.soggetto ? initials(p.soggetto) : '?', p.soggetto ? color(p.key) : '#78828f'),
        personName(p), p.updated,
        h('div', 'sub', [showBuilding && p.condominio, channels(p), plural(p.conversazioni, 'conversazione', 'conversazioni')].filter(Boolean).join(' · ')),
        u && h('div', 'snip' + (u.error ? ' err' : ''), u.error ? 'Nessuna risposta (errore)'
          : (u.role === 'bot' ? 'Assistente: ' : u.role === 'admin' ? 'Tu: ' : '') + plainMarkdown(u.text).replace(/\s+/g, ' ')));
    }
    function listItems() {
      const f = fold(q.value);
      if (where[0] === 'c') {
        const b = buildings().find((x) => x.key === where[1]);
        if (!b) return [];
        return b.people.filter((p) => !f || fold(personName(p)).includes(f))
          .sort((x, y) => (x.soggetto || '~').localeCompare(y.soggetto || '~', 'it') || (y.updated || '').localeCompare(x.updated || ''))
          .map((p) => personItem(p, false));
      }
      if (where[0] === 'persone') {
        const shown = people.filter((p) => !f || fold([personName(p), p.condominio, ...p.chats.map((c) => chatId(c.chat))].join(' ')).includes(f));
        const anon = shown.filter((p) => !p.soggetto);
        return [...shown.filter((p) => p.soggetto).map((p) => personItem(p, true)),
          ...(anon.length ? [h('div', 'pg-section', 'Non identificati'), ...anon.map((p) => personItem(p, true))] : [])];
      }
      // Un condominio si trova anche dal nome di uno dei suoi condòmini
      return buildings().filter((b) => !f || fold(b.name).includes(f) || b.people.some((p) => fold(p.soggetto).includes(f)))
        .map((b) => row('#condomini/' + path('c', b.key), avatar(b.key === ANON ? '?' : initials(b.name), b.key === ANON ? '#78828f' : color(b.key)),
          b.name, b.updated, h('div', 'sub', `${people_(b)} · ${plural(b.conv, 'conversazione', 'conversazioni')}`)));
    }
    function render() {
      const person = where[0] === 'p', inside = person || where[0] === 'c';
      const p = person && people.find((x) => x.key === where[1]);
      const b = where[0] === 'c' && buildings().find((x) => x.key === where[1]);
      tabs.hidden = inside;
      q.hidden = list.hidden = person;
      chat.hidden = !person;
      back.hidden = title.hidden = !inside;
      for (const a of tabs.children) {
        if (a.dataset.key === (where[0] || '')) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
      }
      if (inside) {
        back.href = person && p && p.condominio ? '#condomini/' + path('c', buildingKey(p)) : person ? '#condomini/persone' : '#condomini';
        title.replaceChildren(h('h2', '', p ? personName(p) : b ? b.name : person ? 'Condomino' : 'Condominio'),
          h('span', 'sub', p ? [p.condominio, channels(p)].filter(Boolean).join(' · ') : b ? people_(b) : ''));
      }
      if (person) return;
      const items = listItems();
      list.replaceChildren(...items);
      if (!items.length) list.append(h('div', 'pg-empty', !loaded ? 'Caricamento…' : people.length ? 'Nessun risultato.' : 'Ancora nessuna conversazione.'));
    }
    function renderChat(convs) {
      const nodes = [], multi = new Set(convs.map((c) => c.canale)).size > 1;
      let day = null;
      for (const c of convs) {
        const start = c.started || (c.messages[0] && c.messages[0].timestamp);
        nodes.push(h('div', 'pg-notice', c.manuale
          ? `Risposte dal telefono (assistente in pausa)${start ? ' · dal ' + dateTime(start) : ''}`
          : `Nuova conversazione${multi && c.canale ? ' su ' + c.canale : ''}${start ? ' · ' + dateTime(start) : ''}`));
        for (const m of c.messages) {
          const d = m.timestamp ? dayLabel(m.timestamp) : null;
          if (d && d !== day) { nodes.push(h('div', 'pg-day', d)); day = d; }
          const box = h('div', `pg-msg ${m.role}${m.error ? ' error' : ''}`);
          const text = m.error ? h('div', 'bubble', FAILED) : m.role === 'bot' ? md('div', 'bubble', m.text) : h('div', 'bubble', m.text);
          box.append(text, h('div', 'who', (m.role === 'admin' ? 'Tu, dal telefono · ' : '') + time(m.timestamp)));
          nodes.push(box);
        }
        if (c.chiusura) nodes.push(h('div', 'pg-notice', `Conversazione chiusa · ${closeLabel(c.chiusura.motivo)}`));
      }
      if (!convs.length) nodes.push(h('div', 'pg-empty', 'Nessun messaggio.'));
      chat.replaceChildren(...nodes);
    }
    async function refreshChat(force) {
      const key = where[1], p = people.find((x) => x.key === key);
      if (where[0] !== 'p' || !loaded) return;
      if (!p) { lastChat = null; chat.replaceChildren(h('div', 'pg-empty', 'Conversazioni non trovate (identità o messaggi cancellati?).')); return; }
      let convs;
      try {
        convs = (await Promise.all(p.chats.map(async (c) => (await api.request('GET', `api/chats/${encodeURIComponent(c.chat)}/conversation`)).conversazioni))).flat();
      } catch (e) { if (force && alive() && where[1] === key) chat.replaceChildren(h('div', 'pg-empty', e.message)); return; }
      if (!alive() || where[0] !== 'p' || where[1] !== key) return;
      convs.sort((a, b) => (a.started || '').localeCompare(b.started || ''));
      const body = JSON.stringify([key, convs]);
      if (!force && body === lastChat) return;
      const stick = force || chat.scrollTop + chat.clientHeight >= chat.scrollHeight - 60;
      lastChat = body;
      renderChat(convs);
      if (stick) chat.scrollTop = chat.scrollHeight;  // si apre sugli ultimi messaggi
    }
    async function refresh() {
      const data = await api.request('GET', 'api/people');
      const body = JSON.stringify(data);
      if (!alive() || body === last) return;
      const first = !loaded;
      last = body;
      people = data;
      loaded = true;
      render();
      await refreshChat(first);
    }
    function route(sub) {
      const before = where.join('/');
      where = parts(sub);
      if (before !== where.join('/')) { q.value = ''; chat.replaceChildren(); lastChat = null; }
      q.placeholder = where[0] === 'c' ? 'Cerca un condomino…' : 'Cerca un condominio o un nome…';
      q.setAttribute('aria-label', q.placeholder);
      render();
      refreshChat(true);
    }
    route(sub);
    refresh().catch((e) => { if (alive()) list.replaceChildren(h('div', 'pg-empty', e.message)); });
    poll(alive, 5000, refresh);
    return route;
  }

  // --- Documenti scaricati dal portale ---------------------------------------------------------
  const CONV = { modello: 'Convertito dal modello', originale: 'Già testo', pypdf: 'Solo testo pypdf', nessuna: 'Senza testo' };
  const fmtSize = (b) => (b == null ? '' : b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(0)} KB` : `${(b / 1048576).toFixed(1)} MB`);
  const chip = (conv) => h('span', 'pg-chip ' + (conv || ''), CONV[conv] || conv || '—');
  const condominioOf = (d) => d.sorgente && d.sorgente.parametri && d.sorgente.parametri.condominio;
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* niente */ } },
  };

  function documenti(api, alive, sub) {
    let docs = [], configured = true, loaded = false, selected = null, tab = store.get('documenti.tab') || 'md';
    const q = search('Filtra per nome, richiedente, chat…', () => renderList());
    const conv = h('select', 'form-control');
    conv.setAttribute('aria-label', 'Conversione');
    for (const [value, text] of [['', 'Tutte le conversioni'], ...Object.entries(CONV)]) {
      const o = h('option', '', text);
      o.value = value;
      conv.append(o);
    }
    conv.addEventListener('change', () => renderList());
    const reload = h('button', 'btn btn-light btn-sm', 'Aggiorna');
    reload.type = 'button';
    reload.addEventListener('click', async () => { await loadList(); if (selected) loadDetail(); });
    const v = split('Documenti', 'I documenti scaricati dal portale per i condomini: originale e testo letto dall\'assistente.', api, '#documenti',
      q, add(h('div', 'row'), conv, reload));

    function renderList() {
      const f = q.value.trim().toLowerCase();
      const shown = docs.filter((d) => (!conv.value || d.conversione === conv.value) &&
        (!f || [d.nome, d.richiedente, d.chat_id, d.uuid, condominioOf(d), d.sorgente && d.sorgente.metodo].join(' ').toLowerCase().includes(f)));
      v.tot.textContent = `${shown.length} di ${docs.length} documenti`;
      v.list.replaceChildren(...shown.map((d) => {
        const a = h('a', 'pg-item');
        a.href = '#documenti/' + d.uuid;
        if (d.uuid === selected) a.setAttribute('aria-current', 'true');
        a.append(h('div', 'name', d.nome || d.uuid), add(h('div', 'sub'), [dateTime(d.creato), d.richiedente,
          d.accessi > 1 && `${d.accessi} richieste`].filter(Boolean).join(' · ') + ' ', chip(d.conversione)));
        return a;
      }));
      if (!shown.length) v.list.append(h('div', 'pg-empty', !loaded ? 'Caricamento…' : !configured ? 'Archivio non configurato.' : docs.length ? 'Nessuna corrispondenza.' : 'Nessun documento scaricato.'));
    }
    async function loadList() {
      try {
        const data = await api.request('GET', 'api/documents');
        if (!alive()) return;
        loaded = true;
        configured = data.configurato;
        docs = data.documenti;
        renderList();
      } catch (e) { if (alive()) { api.toast(e.message, true); v.list.replaceChildren(h('div', 'pg-empty', 'Elenco non disponibile: ' + e.message)); } }
    }

    function metaRow(dl, label, value) {
      if (value === null || value === undefined || value === '') return;
      const dd = h('dd');
      if (value instanceof Node) dd.append(value); else dd.textContent = value;
      dl.append(h('dt', '', label), dd);
    }

    function viewerFor(d) {
      const url = `api/documents/${d.uuid}/originale`;
      if (!d.originale_disponibile) return h('div', 'pg-empty', 'Il file originale non è più nel volume.');
      if (d.mime === 'application/pdf' || (d.mime || '').startsWith('text/')) {
        const f = h('iframe', 'pg-viewer');
        f.src = url;
        f.title = 'Documento originale';
        return f;
      }
      if ((d.mime || '').startsWith('image/')) {
        const img = h('img', 'pg-viewer-img');
        img.src = url;
        img.alt = d.nome || 'Immagine originale';
        return img;
      }
      const box = h('div', 'pg-empty');
      const a = h('a', '', 'Scarica il file');
      a.href = url + '?scarica=1';
      box.append(`Formato ${d.mime || 'sconosciuto'}: il browser non lo mostra. `, a);
      return box;
    }

    function renderTabs(d) {
      const TABS = [['md', 'Markdown'], ['raw', 'Testo Markdown'], ['orig', 'Originale']];
      const bar = h('div', 'pg-tabs');
      bar.setAttribute('role', 'tablist');
      const panel = h('div', 'pg-panel');
      const show = (key) => {
        tab = key;
        store.set('documenti.tab', key);
        for (const b of bar.children) b.setAttribute('aria-selected', String(b.dataset.tab === key));
        panel.className = 'pg-panel' + (key === 'md' ? ' md' : '');
        if (key === 'orig') panel.replaceChildren(viewerFor(d));
        else if (d.markdown == null) panel.replaceChildren(h('div', 'pg-empty', 'Versione Markdown non disponibile.'));
        else if (!d.markdown.trim()) panel.replaceChildren(h('div', 'pg-empty', 'Il Markdown è vuoto: dal documento non si è ricavato testo.'));
        else if (key === 'md') panel.replaceChildren(renderMarkdown(d.markdown));
        else panel.replaceChildren(h('pre', '', d.markdown));
      };
      for (const [key, label] of TABS) {
        const b = h('button', '', label);
        b.type = 'button';
        b.dataset.tab = key;
        b.setAttribute('role', 'tab');
        b.addEventListener('click', () => show(key));
        bar.append(b);
      }
      show(TABS.some(([k]) => k === tab) ? tab : 'md');
      return [bar, panel];
    }

    function renderDetail(d) {
      const title = h('div', 'pg-title');
      add(title, h('h2', '', d.nome || d.uuid), h('span', 'sub', dateTime(d.creato)), chip(d.conversione));

      const actions = h('div', 'pg-actions');
      const link = (text, href, newTab) => { const a = h('a', 'btn btn-light btn-sm', text); a.href = href; if (newTab) { a.target = '_blank'; a.rel = 'noopener'; } return a; };
      add(actions,
        d.originale_disponibile && link('Apri originale', `api/documents/${d.uuid}/originale`, true),
        d.originale_disponibile && link('Scarica originale', `api/documents/${d.uuid}/originale?scarica=1`),
        d.markdown != null && link('Scarica Markdown', `api/documents/${d.uuid}/markdown`));

      const dl = h('dl', 'pg-meta');
      metaRow(dl, 'UUID', h('code', '', d.uuid));
      metaRow(dl, 'Richiedente', d.richiedente);
      metaRow(dl, 'Chat', d.chat_id && h('code', '', d.chat_id));
      metaRow(dl, 'Condominio', condominioOf(d));
      metaRow(dl, 'Tipo', [d.mime, fmtSize(d.dimensione_byte), d.pagine && `${d.pagine} ${d.pagine === 1 ? 'pagina' : 'pagine'}`].filter(Boolean).join(' · '));
      metaRow(dl, 'Conversione', [CONV[d.conversione] || d.conversione, d.modello].filter(Boolean).join(' · '));
      metaRow(dl, 'Errore conversione', d.errore_conversione);
      metaRow(dl, 'Recuperi da Redis', d.recuperi_archivio
        ? `${d.recuperi_archivio} ${d.recuperi_archivio === 1 ? 'volta' : 'volte'} senza riscaricare da CedHouse` +
          (d.ultimo_recupero ? ` · ultimo ${dateTime(d.ultimo_recupero)}` : '')
        : 'mai: finora solo scaricato da CedHouse');
      metaRow(dl, 'File originale', d.file_originale && h('code', '', d.file_originale));
      metaRow(dl, 'File Markdown', d.file_markdown && h('code', '', d.file_markdown));
      metaRow(dl, 'Sorgente', h('pre', '', JSON.stringify(d.sorgente, null, 2)));

      const nodes = [title, actions, dl, ...renderTabs(d)];
      if (d.accessi && d.accessi.length) {
        const table = h('table', 'pg-table');
        const head = table.createTHead().insertRow();
        for (const t of ['Quando', 'Fonte', 'Richiedente', 'Chat']) head.append(h('th', '', t));
        const body = table.createTBody();
        for (const a of d.accessi) {
          const r = body.insertRow();
          const fonte = h('td');
          if (a.fonte) fonte.append(h('span', 'pg-chip ' + a.fonte, a.fonte === 'archivio' ? 'Redis' : a.fonte === 'cedhouse' ? 'CedHouse' : a.fonte));
          r.append(h('td', '', dateTime(a.data)), fonte, h('td', '', a.richiedente || ''), h('td', '', a.chat_id || ''));
        }
        nodes.push(h('h3', '', `Richieste (${d.accessi.length})`), table);
      }
      v.detail.replaceChildren(...nodes);
    }

    async function loadDetail() {
      const uuid = selected;
      try {
        const d = await api.request('GET', 'api/documents/' + encodeURIComponent(uuid));
        if (alive() && uuid === selected) renderDetail(d);
      } catch (e) {
        if (alive() && uuid === selected) v.detail.replaceChildren(h('div', 'pg-empty', e.status === 404 ? 'Documento non trovato.' : e.message));
      }
    }
    function route(sub) {
      selected = parts(sub)[0] || null;
      v.select(Boolean(selected));
      renderList();
      if (selected) loadDetail();
      else v.detail.replaceChildren(h('div', 'pg-empty', 'Seleziona un documento dall\'elenco.'));
    }
    route(sub);
    loadList();
    return route;
  }

  // --- WhatsApp Business: collegamento del numero, link di attivazione e bot in pausa ----------
  function whatsapp(api, alive) {
    const body = h('div', 'card-body');
    api.page.replaceChildren(api.head('WhatsApp Business', 'Il tuo numero WhatsApp e le conversazioni in cui rispondi tu.'),
      add(h('div', 'card'), body));
    const button = (text, cls, onclick) => { const b = h('button', 'btn ' + cls, text); b.type = 'button'; b.addEventListener('click', onclick); return b; };
    const field = (label, input, help) => {
      const g = h('div', 'form-group');
      g.style.marginBottom = '12px';
      add(g, h('label', 'form-label', label), input, help ? h('p', 'pg-help', help) : null);
      return g;
    };
    const input = (attrs) => Object.assign(h('input', 'form-control'), attrs);
    const copy = async (text) => {
      try { await navigator.clipboard.writeText(text); api.toast('Copiato negli appunti'); } catch (e) { api.toast('Copia non riuscita', true); }
    };
    const linkRow = (url, label) => {
      const a = h('a', '', label || url);
      a.href = url; a.target = '_blank'; a.rel = 'noopener';
      return add(h('p', ''), a, ' ', button('Copia', 'btn-text btn-sm', () => copy(url)));
    };
    let last = null, link = null;
    const form = { numero: '', nome: '', metodo: 'sms' };   // non si perde a ogni aggiornamento

    async function collega(b) {
      b.disabled = true;
      try {
        link = await api.request('POST', 'api/whatsapp/collega');
        window.open(link.url, '_blank', 'noopener');
      } catch (e) { link = { error: e.message }; }
      b.disabled = false;
      last = null;
      await refresh();
    }
    async function call(b, method, url, data, done) {
      b.disabled = true;
      try { await api.request(method, url, data); if (done) api.toast(done); } catch (e) { b.disabled = false; api.toast(e.message, true); return; }
      last = null;
      await refresh();
    }
    async function riattiva(numero, b) {
      await call(b, 'DELETE', 'api/whatsapp/pausa/' + encodeURIComponent(numero));
    }

    function cellulareForm() {
      const numero = input({ type: 'tel', value: form.numero, placeholder: '+39 333 1234567', autocomplete: 'tel' });
      const nome = input({ type: 'text', value: form.nome, placeholder: 'Studio Rossi Amministrazioni', maxLength: 75 });
      const metodo = h('select', 'form-control');
      for (const [v, t] of [['sms', 'SMS'], ['voice', 'Chiamata vocale']]) { const o = h('option', '', t); o.value = v; metodo.append(o); }
      metodo.value = form.metodo;
      numero.addEventListener('input', () => { form.numero = numero.value; });
      nome.addEventListener('input', () => { form.nome = nome.value; });
      metodo.addEventListener('change', () => { form.metodo = metodo.value; });
      const go = button('Invia il codice', 'btn-primary', (e) => {
        if (!confirm(`Registrare ${numero.value} come numero WhatsApp dell'assistente?\n\nDa quel momento il numero funziona solo tramite l'assistente: NON potrai più usarlo nell'app WhatsApp del telefono. Se ora c'è WhatsApp su quel numero, eliminane prima l'account dall'app (Impostazioni → Account → Elimina account).`)) return;
        call(e.target, 'POST', 'api/whatsapp/cellulare', { numero: numero.value, nome: nome.value, metodo: metodo.value }, 'Codice richiesto: controlla il telefono');
      });
      return [
        h('p', '', 'I condomini scriveranno direttamente al tuo numero e l\'assistente risponderà da lì. Ti arriverà un codice di 6 cifre per confermare che il numero è tuo.'),
        h('p', 'pg-notice', 'Il numero non deve essere usato su WhatsApp: dopo la registrazione funziona solo tramite l\'assistente. Meglio un numero dedicato (anche una SIM in più) che il tuo cellulare personale.'),
        field('Numero di cellulare', numero, 'Con il prefisso internazionale. Deve poter ricevere SMS o chiamate.'),
        field('Nome mostrato su WhatsApp', nome, 'Il nome dello studio, approvato da Meta: niente nomi generici né indirizzi web.'),
        field('Codice via', metodo),
        add(h('div', 'pg-actions'), go),
      ];
    }

    function cellulare(d) {
      const nodes = [];
      const l = d.linea, r = d.registrazione;
      if (l && l.proprio) {
        nodes.push(h('h3', '', 'Il tuo numero'),
          h('p', '', `${l.numero || ''} · i condomini scrivono qui e risponde l'assistente` + (l.collegata ? ` · collegato il ${dateTime(l.collegata)}` : '')));
        if (!d.attivo) nodes.push(h('p', 'pg-notice', 'WhatsApp è spento: attivalo in Canali → WhatsApp.'));
        nodes.push(add(h('div', 'pg-actions'), button('Scollega il numero', 'btn-light', (e) => {
          if (confirm('Scollegare il numero? L\'assistente non risponderà più da lì e i tuoi condomini dovranno scrivere al numero comune.')) call(e.target, 'DELETE', 'api/whatsapp/cellulare', null, 'Numero scollegato');
        })));
        return nodes;
      }
      if (l) return [h('h3', '', 'Numero riservato'), h('p', '', `${l.numero || ''} · assegnato da chi amministra il sistema.`)];
      nodes.push(h('h3', '', 'Usa un tuo numero'));
      if (d.non_disponibile) { nodes.push(h('p', 'pg-notice', d.non_disponibile)); return nodes; }
      if (!r || r.fallita) {
        if (r && r.fallita) nodes.push(h('p', 'pg-notice', `Registrazione di ${r.numero} non riuscita (${r.stato})${r.errore ? ': ' + r.errore : ''}. Puoi riprovare.`));
        return nodes.concat(cellulareForm());
      }
      nodes.push(h('p', '', `${r.numero} · «${r.nome}» · ${STATI_TWILIO[r.stato] || r.stato}`));
      if (r.errore) nodes.push(h('p', 'pg-notice', r.errore));
      if (r.attende_codice) {
        const codice = input({ type: 'text', inputMode: 'numeric', autocomplete: 'one-time-code', maxLength: 8, placeholder: '123456' });
        codice.classList.add('mono');
        nodes.push(field(`Codice ricevuto ${r.metodo === 'voice' ? 'con la chiamata' : 'per SMS'}`, codice),
          add(h('div', 'pg-actions'),
            button('Conferma', 'btn-primary', (e) => call(e.target, 'POST', 'api/whatsapp/cellulare/codice', { codice: codice.value }, 'Codice accettato')),
            button('Mandami un nuovo codice', 'btn-light', (e) => call(e.target, 'POST', 'api/whatsapp/cellulare', { numero: r.numero, nome: r.nome, metodo: r.metodo }, 'Nuovo codice richiesto')),
            button('Annulla', 'btn-text', (e) => call(e.target, 'DELETE', 'api/whatsapp/cellulare'))));
        nodes.push(h('p', 'pg-help', 'Il codice non arriva? Aspetta qualche minuto prima di chiederne un altro, oppure scegli la chiamata vocale.'));
      } else {
        nodes.push(h('p', '', 'Twilio e Meta stanno completando la registrazione: di solito bastano pochi minuti. Questa pagina si aggiorna da sola.'),
          add(h('div', 'pg-actions'), button('Annulla', 'btn-text', (e) => call(e.target, 'DELETE', 'api/whatsapp/cellulare'))));
      }
      return nodes;
    }

    function metaBusiness(d) {
      const nodes = [];
      const l = d.linea;
      if (l && l.proprio) {
        nodes.push(h('h3', '', 'Numero collegato'),
          h('p', '', `${l.numero || 'Numero'}${l.coesistenza ? ' · usato anche nell\'app WhatsApp Business del telefono' : ''}` +
            (l.collegata ? ` · collegato il ${dateTime(l.collegata)}` : '')));
        if (!d.attivo) nodes.push(h('p', 'pg-notice', 'WhatsApp è spento: attivalo in Canali → WhatsApp e scegli a quali numeri deve rispondere l\'assistente.'));
      } else if (l) {
        nodes.push(h('h3', '', 'Numero riservato'), h('p', '', `${l.numero || ''} · assegnato da chi amministra il sistema.`));
      } else {
        nodes.push(h('h3', '', 'Collega il tuo WhatsApp Business'),
          h('p', '', 'L\'assistente risponderà dal numero del tuo studio. Puoi continuare a usare l\'app WhatsApp Business sul telefono: vedrai anche le sue risposte.'));
      }
      if (d.non_disponibile) nodes.push(h('p', 'pg-notice', d.non_disponibile));
      else {
        nodes.push(add(h('div', 'pg-actions'), button(l && l.proprio ? 'Collega di nuovo o cambia numero' : 'Collega WhatsApp Business', 'btn-primary', (e) => collega(e.target))));
        if (link && link.url) {
          const a = h('a', '', 'apri il collegamento');
          a.href = link.url; a.target = '_blank'; a.rel = 'noopener';
          nodes.push(add(h('p', 'pg-notice'), `Si è aperta una nuova scheda (se non la vedi, `, a, `). Il link vale ${link.minuti} minuti e una volta sola.`));
        } else if (link && link.error) nodes.push(h('p', 'pg-notice', link.error));
      }
      return nodes;
    }

    function attivazione(d) {
      const a = d.attivazione;
      if (!a) return [];
      const nodes = [h('h3', '', 'Link per i condomini'),
        h('p', '', `Manda questo link ai tuoi condomini (o mettilo nell'avviso in bacheca). Chi lo apre dal telefono e invia il messaggio «${a.testo}» a ${a.numero} viene aggiunto da solo ai numeri a cui risponde l'assistente: non devi copiarli a mano.`)];
      if (a.join_link) {
        nodes.push(h('p', 'pg-notice', `Numero di prova (Sandbox di Twilio): prima va inviato «${a.join}», poi il codice. La Sandbox va ripetuta dopo 3 giorni senza messaggi.`),
          linkRow(a.join_link, `1. ${a.join}`), linkRow(a.link, `2. ${a.testo}`));
      } else nodes.push(linkRow(a.link));
      if (d.rispondi_a_tutti) nodes.push(h('p', 'pg-help', 'Ora l\'assistente risponde a chiunque scriva al tuo numero: il link serve solo a presentarsi.'));
      nodes.push(add(h('div', 'pg-actions'), button('Nuovo codice', 'btn-light btn-sm', (e) => {
        if (confirm('Creare un nuovo codice? Il link vecchio smette di funzionare; chi è già attivo resta attivo.')) call(e.target, 'POST', 'api/whatsapp/attivazione', null, 'Nuovo codice creato');
      })));
      return nodes;
    }

    function render(d) {
      const nodes = d.fornitore === 'twilio' ? cellulare(d) : metaBusiness(d);
      nodes.push(...attivazione(d));
      if (d.fornitore !== 'twilio' || d.pausa.length) {
        nodes.push(h('h3', '', 'Conversazioni in cui rispondi tu'));
        if (!d.pausa.length) nodes.push(h('p', '', 'Nessuna. Quando rispondi a un condomino dall\'app WhatsApp Business, l\'assistente smette di rispondergli finché non lo riattivi qui.'));
        else {
          const table = h('table', 'pg-table');
          const head = table.createTHead().insertRow();
          for (const t of ['Condomino', 'In pausa dal', '']) head.append(h('th', '', t));
          const tb = table.createTBody();
          for (const p of d.pausa) {
            const r = tb.insertRow();
            const cell = h('td');
            cell.append(button('Riattiva l\'assistente', 'btn-light btn-sm', (e) => riattiva(p.numero, e.target)));
            r.append(h('td', '', '+' + p.numero), h('td', '', dateTime(p.dal)), cell);
          }
          nodes.push(table);
        }
      }
      body.replaceChildren(...nodes);
    }
    async function refresh() {
      const d = await api.request('GET', 'api/whatsapp');
      const key = JSON.stringify([d, link]);
      if (!alive() || key === last) return;
      // Non si ridisegna mentre l'amministratore scrive il codice o il numero
      if (last !== null && body.contains(document.activeElement) && document.activeElement.tagName === 'INPUT') return;
      last = key;
      render(d);
    }
    refresh().catch((e) => { if (alive()) body.replaceChildren(h('div', 'pg-empty', e.message)); });
    poll(alive, 10000, refresh);
    return () => {};
  }

  const STATI_TWILIO = {
    CREATING: 'in creazione', PENDING_VERIFICATION: 'in attesa del codice', VERIFYING: 'verifica del codice in corso',
    TWILIO_REVIEW: 'controllo di Twilio in corso', ONLINE: 'attivo', OFFLINE: 'non attivo',
  };

  const group = 'Attività';
  return [
    { id: 'whatsapp-business', group, title: 'WhatsApp Business', icon: 'whatsapp', render: whatsapp, text: 'Il tuo numero WhatsApp e le conversazioni in cui rispondi tu.' },
    { id: 'conversazioni', group, title: 'Conversazioni', icon: 'conversazioni', render: conversazioni, text: 'Ogni chat, come la vede il condomino.' },
    { id: 'condomini', group, title: 'Per condominio', icon: 'cedhouse', render: condomini, text: 'Le conversazioni per condominio e per condomino.' },
    { id: 'documenti', group, title: 'Documenti', icon: 'documenti', render: documenti, text: 'I documenti scaricati dal portale.' },
  ];
})();
