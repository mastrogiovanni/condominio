// Menu a sinistra comune a tutte le pagine, con lo stato dei canali in fondo.
// La pagina corrente è <body data-page="...">; mai innerHTML con dati del server.
(function () {
  const PAGES = [
    { id: 'home', href: './', label: 'Home',
      icon: 'M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z' },
    { id: 'whatsapp', href: 'whatsapp', label: 'WhatsApp',
      icon: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h2v2h-2zM18 14h2v2h-2zM14 18h2v2h-2zM18 18h2v2h-2z' },
    { id: 'conversazioni', href: 'conversazioni', label: 'Conversazioni',
      icon: 'M4 5h16v11H8l-4 4zM8 9h8M8 12h5' },
    { id: 'sessioni', href: 'sessioni', label: 'Dettaglio sessioni',
      icon: 'M4 6h16M4 12h16M4 18h10M18 16l2 2-2 2' },
  ];
  const current = document.body.dataset.page;
  const side = document.getElementById('side');
  if (!side) return;
  const svgNs = 'http://www.w3.org/2000/svg';

  function icon(d) {
    const svg = document.createElementNS(svgNs, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.8');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(svgNs, 'path');
    path.setAttribute('d', d);
    svg.append(path);
    return svg;
  }

  const brand = document.createElement('a');
  brand.className = 'brand';
  brand.href = './';
  const logo = document.createElement('span');
  logo.className = 'logo';
  logo.textContent = 'C';
  const name = document.createElement('b');
  name.textContent = 'Assistente del Condominio';
  brand.append(logo, name);

  const nav = document.createElement('nav');
  nav.setAttribute('aria-label', 'Sezioni');
  for (const p of PAGES) {
    const a = document.createElement('a');
    a.href = p.href;
    if (p.id === current) a.setAttribute('aria-current', 'page');
    const label = document.createElement('span');
    label.textContent = p.label;
    a.append(icon(p.icon), label);
    nav.append(a);
  }

  const status = document.createElement('div');
  status.className = 'status';
  status.setAttribute('aria-live', 'polite');
  side.replaceChildren(brand, nav, status);

  const STATE = {
    open: ['on', 'collegato'], qr: ['warn', 'da collegare'], connecting: ['warn', 'in connessione'],
    error: ['err', 'errore'], disabled: ['', 'spento'],
  };
  function row(label, state) {
    const [cls, text] = STATE[state] || ['err', state || 'sconosciuto'];
    const r = document.createElement('div');
    r.className = 'row';
    const dot = document.createElement('span');
    dot.className = 'dot ' + cls;
    const l = document.createElement('span');
    l.textContent = label;
    const v = document.createElement('span');
    v.textContent = text;
    r.append(dot, l, v);
    return r;
  }

  // Le pagine che leggono già lo stato possono passarlo qui ed evitare una seconda richiesta
  window.adminStatus = function (s) {
    status.replaceChildren(
      row('Telegram', s.telegram && s.telegram.state),
      row('WhatsApp', s.state),
      row('Chat web', s.web && s.web.state),
      row('Database', s.database ? 'open' : 'error'),
    );
  };
  if (document.body.dataset.ownStatus === undefined) {
    const poll = async () => {
      try {
        const res = await fetch('api/status');
        if (res.ok) window.adminStatus(await res.json());
      } catch {
        status.replaceChildren(row('Interfaccia', 'error'));
      }
      setTimeout(poll, 5000);
    };
    poll();
  }
})();
