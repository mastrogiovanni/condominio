// Pagina di accesso: amministratore (nome utente e password) oppure admin (solo password).
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const admin = document.body.dataset.mode === 'admin';
  const FORMS = {
    login: { intro: 'Entra con le credenziali ricevute.', button: 'Entra', url: 'api/login',
      fields: [['username', 'Nome utente', 'text', 'username'], ['password', 'Password', 'password', 'current-password']] },
    change: { intro: 'La password ricevuta è provvisoria: scegline una tua, di almeno 10 caratteri.', button: 'Salva ed entra', url: 'api/password',
      fields: [['vecchia', 'Password attuale', 'password', 'current-password'], ['nuova', 'Nuova password', 'password', 'new-password'],
        ['ripeti', 'Ripeti la nuova password', 'password', 'new-password']] },
    adminLogin: { intro: 'Scrivi la password dell\'admin.', button: 'Entra', url: 'api/login',
      fields: [['password', 'Password', 'password', 'current-password']] },
    adminFirst: { intro: 'Prima apertura: scegli la password dell\'admin, di almeno 10 caratteri.', button: 'Salva ed entra', url: 'api/prima-password',
      fields: [['password', 'Password', 'password', 'new-password'], ['ripeti', 'Ripeti la password', 'password', 'new-password']] },
  };
  let form;
  function show(name) {
    form = FORMS[name];
    $('intro').textContent = form.intro;
    $('go').textContent = form.button;
    $('fields').replaceChildren(...form.fields.flatMap(([id, label, type, auto]) => {
      const l = document.createElement('label');
      l.htmlFor = id;
      l.textContent = label;
      const i = document.createElement('input');
      Object.assign(i, { id, name: id, type, autocomplete: auto, required: true, maxLength: 200 });
      return [l, i];
    }));
    $('fields').querySelector('input').focus();
  }
  function error(text) { $('err').textContent = text; $('err').hidden = !text; }

  $('form').addEventListener('submit', async (e) => {
    e.preventDefault();
    error('');
    const values = Object.fromEntries(form.fields.map(([id]) => [id, $(id).value]));
    if ('ripeti' in values && values.ripeti !== (values.nuova ?? values.password)) { error('Le due password sono diverse.'); return; }
    delete values.ripeti;
    $('go').disabled = true;
    try {
      const res = await fetch(form.url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(values) });
      if (!res.ok) {
        const text = await res.text();
        try { error(JSON.parse(text).error); } catch { error(text || 'Accesso non riuscito'); }
        return;
      }
      if (!admin && form === FORMS.login) {
        // Con la password provvisoria il server rimanda qui per cambiarla
        const check = await fetch('api/status');
        if (check.status === 401) { show('change'); return; }
      }
      location.href = './';
    } catch {
      error('Il server non risponde: riprova.');
    } finally { $('go').disabled = false; }
  });

  if (!admin) show(new URLSearchParams(location.search).has('cambia') ? 'change' : 'login');
  else {
    fetch('api/accesso').then((r) => r.json()).then((a) => {
      if (a.autenticato) location.href = './';
      else show(a.prima_volta ? 'adminFirst' : 'adminLogin');
    }).catch(() => error('Il server non risponde: ricarica la pagina.'));
  }
})();
