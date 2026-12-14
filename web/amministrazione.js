// Pagine dell'admin che non sono moduli: amministratori, numeri, stato e QR, password.
// configurazione.js le mette nel menu e chiama render(api). Mai innerHTML con dati.
window.CONFIG_PAGES = (function () {
  'use strict';
  let A; // strumenti di configurazione.js: el, icon, toast, page, head, request
  const el = (...args) => A.el(...args);

  const date = (v) => (v ? new Date(v).toLocaleString('it-IT', { dateStyle: 'short', timeStyle: 'short' }) : 'mai');
  const button = (text, onclick, cls = 'btn btn-light btn-sm') => el('button', { type: 'button', class: cls, text, onclick });
  function card(title, subtitle, ...body) {
    return el('div', { class: 'card' },
      el('div', { class: 'card-header' }, el('div', { class: 'grow' }, el('h2', { text: title }), subtitle ? el('p', { text: subtitle }) : null)), ...body);
  }
  function field(label, name, value = '', opts = {}) {
    const input = el('input', { class: 'form-control', name, value, type: opts.type || 'text', placeholder: opts.placeholder || '', autocomplete: 'off', maxLength: opts.max || 160 });
    return el('div', { class: 'form-group half' }, el('label', { class: 'form-label', text: label }), input, opts.help ? el('p', { class: 'form-text', text: opts.help }) : null);
  }
  const read = (form) => Object.fromEntries([...form.querySelectorAll('input[name]')].map((i) => [i.name, i.type === 'checkbox' ? i.checked : i.value.trim()]));
  async function act(fn, done) {
    try { const r = await fn(); if (done) await done(r); } catch (e) { A.toast(e.message, true); }
  }
  // La password si vede solo adesso: resta sulla pagina finché l'admin non la chiude
  function showPassword(username, password, chat) {
    const box = el('div', { class: 'alert success' }, el('div', {},
      el('p', { text: `Credenziali di ${username}. Copiale ora: la password non si potrà più rivedere.` }),
      el('p', {}, 'Nome utente: ', el('code', { text: username }), el('br'), 'Password provvisoria: ', el('code', { text: password })),
      chat ? el('p', {}, 'Chat web: ', el('code', { text: chat })) : null,
      button('Ho copiato, chiudi', () => box.remove())));
    A.page.prepend(box);
    window.scrollTo(0, 0);
  }

  // --- Amministratori --------------------------------------------------------------------
  async function amministratori() {
    const data = await A.request('GET', 'api/amministratori');
    const create = el('form', { class: 'card-body', onsubmit: (e) => {
      e.preventDefault();
      act(() => A.request('POST', 'api/amministratori', read(create)), async (r) => { await amministratori(); showPassword(r.username, r.password); });
    } }, el('div', { class: 'form-grid' },
      field('Nome e cognome *', 'nome'), field('Studio', 'studio'), field('E-mail', 'email'), field('Telefono', 'telefono'),
      field('Nome utente *', 'username', '', { placeholder: 'mario.rossi', max: 40, help: 'Minuscole, cifre, . _ - Non si potrà cambiare: fa parte dell\'indirizzo della chat web.' }),
      field('Password', 'password', '', { type: 'password', max: 200, help: 'Vuota = ne viene generata una. Al primo accesso l\'amministratore la cambia.' })),
    el('p', {}, el('button', { type: 'submit', class: 'btn btn-primary', text: 'Crea amministratore' })));
    const rows = data.amministratori.map((u) => el('tr', {},
      el('td', {}, el('b', { text: u.nome }), el('div', { class: 'muted', text: [u.username, u.studio].filter(Boolean).join(' · ') })),
      el('td', {}, el('span', { class: 'badge ' + (u.attivo ? 'success' : 'secondary'), text: u.attivo ? 'Attivo' : 'Disattivato' }),
        u.cambia_password ? el('div', { class: 'muted', text: 'password provvisoria' }) : null),
      el('td', {}, u.phone_number_id ? `riservato: ${u.phone_number_id}` : 'comune', el('div', { class: 'muted', text: `${u.numeri} ${u.numeri === 1 ? 'numero associato' : 'numeri associati'}` })),
      el('td', { class: 'muted', text: date(u.ultimo_accesso) }),
      el('td', { class: 'right' }, button('Gestisci', () => dettaglio(u, data.dati_precedenti)))));
    A.page.replaceChildren(
      A.head('Amministratori', 'Chi usa il sistema: ognuno ha le sue credenziali, le sue impostazioni e vede solo i suoi dati.'),
      card('Elenco', null, rows.length ? el('table', { class: 'table' },
        el('thead', {}, el('tr', {}, ...['Amministratore', 'Stato', 'Numero WhatsApp', 'Ultimo accesso', ''].map((t) => el('th', { text: t })))),
        el('tbody', {}, rows)) : el('div', { class: 'card-body muted', text: 'Nessun amministratore: creane uno qui sotto.' })),
      card('Nuovo amministratore', 'Riceverà nome utente e password provvisoria.', create));
  }

  function dettaglio(u, owner) {
    const attivo = el('input', { type: 'checkbox', name: 'attivo', checked: u.attivo });
    const form = el('form', { class: 'card-body', onsubmit: (e) => {
      e.preventDefault();
      act(() => A.request('PUT', `api/amministratori/${u.id}`, read(form)), async () => { A.toast('Salvato'); await amministratori(); });
    } }, el('div', { class: 'form-grid' },
      field('Nome e cognome *', 'nome', u.nome), field('Studio', 'studio', u.studio), field('E-mail', 'email', u.email), field('Telefono', 'telefono', u.telefono),
      field('Numero WhatsApp riservato', 'phone_number_id', u.phone_number_id, { max: 20, help: 'Numero WhatsApp solo di questo amministratore. Con Meta: il Phone Number ID, nello stesso account. Con Twilio: il numero con il prefisso, già mittente WhatsApp dell\'account (di solito lo registra l\'amministratore dal suo pannello). Vuoto = usa quello comune.' }),
      el('div', { class: 'form-group half' }, el('label', { class: 'form-label' }, attivo, ' Attivo'),
        el('p', { class: 'form-text', text: 'Se disattivato non entra più e il sistema non risponde ai suoi condomini.' }))),
    el('p', {}, el('button', { type: 'submit', class: 'btn btn-primary', text: 'Salva' })));

    const reset = el('div', { class: 'card-body' }, button('Genera una nuova password', () => {
      if (confirm(`Generare una nuova password per ${u.username}? Quella attuale smette di funzionare.`)) {
        act(() => A.request('POST', `api/amministratori/${u.id}/password`, {}), (r) => showPassword(u.username, r.password));
      }
    }));

    const file = (name) => el('input', { type: 'file', class: 'form-control', 'data-file': name });
    const dati = el('input', { type: 'checkbox', checked: !owner, disabled: Boolean(owner) && owner !== String(u.id) });
    const importa = el('div', { class: 'card-body' }, el('div', { class: 'form-grid' },
      ...[['env', 'File .env *'], ['email_toml', 'File email.toml'], ['contatti', 'File documenti/contatti.md']].map(([k, l]) =>
        el('div', { class: 'form-group half' }, el('span', { class: 'form-label', text: l }), file(k)))),
    el('p', {}, el('label', {}, dati, ' Assegna a questo amministratore anche conversazioni, documenti e consensi già presenti')),
    el('p', { class: 'form-text warn', text: 'Sostituisce le impostazioni di questo amministratore e quelle generali (modello, WhatsApp, limiti, log) con i valori del file.' }),
    button('Importa', () => act(async () => {
      const body = { dati: dati.checked };
      for (const i of importa.querySelectorAll('[data-file]')) body[i.dataset.file] = i.files[0] ? await i.files[0].text() : '';
      return A.request('POST', `api/amministratori/${u.id}/importa`, body);
    }, (r) => { A.toast('Importazione completata'); if (r.avvisi.length) importa.prepend(el('div', { class: 'alert warning' }, el('ul', {}, r.avvisi.map((t) => el('li', { text: t }))))); })));

    const elimina = el('div', { class: 'card-body' }, el('p', { class: 'form-text', text: 'Cancella per sempre l\'account, le impostazioni e i suoi dati della gestione interventi (condomini, segnalazioni, fatture). Per sospenderlo basta disattivarlo.' }),
      button('Elimina', () => {
        const name = prompt(`Per eliminare scrivi il nome utente: ${u.username}`);
        if (name) act(() => A.request('DELETE', `api/amministratori/${u.id}?conferma=${encodeURIComponent(name)}`), async () => { A.toast('Eliminato'); await amministratori(); });
      }));
    A.page.replaceChildren(
      el('p', {}, button('← Tutti gli amministratori', () => act(amministratori))),
      A.head(u.nome, u.username),
      card('Dati', `Chat web: ${u.chat}`, form), card('Password', null, reset),
      card('Importa la configurazione precedente', 'Dalla versione con un solo amministratore, configurata con il file .env.', importa),
      card('Elimina', null, elimina));
  }

  // --- Numeri ------------------------------------------------------------------------------
  async function numeri() {
    const [data, people] = await Promise.all([A.request('GET', 'api/numeri'), A.request('GET', 'api/amministratori')]);
    const select = (attrs) => el('select', { class: 'form-control', ...attrs },
      el('option', { value: '', text: 'Scegli l\'amministratore…' }), ...people.amministratori.map((u) => el('option', { value: String(u.id), text: u.nome })));
    const assign = (canale, numero, id) => act(async () => {
      if (!id) throw new Error('Scegli l\'amministratore');
      return A.request('POST', 'api/numeri', { canale, numero, user_id: Number(id) });
    }, async () => { A.toast('Numero associato'); await numeri(); });
    const canale = el('select', { class: 'form-control' }, el('option', { value: 'whatsapp', text: 'WhatsApp' }), el('option', { value: 'telegram', text: 'Telegram' }));
    const numero = el('input', { class: 'form-control', placeholder: '393331234567 oppure ID Telegram' });
    const who = select({});
    const table = (head, rows) => el('table', { class: 'table' }, el('thead', {}, el('tr', {}, head.map((t) => el('th', { text: t })))), el('tbody', {}, rows));
    A.page.replaceChildren(
      A.head('Numeri', 'Sulle linee comuni è il numero di chi scrive a dire di quale amministratore è il messaggio. Un numero può essere di un solo amministratore.'),
      card('Associa un numero', 'Si aggiunge all\'elenco "a cui rispondere" dell\'amministratore.', el('div', { class: 'card-body' },
        el('div', { class: 'form-grid' }, ...[['Canale', canale], ['Numero', numero], ['Amministratore', who]].map(([l, n]) =>
          el('div', { class: 'form-group half' }, el('span', { class: 'form-label', text: l }), n))),
        el('p', {}, button('Associa', () => assign(canale.value, numero.value, who.value), 'btn btn-primary')))),
      card('Da associare', 'Hanno scritto negli ultimi 30 giorni e non sono di nessuno: non hanno ricevuto risposte e il testo non è stato salvato.',
        data.sconosciuti.length ? table(['Numero', 'Nome', 'Ultimo messaggio', 'Amministratore', ''], data.sconosciuti.map((n) => {
          const s = select({});
          return el('tr', {}, el('td', { text: `${n.canale} ${n.numero}` }), el('td', { text: n.nome || '' }), el('td', { class: 'muted', text: date(n.ultimo) }),
            el('td', {}, s), el('td', { class: 'right' }, button('Associa', () => assign(n.canale, n.numero, s.value))));
        })) : el('div', { class: 'card-body muted', text: 'Nessuno.' })),
      card('Associati', null, data.assegnati.length ? table(['Numero', 'Amministratore', ''], data.assegnati.map((n) => el('tr', {},
        el('td', { text: `${n.canale} ${n.numero}` }), el('td', { text: n.nome }), el('td', { class: 'right' }, button('Togli', () =>
          act(() => A.request('POST', 'api/numeri/togli', { canale: n.canale, numero: n.numero, user_id: n.user_id }), numeri)))))) :
        el('div', { class: 'card-body muted', text: 'Nessun numero associato.' })));
  }

  // --- Stato e QR ----------------------------------------------------------------------------
  const STATE = { open: ['success', 'Collegato'], qr: ['warning', 'Da collegare'], connecting: ['warning', 'In connessione'], error: ['danger', 'Errore'], disabled: ['secondary', 'Spento'] };
  const stato = (s) => { const [c, t] = STATE[s] || ['secondary', s || 'Spento']; return el('span', { class: 'badge ' + c, text: t }); };
  async function status(alive) {
    if (!alive()) return;
    let s;
    try { s = await A.request('GET', 'api/stato'); } catch (e) { A.toast(e.message, true); }
    if (!alive()) return;
    if (s) {
      const wa = s.whatsapp, bots = Object.entries(s.telegram.bots || {}), lines = Object.entries(wa.lines || {});
      const row = (name, st, info) => el('tr', {}, el('td', { text: name }), el('td', {}, stato(st)), el('td', { class: 'muted', text: info || '' }));
      const rows = [row('Database', s.database ? 'open' : 'error'), row('Chat web', s.web.state),
        ...(lines.length ? lines.map(([id, l]) => row(`WhatsApp · ${id}`, l.state, l.error || [l.me, l.verified_name].filter(Boolean).join(' · '))) : [row('WhatsApp', wa.state, wa.error || wa.me)]),
        ...(bots.length ? bots.map(([id, b]) => row(id === '0' ? 'Telegram · bot comune' : `Telegram · amministratore ${id}`, b.state, b.username && '@' + b.username)) : [row('Telegram', 'disabled')])];
      A.page.replaceChildren(A.head('Stato e QR', 'Si aggiorna da sola ogni 3 secondi.'),
        card('Canali', null, el('table', { class: 'table' }, el('tbody', {}, rows))),
        ...(wa.state === 'qr' && wa.qr ? [card('Collega WhatsApp', 'Sul telefono: Impostazioni → Dispositivi collegati → Collega un dispositivo.',
          el('div', { class: 'card-body' }, el('img', { src: wa.qr, alt: 'QR per collegare WhatsApp', width: '288', height: '288' })))] : []));
    }
    setTimeout(() => status(alive), 3000);
  }

  // --- Password ---------------------------------------------------------------------------
  function password() {
    const form = el('form', { class: 'card-body', onsubmit: (e) => {
      e.preventDefault();
      const v = read(form);
      if (v.nuova !== v.ripeti) { A.toast('Le due password sono diverse', true); return; }
      act(() => A.request('POST', 'api/password', { vecchia: v.vecchia, nuova: v.nuova }), () => { form.reset(); A.toast('Password cambiata'); });
    } }, el('div', { class: 'form-grid' }, field('Password attuale', 'vecchia', '', { type: 'password', max: 200 }),
      field('Nuova password', 'nuova', '', { type: 'password', max: 200 }), field('Ripeti la nuova password', 'ripeti', '', { type: 'password', max: 200 })),
    el('p', {}, el('button', { type: 'submit', class: 'btn btn-primary', text: 'Cambia password' })));
    A.page.replaceChildren(A.head('Password dell\'admin', 'Serve per entrare in questa interfaccia.'), card('Cambia password', null, form,
      el('div', { class: 'card-body' }, button('Esci', () => act(() => A.request('POST', 'api/logout', {}), () => { location.href = 'login'; })))));
  }

  const wrap = (fn) => (api, alive) => { A = api; return act(() => fn(alive)); };
  return [
    { id: 'amministratori', title: 'Amministratori', icon: 'people', render: wrap(amministratori) },
    { id: 'numeri', title: 'Numeri', icon: 'whatsapp', render: wrap(numeri) },
    { id: 'stato', title: 'Stato e QR', icon: 'bolt', render: wrap(status) },
    { id: 'password', title: 'Password ed esci', icon: 'power', render: wrap(password) },
  ];
})();
