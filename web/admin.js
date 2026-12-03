// Menu a sinistra comune a tutte le pagine, con lo stato dei canali in fondo.
// La pagina corrente è <body data-page="...">; mai innerHTML con dati del server.
(function () {
  const PAGES = [
    { id: 'home', href: './', label: 'Home',
      icon: 'M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z' },
    { id: 'conversazioni', href: 'conversazioni', label: 'Conversazioni',
      icon: 'M4 5h16v11H8l-4 4zM8 9h8M8 12h5' },
    { id: 'condomini', href: 'condomini', label: 'Per condomino',
      icon: 'M4 21V6l8-3 8 3v15M2 21h20M9 9h1M14 9h1M9 13h1M14 13h1M10 21v-4h4v4' },
    { id: 'sessioni', href: 'sessioni', label: 'Dettaglio sessioni',
      icon: 'M4 6h16M4 12h16M4 18h10M18 16l2 2-2 2' },
    { id: 'documenti', href: 'documenti', label: 'Documenti',
      icon: 'M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6' },
    { id: 'configurazione', href: 'configurazione', label: 'Impostazioni',
      icon: 'M4 7h10M18 7h2M4 17h2M10 17h10M14 4v6M8 14v6' },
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
  const exit = document.createElement('a');
  exit.href = 'login';
  const exitLabel = document.createElement('span');
  exitLabel.textContent = 'Esci';
  exit.append(icon('M15 4h4v16h-4M10 8l-4 4 4 4M6 12h9'), exitLabel);
  exit.addEventListener('click', async (e) => {
    e.preventDefault();
    try { await fetch('api/logout', { method: 'POST' }); } finally { location.href = 'login'; }
  });
  nav.append(exit);
  side.replaceChildren(brand, nav, status);

  // Sessione scaduta: qualunque pagina torna all'accesso
  const plainFetch = window.fetch;
  window.fetch = async (...args) => {
    const res = await plainFetch(...args);
    if (res.status === 401) location.href = 'login';
    return res;
  };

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
    if (s.nome) name.textContent = s.nome;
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

// Markdown essenziale (come lo scrive il modello) reso con nodi DOM, mai con innerHTML: il testo
// arriva dai condomini e dal modello. Uso: node.append(renderMarkdown(testo)); per una riga
// d'anteprima senza simboli: plainMarkdown(testo).
(function () {
  const INLINE = new RegExp([
    /`([^`\n]+)`/,                                                    // 1 codice
    /\*\*(?!\s)([^\n]+?)\*\*|__(?!\s)([^\n]+?)__/,                    // 2-3 grassetto
    /~~(?!\s)([^~\n]+?)~~/,                                           // 4 barrato
    /\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/,                         // 5-6 link
    /(https?:\/\/[^\s<>]*[^\s<>.,;:!?)\]'"])/,                        // 7 indirizzo
    /(?<![\w*])\*(?![\s*])([^*\n]+?)(?<!\s)\*(?![\w*])/,              // 8 corsivo (o grassetto WhatsApp)
    /(?<![\w_])_(?![\s_])([^_\n]+?)(?<!\s)_(?![\w_])/,                // 9 corsivo
  ].map((r) => r.source).join('|'), 'g');

  function link(href, text) {
    const a = document.createElement('a');
    a.href = href;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.textContent = text;
    return a;
  }

  function wrap(tag, text) {
    const node = document.createElement(tag);
    inline(text, node);
    return node;
  }

  function inline(text, parent) {
    let last = 0;
    for (const m of text.matchAll(INLINE)) {
      if (m.index > last) parent.append(text.slice(last, m.index));
      if (m[1] !== undefined) { const c = document.createElement('code'); c.textContent = m[1]; parent.append(c); }
      else if (m[2] !== undefined || m[3] !== undefined) parent.append(wrap('strong', m[2] ?? m[3]));
      else if (m[4] !== undefined) parent.append(wrap('s', m[4]));
      else if (m[5] !== undefined) parent.append(link(m[6], m[5]));
      else if (m[7] !== undefined) parent.append(link(m[7], m[7]));
      else if (m[8] !== undefined) parent.append(wrap('em', m[8]));
      else if (m[9] !== undefined) parent.append(wrap('em', m[9]));
      last = m.index + m[0].length;
    }
    if (last < text.length) parent.append(text.slice(last));
  }

  const FENCE = /^\s*```/;
  const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  const BULLET = /^(\s*)[-*+•]\s+(.*)$/;
  const NUMBER = /^(\s*)(\d{1,3})[.)]\s+(.*)$/;
  const QUOTE = /^\s*>\s?(.*)$/;
  const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
  const TABLE_ROW = /^\s*\|.*\|\s*$/;
  const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
  const cells = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());

  function blocks(lines, parent) {
    let para = null;
    const end = () => { para = null; };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      let m;
      if (FENCE.test(line)) {
        end();
        const code = [];
        for (i++; i < lines.length && !FENCE.test(lines[i]); i++) code.push(lines[i]);
        const pre = document.createElement('pre');
        pre.textContent = code.join('\n');
        parent.append(pre);
      } else if (!line.trim()) {
        end();
      } else if (RULE.test(line)) {
        end();
        parent.append(document.createElement('hr'));
      } else if ((m = HEADING.exec(line))) {
        end();
        const h = wrap('p', m[2]);
        h.className = 'h';
        parent.append(h);
      } else if (TABLE_ROW.test(line) && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1])) {
        end();
        const table = document.createElement('table');
        const head = table.insertRow();
        for (const c of cells(line)) head.append(wrap('th', c));
        for (i += 2; i < lines.length && TABLE_ROW.test(lines[i]); i++) {
          const row = table.insertRow();
          for (const c of cells(lines[i])) row.append(wrap('td', c));
        }
        i--;
        const box = document.createElement('div');
        box.className = 'table';
        box.append(table);
        parent.append(box);
      } else if (BULLET.test(line) || NUMBER.test(line)) {
        end();
        const ordered = !BULLET.test(line);
        const list = document.createElement(ordered ? 'ol' : 'ul');
        const first = NUMBER.exec(line);
        if (ordered && first[2] !== '1') list.start = Number(first[2]);
        for (; i < lines.length; i++) {
          const b = BULLET.exec(lines[i]), n = NUMBER.exec(lines[i]);
          const item = ordered ? n : b;
          if (item) {
            const li = wrap('li', ordered ? n[3] : b[2]);
            const depth = Math.min(Math.floor(item[1].replace(/\t/g, '  ').length / 2), 3);
            if (depth) li.style.marginLeft = `${depth * 1.2}em`;
            list.append(li);
          } else if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && list.lastChild) {
            list.lastChild.append(document.createElement('br'));  // continuazione dell'elemento
            inline(lines[i].trim(), list.lastChild);
          } else break;
        }
        i--;
        parent.append(list);
      } else if ((m = QUOTE.exec(line))) {
        end();
        const quoted = [];
        for (; i < lines.length && (m = QUOTE.exec(lines[i])); i++) quoted.push(m[1]);
        i--;
        const q = document.createElement('blockquote');
        blocks(quoted, q);
        parent.append(q);
      } else {
        if (para) para.append(document.createElement('br'));
        else { para = document.createElement('p'); parent.append(para); }
        inline(line.trim(), para);
      }
    }
  }

  window.renderMarkdown = function (text) {
    const frag = document.createDocumentFragment();
    blocks(String(text ?? '').replace(/\r\n?/g, '\n').split('\n'), frag);
    return frag;
  };

  // Motivo di chiusura di una conversazione (pi_harness): "inattività" o "risultato: <strumento>"
  const CLOSED_BY = {
    leggi_documento: 'documento letto', prepara_email_dati_personali: 'e-mail preparata',
    segnala_guasto: 'intervento creato', stato_segnalazioni: 'interventi controllati',
  };
  window.closeLabel = function (motivo) {
    const m = String(motivo || '');
    if (!m.startsWith('risultato: ')) return m || 'chiusa';
    const tool = m.slice(11);
    return CLOSED_BY[tool] || (tool.startsWith('portale_') ? 'dati del portale: ' + tool.slice(8).replaceAll('_', ' ') : tool);
  };

  window.plainMarkdown = function (text) {
    return String(text ?? '')
      .replace(/```[^\n]*\n?/g, '')
      .replace(/^\s{0,3}#{1,6}\s+/gm, '')
      .replace(/^\s*[-*+]\s+/gm, '• ')
      .replace(/^\s*>\s?/gm, '')
      .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '$1')
      .replace(/\*\*([^\n]+?)\*\*|__([^\n]+?)__/g, '$1$2')
      .replace(/(?<![\w*])\*(?![\s*])([^*\n]+?)\*(?![\w*])/g, '$1')
      .replace(/(?<![\w_])_(?![\s_])([^_\n]+?)_(?![\w_])/g, '$1')
      .replace(/~~([^~\n]+?)~~/g, '$1')
      .replace(/`([^`\n]+)`/g, '$1');
  };
})();
