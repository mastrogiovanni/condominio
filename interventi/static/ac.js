// Dashboard dell'amministratore di condominio: panoramica, segnalazioni con il workflow, condomini,
// rubrica degli operai, manutenzioni periodiche, fatture.
"use strict";
(() => {
  const { GET, POST, PUT, DEL, api, h, clear, fmtDate, fmtDateTime, fmtWhen, euro, bytes, toast, modal, formModal,
    confirmDialog, emptyState, contactButtons, showFormError } = GI;
  const root = document.getElementById("root");
  let me = null, meta = null, main = null;
  const STATI = {};
  const CHIUSE = new Set(["completata", "fatturata", "pagata", "annullata"]);
  // Percorso tipico mostrato in alto nel dettaglio; gli altri stati si collocano sul passo più vicino
  const PERCORSO = ["aperta", "assegnata", "sopralluogo", "programmata", "completata", "fatturata", "pagata"];
  const POSIZIONE = { preventivo: 2, in_lavorazione: 3, da_ritornare: 3 };

  window.onUnauthorized = () => showLogin();

  // ---------- Avvio e accesso ----------
  async function start() {
    let s;
    try { s = await GET("/api/sessione"); } catch (e) { clear(root, h("div.loading", e.message)); return; }
    if (!s.autenticato) return showLogin();
    me = s.ac;
    if (me.cambia_password) return showFirstPassword();
    try { meta = await GET("/api/meta"); } catch (e) { clear(root, h("div.loading", e.message)); return; }
    meta.stati.forEach((x) => (STATI[x.id] = x));
    showApp();
  }

  function logo(sub) {
    return h("a.logo", { href: "#/" }, h("img", { src: "/static/logo.svg", alt: "" }),
      h("span", "Gestione interventi", h("small", sub)));
  }

  function loginShell(title, em, text, card) {
    clear(root, h("div.login", h("div.aurora", h("span"), h("span"), h("span")), h("div.grid-bg"),
      h("div.login-box", logo("Per amministratori di condominio"), h("h1", title, h("em", em)), h("p", text), card)));
  }

  function showLogin() {
    const user = h("input", { autocomplete: "username", placeholder: "nome.utente", autocapitalize: "none" });
    const pw = h("input", { type: "password", autocomplete: "current-password", placeholder: "Password" });
    const err = h("div.form-err", { hidden: true });
    const btn = h("button.btn.btn-primary", { type: "submit" }, "Entra →");
    loginShell("Il tuo ", "cantiere", "Segnalazioni, operai, manutenzioni e fatture dei tuoi condomini, in un posto solo.",
      h("form.login-card", { onsubmit: async (e) => {
        e.preventDefault(); btn.disabled = true; err.hidden = true;
        try { await POST("/api/login", { username: user.value, password: pw.value }); start(); }
        catch (x) { err.textContent = x.message; err.hidden = false; }
        finally { btn.disabled = false; }
      } }, err, h("div", h("label.fl", "Nome utente"), user), h("div", h("label.fl", "Password"), pw), btn,
      h("p.hint.center", "Credenziali dimenticate? Chiedile all'amministratore del sistema.")));
    user.focus();
  }

  function showFirstPassword() {
    const a = h("input", { type: "password", autocomplete: "current-password" });
    const n = h("input", { type: "password", autocomplete: "new-password" });
    const n2 = h("input", { type: "password", autocomplete: "new-password" });
    const err = h("div.form-err", { hidden: true });
    const btn = h("button.btn.btn-primary", { type: "submit" }, "Salva e continua →");
    loginShell("Benvenuto, ", me.nome.split(" ")[0], "Scegli una password personale al posto di quella provvisoria.",
      h("form.login-card", { onsubmit: async (e) => {
        e.preventDefault(); err.hidden = true;
        if (n.value !== n2.value) { err.textContent = "Le due password non coincidono"; err.hidden = false; return; }
        btn.disabled = true;
        try { await POST("/api/password", { attuale: a.value, nuova: n.value }); toast("Password aggiornata"); start(); }
        catch (x) { err.textContent = x.message; err.hidden = false; }
        finally { btn.disabled = false; }
      } }, err, h("div", h("label.fl", "Password provvisoria"), a),
      h("div", h("label.fl", "Nuova password"), n, h("div.hint", "Almeno 10 caratteri.")),
      h("div", h("label.fl", "Ripeti la nuova password"), n2), btn,
      h("button.btn.btn-ghost", { type: "button", onclick: logout }, "Esci")));
    a.focus();
  }

  async function logout() { try { await POST("/api/logout"); } catch { } me = null; location.hash = ""; showLogin(); }

  // ---------- Struttura ----------
  const NAV = [
    ["", "Panoramica", "◎"], ["segnalazioni", "Segnalazioni", "⚑"], ["condomini", "Condomini", "▦"],
    ["operai", "Operai", "☎"], ["manutenzioni", "Manutenzioni", "↻"], ["fatture", "Fatture", "€"], ["account", "Account", "⚙"]];

  function showApp() {
    main = h("main");
    const nav = h("nav.nav", NAV.map(([p, label, ic]) => h("a", { href: "#/" + p, dataset: { p } }, h("span.ic", ic), label)));
    clear(root, h("div.app",
      h("aside.side", h("div.top", logo(me.studio || me.nome), h("button.btn.btn-ghost.btn-sm.menu-out", { onclick: logout }, "Esci")), nav,
        h("div.side-foot", h("b", me.nome), "@" + me.username, h("div.row", h("button.btn.btn-ghost.btn-sm", { onclick: logout }, "Esci")))),
      main));
    window.onhashchange = route;
    route();
  }

  function route() {
    if (!main) return;
    const [, sec = "", id] = (location.hash.replace(/^#/, "").split("?")[0] || "/").split("/");
    root.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("on", a.dataset.p === sec));
    const views = { "": viewHome, segnalazioni: id ? () => viewDettaglio(id) : viewSegnalazioni, condomini: viewCondomini,
      operai: viewOperai, manutenzioni: viewManutenzioni, fatture: viewFatture, account: viewAccount };
    clear(main, h("div.loading", "Caricamento…"));
    window.scrollTo(0, 0);
    (views[sec] || viewHome)().catch((e) => { if (e.status !== 401) clear(main, emptyState("Qualcosa non va", e.message)); });
  }

  const head = (eyebrow, title, text, ...actions) => h("div.page-head",
    h("div", h("div.eyebrow", eyebrow), h("h1", title), text && h("p", text)), actions.length ? h("div.actions", actions) : null);

  const statoChip = (s) => h("span.chip", { class: STATI[s]?.colore || "" }, STATI[s]?.nome || s);
  const prioritaChip = (p) => p === "urgente" ? h("span.chip.coral.plain", "Urgente") : p === "alta" ? h("span.chip.amber.plain", "Priorità alta") : null;
  const numero = (s) => `${s.numero}/${s.anno}`;
  const operaioLabel = (o) => o.mestiere ? `${o.nome} — ${o.mestiere}` : o.nome;

  async function loadRefs() {
    const [condomini, operai] = await Promise.all([GET("/api/condomini"), GET("/api/operai")]);
    return { condomini, operai };
  }
  const condominioOptions = (list, keep) => list.filter((c) => !c.archiviato || c.id === keep).map((c) => [c.id, c.nome]);
  const operaioOptions = (list, keep, none = "— nessuno —") => [["", none], ...list.filter((o) => !o.archiviato || o.id === keep).map((o) => [o.id, operaioLabel(o)])];

  function segnalazioneItem(s, extra) {
    return h("a.item", { href: `#/segnalazioni/${s.id}` },
      h("div", h("div.t", h("span.num", numero(s)), s.titolo, prioritaChip(s.priorita)),
        h("div.s", h("span", "🏢 " + s.condominio), s.operaio && h("span", "🔧 " + s.operaio),
          s.appuntamento && !CHIUSE.has(s.stato) && h("span", "📅 " + fmtWhen(s.appuntamento)),
          s.categoria && h("span", s.categoria), extra)),
      h("div.r", statoChip(s.stato)));
  }

  // ---------- Panoramica ----------
  async function viewHome() {
    const p = await GET("/api/panoramica");
    const c = p.conteggi, sum = (...ks) => ks.reduce((t, k) => t + (c[k] || 0), 0);
    const aperte = sum("aperta", "assegnata", "sopralluogo", "preventivo", "programmata", "in_lavorazione", "da_ritornare");
    const stat = (n, l, href, cls) => h("a.stat", { href, class: cls }, h("div.l", l), h("div.n", n));
    const card = (title, link, items, empty) => h("div.card",
      h("div.card-head", h("h2", title), link && h("a.btn.btn-sm.btn-ghost", { href: link }, "Vedi tutte →")),
      items.length ? h("div.list", items) : h("div.empty", empty));
    const ora = new Date().getHours();
    clear(main,
      head(new Date().toLocaleDateString("it-IT", { weekday: "long", day: "numeric", month: "long" }),
        `${ora < 13 ? "Buongiorno" : ora < 18 ? "Buon pomeriggio" : "Buonasera"}, ${me.nome.split(" ")[0]}`,
        `${p.totali.condomini} condomini · ${p.totali.operai} operai in rubrica`,
        h("button.btn.btn-primary", { onclick: () => nuovaSegnalazione() }, "+ Nuova segnalazione")),
      h("div.stats",
        stat(aperte, "Interventi in corso", "#/segnalazioni", "hero"),
        stat(c.aperta || 0, "Da assegnare", "#/segnalazioni?stato=aperta", "accent-coral"),
        stat(c.completata || 0, "Chiusi da fatturare", "#/segnalazioni?stato=completata", "accent-teal"),
        stat(euro(p.fatture_da_pagare.totale), `${p.fatture_da_pagare.n} fatture da pagare`, "#/fatture", "accent-violet")),
      h("div.grid.grid-3",
        h("div", card("Prossimi appuntamenti", "#/segnalazioni", p.appuntamenti.map((s) => segnalazioneItem(s)), "Nessun appuntamento nei prossimi 15 giorni."),
          card("Ultime modifiche", "#/segnalazioni", p.recenti.map((s) => segnalazioneItem(s)),
            emptyState("Nessuna segnalazione", "Registra il primo guasto o la prima riparazione da fare."))),
        h("div.narrow", card("Urgenti e priorità alta", null, p.urgenti.map((s) => segnalazioneItem(s)), "Niente di urgente aperto. 👍"),
          card("Manutenzioni in scadenza", "#/manutenzioni", p.scadenze.map((r) => h("a.item", { href: "#/manutenzioni" },
            h("div", h("div.t", r.titolo), h("div.s", h("span", r.condominio))), h("div.r", h("span.chip.violet.plain", fmtDate(r.prossima))))),
            "Nessuna scadenza nei prossimi 30 giorni."))));
  }

  // ---------- Segnalazioni ----------
  function segnalazioneFields(refs, s = {}) {
    return [
      { name: "condominio_id", label: "Condominio", type: "select", required: true, options: [["", "— scegli —"], ...condominioOptions(refs.condomini, s.condominio_id)] },
      { name: "titolo", label: "Cosa succede", required: true, placeholder: "Es. Perdita d'acqua nel locale caldaia", full: true },
      { name: "categoria", label: "Categoria", type: "select", options: [["", "—"], ...meta.categorie.map((c) => [c, c])] },
      { name: "priorita", label: "Priorità", type: "select", options: meta.priorita.map((p) => [p, p[0].toUpperCase() + p.slice(1)]), value: "normale" },
      { name: "luogo", label: "Dove", placeholder: "Scala B, 3° piano, box 12…" },
      { name: "segnalato_da", label: "Segnalato da", placeholder: "Sig.ra Bianchi, int. 5" },
      { name: "descrizione", label: "Descrizione", type: "textarea", full: true },
      { type: "section", label: "Operaio e appuntamento" },
      { name: "operaio_id", label: "Operaio", type: "select", options: operaioOptions(refs.operai, s.operaio_id) },
      { name: "appuntamento", label: "Appuntamento", type: "datetime" },
      { name: "preventivo", label: "Preventivo (€)", type: "money", placeholder: "0,00" },
    ];
  }

  async function nuovaSegnalazione(preset = {}) {
    const refs = await loadRefs();
    if (!refs.condomini.filter((c) => !c.archiviato).length) {
      toast("Prima registra almeno un condominio", true); location.hash = "#/condomini"; return;
    }
    formModal({ title: "Nuova segnalazione", subtitle: "Un guasto o una riparazione da fare. Con un operaio è già assegnata; con anche la data, programmata.",
      fields: segnalazioneFields(refs), values: preset, label: "Registra",
      submit: async (v) => { const r = await POST("/api/segnalazioni", v); toast("Segnalazione registrata"); location.hash = `#/segnalazioni/${r.id}`; } });
  }

  async function viewSegnalazioni() {
    const qs = new URLSearchParams(location.hash.split("?")[1] || "");
    const [refs, list] = [await loadRefs(), h("div.list")];
    const state = { vista: qs.get("stato") ? "" : "aperte", stato: qs.get("stato") || "", condominio: qs.get("condominio") || "", operaio: qs.get("operaio") || "", q: "" };
    const seg = h("div.seg", [["aperte", "In corso"], ["chiuse", "Chiuse"], ["", "Tutte"]].map(([v, l]) =>
      h("button", { type: "button", class: state.vista === v ? "on" : "", onclick: (e) => {
        state.vista = v; seg.querySelectorAll("button").forEach((b) => b.classList.remove("on")); e.target.classList.add("on"); load();
      } }, l)));
    const sel = (key, opts) => { const s = h("select", { onchange: () => { state[key] = s.value; load(); } }, opts.map(([v, l]) => h("option", { value: String(v) }, l))); s.value = state[key]; return s; };
    let t;
    const search = h("input", { type: "search", placeholder: "Cerca titolo, condominio o numero (12/2026)…", oninput: () => { clearTimeout(t); t = setTimeout(() => { state.q = search.value.trim(); load(); }, 250); } });
    async function load() {
      const p = new URLSearchParams(Object.entries(state).filter(([, v]) => v));
      const rows = await GET("/api/segnalazioni?" + p);
      clear(list, rows.length ? rows.map((s) => segnalazioneItem(s)) : emptyState("Nessuna segnalazione", "Nessuna segnalazione con questi filtri."));
    }
    clear(main, head("Interventi", "Segnalazioni", "Guasti e riparazioni, dalla segnalazione alla fattura.",
      h("button.btn.btn-primary", { onclick: () => nuovaSegnalazione() }, "+ Nuova segnalazione")),
    h("div.card", h("div.filters", seg, search,
      sel("stato", [["", "Tutti gli stati"], ...meta.stati.map((s) => [s.id, s.nome])]),
      sel("condominio", [["", "Tutti i condomini"], ...refs.condomini.map((c) => [c.id, c.nome])]),
      sel("operaio", [["", "Tutti gli operai"], ...refs.operai.map((o) => [o.id, operaioLabel(o)])])), list));
    await load();
  }

  function stepper(stato) {
    if (stato === "annullata") return null;
    const pos = PERCORSO.includes(stato) ? PERCORSO.indexOf(stato) : POSIZIONE[stato];
    return h("div.steps", PERCORSO.map((p, i) => h("div.step", { class: i < pos ? "done" : i === pos ? "now" : "" },
      i === pos && !PERCORSO.includes(stato) ? STATI[stato].nome : STATI[p].nome)));
  }

  function messaggioOperaio(s) {
    return [`Buongiorno, sono ${me.nome}${me.studio ? " (" + me.studio + ")" : ""}.`,
      `Intervento ${numero(s)}: ${s.titolo}`, `Condominio: ${s.condominio}${s.condominio_indirizzo ? ", " + s.condominio_indirizzo : ""}`,
      s.luogo && `Dove: ${s.luogo}`, s.descrizione && `Dettagli: ${s.descrizione}`,
      s.appuntamento && `Appuntamento: ${fmtDateTime(s.appuntamento)}`].filter(Boolean).join("\n");
  }

  async function viewDettaglio(id) {
    const [s, refs] = await Promise.all([GET(`/api/segnalazioni/${id}`), loadRefs()]);
    const reload = () => viewDettaglio(id);
    const kv = (label, val) => val ? h("div", h("small", label), h("b", val)) : null;
    const azioni = s.passaggi.map((p) => h("button.btn", {
      class: p === "annullata" ? "btn-ghost" : PERCORSO.indexOf(p) > PERCORSO.indexOf(s.stato) || ["completata", "fatturata", "pagata"].includes(p) ? "btn-primary" : "",
      onclick: () => passaggio(s, p, refs, reload) }, labelPassaggio(s.stato, p)));
    const op = refs.operai.find((o) => o.id === s.operaio_id);
    clear(main,
      h("a.back", { href: "#/segnalazioni" }, "← Segnalazioni"),
      h("div.page-head",
        h("div", h("div.eyebrow", `Intervento ${numero(s)}`), h("h1", s.titolo),
          h("div.tag-row", { class: "row" }, statoChip(s.stato), prioritaChip(s.priorita), s.categoria && h("span.chip.plain", s.categoria),
            s.routine_id && h("span.chip.violet.plain", "↻ Manutenzione periodica"))),
        h("div.actions",
          h("button.btn", { onclick: () => modificaSegnalazione(s, refs, reload) }, "Modifica"),
          h("button.btn.btn-ghost.btn-danger", { onclick: async () => {
            if (await confirmDialog("Eliminare la segnalazione?", "Verrà cancellata con la sua storia. Le fatture collegate restano, scollegate.")) {
              await DEL(`/api/segnalazioni/${s.id}`); toast("Eliminata"); location.hash = "#/segnalazioni";
            } } }, "Elimina"))),
      h("div.card", h("div.card-head", h("h3", "Avanzamento"), h("span.muted.small", STATI[s.stato].descrizione)), stepper(s.stato),
        azioni.length ? h("div.transitions", azioni) : h("p.muted.small", "Intervento concluso.")),
      h("div.grid.grid-3", { class: "row" },
        h("div",
          h("div.card", h("div.card-head", h("h3", "Dettagli")),
            h("div.kv", kv("Condominio", s.condominio), kv("Indirizzo", s.condominio_indirizzo), kv("Dove", s.luogo),
              kv("Segnalato da", s.segnalato_da), kv("Registrata", fmtDateTime(s.creato)),
              kv("Appuntamento", s.appuntamento && fmtDateTime(s.appuntamento)), kv("Preventivo", euro(s.preventivo)),
              kv("Chiusa", s.chiuso && fmtDateTime(s.chiuso))),
            s.descrizione && [h("div.hr"), h("div.prose", s.descrizione)],
            s.esito && [h("div.hr"), h("small.eyebrow", "Esito del lavoro"), h("div.prose", { class: "row" }, s.esito)]),
          h("div.card", h("div.card-head", h("h3", "Fatture"),
            h("button.btn.btn-sm.btn-primary", { onclick: () => caricaFattura({ segnalazione_id: s.id, operaio_id: s.operaio_id, condominio_id: s.condominio_id }, reload) }, "+ Carica fattura")),
          s.fatture.length ? h("div.list", s.fatture.map((f) => fatturaItem(f, reload, true))) : h("p.muted.small", "Nessuna fattura collegata. Quando l'intervento è chiuso da fatturare, caricare la fattura lo porta a «Chiusa fatturata»."))),
        h("div",
          h("div.card", h("div.card-head", h("h3", "Operaio")),
            op ? [h("div.t", h("b", op.nome)), h("div.muted.small", [op.mestiere, op.ditta].filter(Boolean).join(" · ")), h("div", { class: "row" }, h("br"), contactButtons(op.telefono, messaggioOperaio(s))),
              op.telefono2 && h("div", h("br"), contactButtons(op.telefono2))]
              : h("p.muted.small", "Nessun operaio assegnato.")),
          h("div.card", h("div.card-head", h("h3", "Storia"), h("button.btn.btn-sm", { onclick: () => nota(s, reload) }, "+ Nota")),
            h("ul.timeline", [...s.eventi].reverse().map((e) => h("li", { class: e.stato_a ? "st" : "" },
              h("time", fmtDateTime(e.creato)),
              e.stato_a && h("div.what", e.stato_da ? [statoChip(e.stato_da), "→"] : null, statoChip(e.stato_a)),
              e.operaio && e.stato_a && h("div.note", "🔧 " + e.operaio),
              e.appuntamento && h("div.note", "📅 " + fmtDateTime(e.appuntamento)),
              e.nota && h("div.note", e.nota))))))));
  }

  function labelPassaggio(da, a) {
    return { assegnata: da === "aperta" ? "Assegna operaio" : "Torna ad assegnata", sopralluogo: "Fissa sopralluogo", preventivo: "In attesa di preventivo",
      programmata: "Programma intervento", in_lavorazione: "Lavori iniziati", da_ritornare: "Serve un ritorno", completata: "Lavoro eseguito",
      fatturata: "Segna fatturata", pagata: "Segna pagata", annullata: "Annulla", aperta: da === "annullata" ? "Riapri" : "Togli assegnazione" }[a] || STATI[a].nome;
  }

  function passaggio(s, a, refs, done) {
    const r = meta.richiede, fields = [];
    if (r.operaio.includes(a)) fields.push({ name: "operaio_id", label: "Operaio", type: "select", required: true, options: operaioOptions(refs.operai, s.operaio_id, "— scegli —") });
    if (r.data.includes(a)) fields.push({ name: "appuntamento", label: a === "sopralluogo" ? "Data e ora del sopralluogo" : a === "da_ritornare" ? "Data e ora del ritorno" : "Data e ora dell'intervento", type: "datetime", required: true });
    if (a === "preventivo") fields.push({ name: "preventivo", label: "Importo del preventivo (€)", type: "money" });
    if (r.esito.includes(a) || a === "da_ritornare") fields.push({ name: "esito", label: a === "completata" ? "Esito del lavoro" : "Esito finora", type: "textarea", required: a === "completata", full: true, placeholder: "Cosa è stato fatto, materiali, garanzia…" });
    fields.push({ name: "nota", label: "Nota", type: "textarea", rows: 2, full: true });
    const values = { operaio_id: s.operaio_id ?? "", esito: s.esito, preventivo: s.preventivo ?? "" };
    if (a === "fatturata" && !s.fatture.length) return caricaFattura({ segnalazione_id: s.id, operaio_id: s.operaio_id, condominio_id: s.condominio_id }, done,
      "Carica la fattura: l'intervento passerà a «Chiusa fatturata».");
    formModal({ title: labelPassaggio(s.stato, a), subtitle: `${STATI[s.stato].nome} → ${STATI[a].nome}`, fields, values, label: "Conferma",
      submit: async (v) => {
        const body = { stato: a, nota: v.nota };
        for (const k of ["operaio_id", "appuntamento", "esito", "preventivo"]) if (k in v) body[k] = v[k];
        await POST(`/api/segnalazioni/${s.id}/stato`, body); toast(STATI[a].nome); done();
      } });
  }

  function modificaSegnalazione(s, refs, done) {
    formModal({ title: "Modifica segnalazione", subtitle: `Intervento ${numero(s)}. Lo stato si cambia con i pulsanti di avanzamento.`,
      fields: segnalazioneFields(refs, s), values: s,
      submit: async (v) => { await PUT(`/api/segnalazioni/${s.id}`, v); toast("Salvato"); done(); } });
  }

  function nota(s, done) {
    formModal({ title: "Aggiungi una nota", subtitle: "Una telefonata, un aggiornamento dell'operaio, un accordo con i condomini.",
      fields: [{ name: "nota", label: "Nota", type: "textarea", required: true, full: true }],
      submit: async (v) => { await POST(`/api/segnalazioni/${s.id}/note`, v); done(); } });
  }

  // ---------- Condomini ----------
  const condominioFields = [
    { name: "nome", label: "Nome", required: true, placeholder: "Condominio Via Roma 12" },
    { name: "codice_fiscale", label: "Codice fiscale" },
    { name: "indirizzo", label: "Indirizzo" }, { name: "comune", label: "Comune" },
    { name: "referente", label: "Referente / consigliere" }, { name: "telefono_referente", label: "Telefono del referente", type: "tel" },
    { name: "note", label: "Note", type: "textarea", full: true, placeholder: "Accesso al locale contatori, chiavi, orari…" },
    { name: "archiviato", label: "Archiviato (non più gestito)", type: "checkbox", full: true }];

  async function viewCondomini() {
    const list = await GET("/api/condomini");
    const edit = (c) => formModal({ title: c ? "Modifica condominio" : "Nuovo condominio", fields: condominioFields, values: c || {},
      submit: async (v) => { c ? await PUT(`/api/condomini/${c.id}`, v) : await POST("/api/condomini", v); toast("Salvato"); viewCondomini(); } });
    clear(main, head("Anagrafica", "Condomini", "I condomini che gestisci.", h("button.btn.btn-primary", { onclick: () => edit() }, "+ Nuovo condominio")),
      h("div.card", list.length ? h("div.list", list.map((c) => h("div.item",
        h("div", h("div.t", c.nome, c.archiviato && h("span.chip.plain", "Archiviato")),
          h("div.s", (c.indirizzo || c.comune) && h("span", [c.indirizzo, c.comune].filter(Boolean).join(", ")),
            c.referente && h("span", "Referente: " + c.referente), h("span", `${c.aperte} in corso · ${c.totale} totali`)),
          c.telefono_referente && h("div.s", contactButtons(c.telefono_referente))),
        h("div.r", h("a.btn.btn-sm", { href: `#/segnalazioni?condominio=${c.id}` }, "Segnalazioni"),
          h("button.btn.btn-sm", { onclick: () => nuovaSegnalazione({ condominio_id: c.id }) }, "+ Segnala"),
          h("button.btn.btn-sm", { onclick: () => edit(c) }, "Modifica"),
          h("button.btn.btn-sm.btn-danger", { onclick: async () => {
            if (!await confirmDialog("Eliminare il condominio?", c.nome)) return;
            try { await DEL(`/api/condomini/${c.id}`); toast("Eliminato"); viewCondomini(); } catch (e) { toast(e.message, true); }
          } }, "Elimina")))))
        : emptyState("Nessun condominio", "Inizia registrando i condomini che amministri.", h("button.btn.btn-primary", { onclick: () => edit() }, "+ Nuovo condominio"))));
  }

  // ---------- Operai ----------
  async function viewOperai() {
    const list = await GET("/api/operai");
    const fields = [
      { name: "nome", label: "Nome", required: true, placeholder: "Mario Rossi" },
      { name: "mestiere", label: "Mestiere", type: "select", options: [["", "—"], ...meta.mestieri.map((m) => [m, m])] },
      { name: "ditta", label: "Ditta" }, { name: "partita_iva", label: "Partita IVA" },
      { name: "telefono", label: "Telefono", type: "tel", placeholder: "333 1234567" }, { name: "telefono2", label: "Altro telefono", type: "tel" },
      { name: "email", label: "Email", type: "email", full: true },
      { name: "note", label: "Note", type: "textarea", full: true, placeholder: "Orari, reperibilità, tariffe…" },
      { name: "archiviato", label: "Archiviato (non più in rubrica)", type: "checkbox", full: true }];
    const edit = (o) => formModal({ title: o ? "Modifica operaio" : "Nuovo operaio", fields, values: o || {},
      submit: async (v) => { o ? await PUT(`/api/operai/${o.id}`, v) : await POST("/api/operai", v); toast("Salvato"); viewOperai(); } });
    const byMestiere = {};
    list.forEach((o) => (byMestiere[o.archiviato ? "Archiviati" : o.mestiere || "Altro"] ||= []).push(o));
    clear(main, head("Rubrica", "Operai", "Idraulici, elettricisti, muratori… con i loro numeri, da assegnare alle segnalazioni.",
      h("button.btn.btn-primary", { onclick: () => edit() }, "+ Nuovo operaio")),
    list.length ? Object.entries(byMestiere).map(([m, ops]) => h("div.card", h("div.card-head", h("h3", m), h("span.muted.small", ops.length)),
      h("div.list", ops.map((o) => h("div.item",
        h("div", h("div.t", o.nome, o.in_corso ? h("span.chip.amber.plain", `${o.in_corso} in corso`) : null),
          h("div.s", o.ditta && h("span", o.ditta), o.email && h("a", { href: "mailto:" + o.email }, o.email), o.note && h("span", o.note.slice(0, 80))),
          h("div.s", contactButtons(o.telefono), contactButtons(o.telefono2))),
        h("div.r", h("a.btn.btn-sm", { href: `#/segnalazioni?operaio=${o.id}` }, "Interventi"),
          h("button.btn.btn-sm", { onclick: () => edit(o) }, "Modifica"),
          h("button.btn.btn-sm.btn-danger", { onclick: async () => {
            if (!await confirmDialog("Eliminare l'operaio?", `${o.nome}: le segnalazioni assegnate resteranno senza operaio. Per tenerne traccia puoi archiviarlo.`)) return;
            await DEL(`/api/operai/${o.id}`); toast("Eliminato"); viewOperai();
          } }, "Elimina")))))))
      : h("div.card", emptyState("Rubrica vuota", "Aggiungi gli operai con cui lavori.", h("button.btn.btn-primary", { onclick: () => edit() }, "+ Nuovo operaio"))));
  }

  // ---------- Manutenzioni periodiche ----------
  async function viewManutenzioni() {
    const [list, refs] = await Promise.all([GET("/api/routine"), loadRefs()]);
    const unitaLabel = { giorni: "giorni", settimane: "settimane", mesi: "mesi", anni: "anni" };
    const cadenza = (r) => r.ogni === 1 ? { giorni: "Ogni giorno", settimane: "Ogni settimana", mesi: "Ogni mese", anni: "Ogni anno" }[r.unita] : `Ogni ${r.ogni} ${unitaLabel[r.unita]}`;
    const fields = (r = {}) => [
      { name: "condominio_id", label: "Condominio", type: "select", required: true, options: [["", "— scegli —"], ...condominioOptions(refs.condomini, r.condominio_id)] },
      { name: "titolo", label: "Cosa fare", required: true, placeholder: "Controllo filtro dell'acqua" },
      { name: "ogni", label: "Ogni", type: "number", min: 1, required: true, value: 1 },
      { name: "unita", label: "Unità", type: "select", options: meta.unita.map((u) => [u, unitaLabel[u]]), value: "mesi" },
      { name: "inizio", label: "Prima scadenza", type: "date", required: true, value: new Date().toISOString().slice(0, 10) },
      { name: "categoria", label: "Categoria", type: "select", options: [["", "—"], ...meta.categorie.map((c) => [c, c])] },
      { name: "operaio_id", label: "Operaio", type: "select", options: operaioOptions(refs.operai, r.operaio_id), full: true },
      { name: "descrizione", label: "Istruzioni", type: "textarea", full: true },
      { name: "attiva", label: "Attiva", type: "checkbox", value: true, full: true }];
    const edit = (r) => {
      if (!refs.condomini.length) { toast("Prima registra almeno un condominio", true); return; }
      formModal({ title: r ? "Modifica manutenzione" : "Nuova manutenzione periodica",
        subtitle: "Qualche giorno prima di ogni scadenza viene creata da sola una segnalazione (assegnata, se c'è l'operaio).",
        fields: fields(r), values: r || {},
        submit: async (v) => { r ? await PUT(`/api/routine/${r.id}`, v) : await POST("/api/routine", v); toast("Salvato"); viewManutenzioni(); } });
    };
    clear(main, head("Routine", "Manutenzioni periodiche", "Controlli e manutenzioni ricorrenti: es. una volta al mese il filtro dell'acqua.",
      h("button.btn.btn-primary", { onclick: () => edit() }, "+ Nuova manutenzione")),
    h("div.card", list.length ? h("div.list", list.map((r) => h("div.item",
      h("div", h("div.t", r.titolo, !r.attiva && h("span.chip.plain", "Sospesa")),
        h("div.s", h("span", "🏢 " + r.condominio), h("span", "↻ " + cadenza(r)), r.operaio && h("span", "🔧 " + r.operaio),
          h("span", `${r.generate} segnalazioni create`), r.ultima && h("span", "Ultima: " + fmtDate(r.ultima)))),
      h("div.r", r.attiva && h("span.chip.violet.plain", "Prossima " + fmtDate(r.prossima)),
        h("a.btn.btn-sm", { href: `#/segnalazioni?routine=${r.id}` }, "Storico"),
        h("button.btn.btn-sm", { title: "Crea subito la segnalazione della prossima scadenza", onclick: async () => {
          const x = await POST(`/api/routine/${r.id}/genera`); toast("Segnalazione creata"); location.hash = `#/segnalazioni/${x.segnalazione_id}`;
        } }, "Crea ora"),
        h("button.btn.btn-sm", { onclick: () => edit(r) }, "Modifica"),
        h("button.btn.btn-sm.btn-danger", { onclick: async () => {
          if (!await confirmDialog("Eliminare la manutenzione?", "Le segnalazioni già create restano.")) return;
          await DEL(`/api/routine/${r.id}`); toast("Eliminata"); viewManutenzioni();
        } }, "Elimina")))))
      : emptyState("Nessuna manutenzione periodica", "Programma i controlli ricorrenti: le segnalazioni si creeranno da sole.",
        h("button.btn.btn-primary", { onclick: () => edit() }, "+ Nuova manutenzione"))));
  }

  // ---------- Fatture ----------
  function fatturaItem(f, done, compact) {
    return h("div.item",
      h("div", h("div.t", f.numero ? `Fattura ${f.numero}` : "Fattura", f.data && h("span.muted.small", "del " + fmtDate(f.data)),
        h("span.chip", { class: f.stato === "pagata" ? "teal" : "amber" }, f.stato === "pagata" ? "Pagata" + (f.pagata_il ? " il " + fmtDate(f.pagata_il) : "") : "Da pagare")),
        h("div.s", f.importo != null && h("b", euro(f.importo)), (f.operaio || f.fornitore) && h("span", "🔧 " + (f.fornitore || f.operaio)),
          !compact && f.condominio && h("span", "🏢 " + f.condominio),
          !compact && f.segnalazione_id && h("a", { href: `#/segnalazioni/${f.segnalazione_id}` }, `Intervento ${f.s_numero}/${f.s_anno}`),
          f.file_nome && h("span", `📎 ${f.file_nome} (${bytes(f.file_dim)})`), f.note && h("span", f.note.slice(0, 80)))),
      h("div.r",
        f.file_nome && h("a.btn.btn-sm", { href: `/api/fatture/${f.id}/file?vedi=1`, target: "_blank", rel: "noopener" }, "Apri"),
        f.stato === "da_pagare" && h("button.btn.btn-sm.btn-primary", { onclick: async () => {
          await PUT(`/api/fatture/${f.id}`, { ...f, stato: "pagata", pagata_il: "" }); toast("Segnata come pagata"); done();
        } }, "Segna pagata"),
        h("button.btn.btn-sm", { onclick: () => modificaFattura(f, done) }, "Modifica"),
        h("button.btn.btn-sm.btn-danger", { onclick: async () => {
          if (!await confirmDialog("Eliminare la fattura?", "Anche il file caricato verrà cancellato.")) return;
          await DEL(`/api/fatture/${f.id}`); toast("Eliminata"); done();
        } }, "Elimina")));
  }

  async function fatturaFields(withFile, preset = {}) {
    const [refs, segn] = await Promise.all([loadRefs(), GET("/api/segnalazioni")]);
    const segOpts = [["", "— nessuno —"], ...segn.filter((s) => !["pagata", "annullata"].includes(s.stato) || s.id === preset.segnalazione_id)
      .map((s) => [s.id, `${numero(s)} · ${s.titolo} (${s.condominio})`])];
    return [
      withFile && { name: "file", label: "File della fattura", type: "file", accept: ".pdf,.jpg,.jpeg,.png,.webp,.heic,.xml,.p7m", full: true, hint: "PDF, foto o fattura elettronica (XML/P7M), massimo 15 MB." },
      { name: "numero", label: "Numero" }, { name: "data", label: "Data", type: "date" },
      { name: "importo", label: "Importo totale (€)", type: "money", placeholder: "0,00" },
      { name: "stato", label: "Stato", type: "select", options: [["da_pagare", "Da pagare"], ["pagata", "Pagata"]] },
      { name: "segnalazione_id", label: "Intervento", type: "select", options: segOpts, full: true },
      { name: "operaio_id", label: "Operaio", type: "select", options: operaioOptions(refs.operai, preset.operaio_id) },
      { name: "fornitore", label: "Altro fornitore", placeholder: "Se non è in rubrica" },
      { name: "condominio_id", label: "Condominio", type: "select", options: [["", "— dall'intervento —"], ...condominioOptions(refs.condomini, preset.condominio_id)], full: true },
      { name: "note", label: "Note", type: "textarea", rows: 2, full: true }].filter(Boolean);
  }

  async function caricaFattura(preset = {}, done = viewFatture, subtitle) {
    const fields = await fatturaFields(true, preset);
    formModal({ title: "Carica fattura", subtitle: subtitle || "Registra una fattura ricevuta da un operaio o da una ditta.", fields, values: preset, label: "Carica",
      submit: async (v) => {
        const fd = new FormData();
        for (const [k, val] of Object.entries(v)) if (val != null && val !== "") fd.append(k, val);
        await api("POST", "/api/fatture", fd); toast("Fattura caricata"); done();
      } });
  }

  async function modificaFattura(f, done) {
    const fields = await fatturaFields(false, f);
    formModal({ title: "Modifica fattura", fields, values: f,
      submit: async (v) => { await PUT(`/api/fatture/${f.id}`, v); toast("Salvato"); done(); } });
  }

  async function viewFatture() {
    const [refs, list] = [await loadRefs(), h("div.list")];
    const state = { stato: "", condominio: "", operaio: "" };
    const total = h("span.muted.small");
    const sel = (key, opts) => { const s = h("select", { onchange: () => { state[key] = s.value; load(); } }, opts.map(([v, l]) => h("option", { value: String(v) }, l))); return s; };
    async function load() {
      const rows = await GET("/api/fatture?" + new URLSearchParams(Object.entries(state).filter(([, v]) => v)));
      const tot = rows.reduce((t, f) => t + Number(f.importo || 0), 0), dp = rows.filter((f) => f.stato === "da_pagare").reduce((t, f) => t + Number(f.importo || 0), 0);
      total.textContent = rows.length ? `${rows.length} fatture · totale ${euro(tot)} · da pagare ${euro(dp)}` : "";
      clear(list, rows.length ? rows.map((f) => fatturaItem(f, load)) : emptyState("Nessuna fattura", "Carica le fatture che ti inviano gli operai."));
    }
    clear(main, head("Contabilità", "Fatture", "Le fatture ricevute, collegate agli interventi.",
      h("button.btn.btn-primary", { onclick: () => caricaFattura({}, load) }, "+ Carica fattura")),
    h("div.card", h("div.filters",
      sel("stato", [["", "Tutte"], ["da_pagare", "Da pagare"], ["pagata", "Pagate"]]),
      sel("condominio", [["", "Tutti i condomini"], ...refs.condomini.map((c) => [c.id, c.nome])]),
      sel("operaio", [["", "Tutti gli operai"], ...refs.operai.map((o) => [o.id, operaioLabel(o)])]), total), list));
    await load();
  }

  // ---------- Account ----------
  async function viewAccount() {
    const form = GI.buildForm([
      { name: "attuale", label: "Password attuale", type: "password", required: true, autocomplete: "current-password" },
      { name: "nuova", label: "Nuova password", type: "password", required: true, autocomplete: "new-password", hint: "Almeno 10 caratteri." },
      { name: "ripeti", label: "Ripeti la nuova password", type: "password", required: true, autocomplete: "new-password" }]);
    const btn = h("button.btn.btn-primary", { onclick: async () => {
      try {
        const v = form.values();
        if (v.nuova !== v.ripeti) throw new Error("Le due password non coincidono");
        btn.disabled = true;
        await POST("/api/password", { attuale: v.attuale, nuova: v.nuova });
        toast("Password aggiornata: gli altri dispositivi sono stati disconnessi"); viewAccount();
      } catch (e) { showFormError(form.el, e.message); } finally { btn.disabled = false; }
    } }, "Cambia password");
    clear(main, head("Account", me.nome, [me.studio, me.email].filter(Boolean).join(" · ") || null),
      h("div.grid.grid-2",
        h("div.card", h("div.card-head", h("h3", "Accesso")), h("div.kv", h("div", h("small", "Nome utente"), h("b.mono", me.username))),
          h("div.hr"), h("p.muted.small", "Per cambiare nome, email o telefono chiedi all'amministratore del sistema."),
          h("div", { class: "row" }, h("br"), h("button.btn", { onclick: logout }, "Esci"))),
        h("div.card", h("div.card-head", h("h3", "Cambia password")), form.el, h("div", { class: "row" }, h("br"), btn))));
  }

  start();
})();
