// Comune alle pagine delle conversazioni (gestione.js) e delle sessioni (sessioni.js): nodi, date, nomi
// delle chat e Markdown. Mai innerHTML: il testo arriva dai condomini, dal portale e dal modello.
window.COMUNE = (function () {
  'use strict';
  function h(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  const add = (parent, ...children) => { parent.append(...children.filter(Boolean)); return parent; };
  function md(tag, className, text) {
    const node = h(tag, className + ' md');
    node.append(window.renderMarkdown(text));
    return node;
  }
  function search(placeholder, oninput) {
    const input = h('input', 'pg-search');
    Object.assign(input, { type: 'search', placeholder, autocomplete: 'off' });
    input.setAttribute('aria-label', placeholder);
    input.addEventListener('input', oninput);
    return input;
  }
  // Elenco a sinistra e dettaglio a destra; sul telefono uno alla volta
  function split(title, subtitle, api, back, ...tools) {
    const tot = h('div', 'tot'), list = h('div', 'pg-list'), detail = h('div', 'pg-detail');
    const root = h('div', 'pg pg-split');
    const link = h('a', 'pg-back', '← Torna all\'elenco');
    link.href = back;
    root.append(add(h('div', 'card pg-side'), add(h('div', 'pg-tools'), ...tools, tot), list),
      add(h('div', 'card pg-main'), link, detail));
    api.page.replaceChildren(api.head(title, subtitle), root);
    return { root, tot, list, detail, link, select: (on) => root.classList.toggle('has-detail', on) };
  }
  // Ripete fn finché la pagina è aperta; un errore non ferma il giro
  async function poll(alive, ms, fn) {
    while (alive()) {
      await new Promise((r) => setTimeout(r, ms));
      if (!alive()) return;
      try { await fn(); } catch { /* server non raggiungibile: si riprova */ }
    }
  }
  function chatLabel(chat) {
    if (chat.startsWith('chat-')) return chat.slice(5);
    return chat.replace(/^-+|-+$/g, '').split('-').filter(Boolean).pop() || chat; // lanciate a mano: nome cartella
  }
  function channelOf(chat) {
    const id = chatLabel(chat);
    if (id.startsWith('wa-')) return 'WhatsApp';
    if (id.startsWith('web-')) return 'Chat web';
    return /^-?\d+$/.test(id) ? 'Telegram' : '';
  }
  const path = (...parts) => parts.map(encodeURIComponent).join('/');
  function parts(sub) {
    try { return sub ? sub.split('/').map(decodeURIComponent) : []; } catch { return []; }
  }
  const fmt = (opts) => {
    const f = new Intl.DateTimeFormat('it-IT', opts);
    return (v) => { if (v == null || v === '') return ''; const d = new Date(v); return isNaN(d) ? String(v) : f.format(d); };
  };
  return { h, add, md, search, split, poll, chatLabel, channelOf, path, parts, fmt };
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
