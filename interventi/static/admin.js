// Amministrazione: registra gli amministratori di condominio (AC) e ne gestisce le credenziali.
"use strict";
(() => {
  const { GET, POST, PUT, DEL, h, clear, fmtDateTime, toast, modal, formModal, confirmDialog, emptyState, contactButtons } = GI;
  const root = document.getElementById("root");
  let info = {};

  window.onUnauthorized = () => showLogin();

  async function start() {
    try { info = await GET("/api/sessione"); }
    catch (e) { clear(root, h("div.loading", e.message)); return; }
    if (info.richiede_login && !info.autenticato) showLogin(); else showApp();
  }

  function logo() {
    return h("a.logo", { href: "/" }, h("img", { src: "/static/logo.svg", alt: "" }),
      h("span", "Gestione interventi", h("small", "Amministrazione")));
  }

  function showLogin() {
    const pw = h("input", { type: "password", autocomplete: "current-password", placeholder: "Password di amministrazione" });
    const err = h("div.form-err", { hidden: true });
    const btn = h("button.btn.btn-primary", { type: "submit" }, "Entra →");
    const form = h("form.login-card", {
      onsubmit: async (e) => {
        e.preventDefault(); btn.disabled = true; err.hidden = true;
        try { await POST("/api/login", { password: pw.value }); info.autenticato = true; showApp(); }
        catch (x) { err.textContent = x.message; err.hidden = false; }
        finally { btn.disabled = false; }
      } }, err, h("label.fl", "Password"), pw, btn);
    clear(root, h("div.login", h("div.aurora", h("span"), h("span"), h("span")), h("div.grid-bg"),
      h("div.login-box", logo(), h("h1", "Area ", h("em", "amministrazione")),
        h("p", "Registra gli amministratori di condominio e assegna le loro credenziali."), form)));
    pw.focus();
  }

  function showApp() {
    const main = h("main");
    const foot = h("div.side-foot",
      h("b", "Area riservata"), "Raggiungibile solo da questo computer.",
      info.richiede_login && h("div.row", h("button.btn.btn-ghost.btn-sm", { onclick: logout }, "Esci")));
    clear(root, h("div.app",
      h("aside.side", h("div.top", logo(), info.richiede_login && h("button.btn.btn-ghost.btn-sm.menu-out", { onclick: logout }, "Esci")),
        h("nav.nav", h("a.on", { href: "#" }, h("span.ic", "👤"), "Amministratori")), foot),
      main));
    renderList(main);
  }

  async function logout() { try { await POST("/api/logout"); } catch { } location.reload(); }

  async function renderList(main) {
    const list = h("div.list", h("div.loading", "Caricamento…"));
    clear(main,
      h("div.page-head",
        h("div", h("div.eyebrow", "Amministrazione"), h("h1", "Amministratori di condominio"),
          h("p", "Ogni amministratore accede alla propria dashboard con nome utente e password, e vede solo i propri condomini, operai e interventi.",
            info.url_ac ? [" Indirizzo della dashboard: ", h("b.mono", info.url_ac)] : null)),
        h("div.actions", h("button.btn.btn-primary", { onclick: () => editAc(null, main) }, "+ Nuovo amministratore"))),
      h("div.card", list));
    let acs;
    try { acs = await GET("/api/amministratori"); }
    catch (e) { clear(list, emptyState("Errore", e.message)); return; }
    if (!acs.length) {
      clear(list, emptyState("Nessun amministratore registrato", "Registra il primo amministratore: riceverai una password provvisoria da comunicargli.",
        h("button.btn.btn-primary", { onclick: () => editAc(null, main) }, "+ Nuovo amministratore")));
      return;
    }
    clear(list, acs.map((a) => h("div.item",
      h("div",
        h("div.t", a.nome, a.studio && h("span.muted.small", "· " + a.studio),
          a.attivo ? null : h("span.chip.coral", "Disattivato"),
          a.cambia_password && a.attivo ? h("span.chip.amber", "Password provvisoria") : null),
        h("div.s", h("span.mono", "@" + a.username), a.email && h("span", a.email),
          h("span", `${a.condomini} condomini · ${a.operai} operai · ${a.segnalazioni} segnalazioni (${a.aperte} aperte)`),
          h("span", a.ultimo_accesso ? "Ultimo accesso " + fmtDateTime(a.ultimo_accesso) : "Mai entrato")),
        a.telefono && h("div.s", contactButtons(a.telefono))),
      h("div.r",
        h("button.btn.btn-sm", { onclick: () => editAc(a, main) }, "Modifica"),
        h("button.btn.btn-sm", { onclick: () => resetPassword(a) }, "Nuova password"),
        h("button.btn.btn-sm", { onclick: () => toggle(a, main) }, a.attivo ? "Disattiva" : "Riattiva"),
        h("button.btn.btn-sm.btn-danger", { onclick: () => remove(a, main) }, "Elimina")))));
  }

  const anagrafica = [
    { name: "nome", label: "Nome e cognome", required: true },
    { name: "studio", label: "Studio" },
    { name: "email", label: "Email", type: "email" },
    { name: "telefono", label: "Telefono", type: "tel" },
  ];

  function editAc(a, main) {
    const fields = a ? anagrafica : [...anagrafica,
      { type: "section", label: "Credenziali" },
      { name: "username", label: "Nome utente", required: true, hint: "Minuscole, cifre, punto, trattino. Es. mario.rossi" },
      { name: "password", label: "Password", type: "text", hint: "Lascia vuoto per generarne una. Al primo accesso dovrà cambiarla." }];
    formModal({
      title: a ? "Modifica amministratore" : "Nuovo amministratore",
      subtitle: a ? "@" + a.username : "Registra un amministratore di condominio e assegnagli le credenziali.",
      fields, values: a || {}, label: a ? "Salva" : "Registra",
      submit: async (v) => {
        if (a) { await PUT(`/api/amministratori/${a.id}`, v); toast("Salvato"); }
        else {
          const r = await POST("/api/amministratori", v);
          showCredentials("Amministratore registrato", r.username, r.password);
        }
        renderList(main);
      },
    });
  }

  function showCredentials(title, username, password) {
    const text = `Dashboard interventi${info.url_ac ? ": " + info.url_ac : ""}\nNome utente: ${username}\nPassword provvisoria: ${password}`;
    modal({ title, subtitle: "Comunica queste credenziali all'amministratore: la password non sarà più visibile.",
      body: h("div", h("label.fl", "Nome utente"), h("div.secret", username), h("br"),
        h("label.fl", "Password provvisoria"), h("div.secret", password),
        h("p.hint", "Al primo accesso gli verrà chiesto di scegliere una nuova password.")),
      actions: [
        { label: "Copia", class: "btn", run: async () => { await navigator.clipboard.writeText(text); toast("Copiato"); return false; } },
        { label: "Fatto", class: "btn-primary" }] });
  }

  function resetPassword(a) {
    formModal({ title: "Nuova password", subtitle: `Per @${a.username}. Le sessioni aperte verranno chiuse.`,
      fields: [{ name: "password", label: "Password", hint: "Lascia vuoto per generarne una." }], label: "Reimposta",
      submit: async (v) => { const r = await POST(`/api/amministratori/${a.id}/password`, v); showCredentials("Password reimpostata", a.username, r.password); } });
  }

  async function toggle(a, main) {
    if (a.attivo && !await confirmDialog("Disattivare l'amministratore?", `${a.nome} non potrà più accedere finché non lo riattivi. I suoi dati restano.`, "Disattiva")) return;
    try { await PUT(`/api/amministratori/${a.id}`, { ...a, attivo: !a.attivo }); toast(a.attivo ? "Disattivato" : "Riattivato"); renderList(main); }
    catch (e) { toast(e.message, true); }
  }

  function remove(a, main) {
    formModal({ title: "Eliminare l'amministratore?",
      subtitle: `Verranno cancellati per sempre anche i suoi condomini, operai, segnalazioni e fatture (${a.segnalazioni} segnalazioni). Per confermare scrivi il nome utente: ${a.username}`,
      fields: [{ name: "conferma", label: "Nome utente", required: true }], label: "Elimina definitivamente",
      submit: async (v) => { await DEL(`/api/amministratori/${a.id}?conferma=${encodeURIComponent(v.conferma)}`); toast("Eliminato"); renderList(main); } });
  }

  start();
})();
