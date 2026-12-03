// Pagina dell'admin "Dettaglio sessioni": ogni passaggio di Pi per un amministratore scelto (strumenti,
// ragionamento, errori, token, costi). Solo lettura. Mai innerHTML: nelle sessioni c'è testo di estranei.
(function () {
  'use strict';
  const { h, add, md, search, split, poll, chatLabel, path, parts, fmt } = window.COMUNE;
  const fmtDate = fmt({ dateStyle: 'short', timeStyle: 'medium' }), fmtTime = fmt({ timeStyle: 'medium' });
  const intFmt = new Intl.NumberFormat('it-IT');
  const fmtInt = (n) => intFmt.format(n || 0);
  function fmtCost(c) {
    c = c || 0;
    if (c === 0) return '$0';
    return '$' + c.toFixed(c < 0.01 ? 6 : 4);
  }
  function fmtDur(ms) {
    if (ms == null || !isFinite(ms) || ms < 0) return '';
    if (ms < 1000) return `${Math.round(ms)} ms`;
    if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
    return `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s`;
  }
  const tsMs = (e) => typeof e.timestamp === 'string' ? Date.parse(e.timestamp) : e.timestamp;
  const pretty = (v) => typeof v === 'string' ? v : JSON.stringify(v, null, 2);

  function sessioni(api, alive, sub) {
    let users = null, sessions = [], lastList = null, user = '', selected = null, lastDetail = null, detailKey = null;
    const openState = new Map(); // <details> aperti o chiusi a mano: sopravvive agli aggiornamenti
    let showThinking = true;
    const who = h('select', 'form-control');
    who.setAttribute('aria-label', 'Amministratore');
    who.addEventListener('change', () => { location.hash = '#sessioni' + (who.value && '/' + who.value); });
    const q = search('Filtra per chat, modello o testo…', () => renderList());
    const v = split('Dettaglio sessioni', 'Passaggi interni, token e costi delle conversazioni di un amministratore.', api, '#sessioni', who, q);
    const base = () => `api/amministratori/${encodeURIComponent(user)}/sessioni`;
    const keyOf = () => selected && path(user, selected.chat, selected.file);

    function renderUsers() {
      const first = h('option', '', users ? 'Scegli l\'amministratore…' : 'Caricamento…');
      first.value = '';
      who.replaceChildren(first, ...(users || []).map((u) => {
        const o = h('option', '', `${u.nome} (${u.username})${u.attivo ? '' : ' · disattivato'}`);
        o.value = String(u.id);
        return o;
      }));
      who.value = user;
    }
    function renderList() {
      q.hidden = !user;
      if (!user) {
        v.tot.textContent = '';
        v.list.replaceChildren(h('div', 'pg-empty', 'Scegli un amministratore per vedere le sue sessioni.'));
        return;
      }
      const f = q.value.trim().toLowerCase();
      const shown = sessions.filter((s) => !f || [s.chat, s.file, s.first_request, ...s.models].join(' ').toLowerCase().includes(f));
      v.tot.textContent = lastList === null ? 'Caricamento…' : `${shown.length} sessioni · costo totale ${fmtCost(shown.reduce((n, s) => n + s.cost, 0))}`;
      v.list.replaceChildren(...shown.map((s) => {
        const a = h('a', 'pg-item');
        a.href = '#sessioni/' + path(user, s.chat, s.file);
        if (selected && s.chat === selected.chat && s.file === selected.file) a.setAttribute('aria-current', 'true');
        const errors = s.errors + s.tool_errors;
        a.append(add(h('div', 'row'), h('span', 'name', 'Chat ' + chatLabel(s.chat)),
          errors && h('span', 'pg-chip err', `${errors} ${errors === 1 ? 'errore' : 'errori'}`), h('span', 'cost', fmtCost(s.cost))),
        h('div', 'snip', plainMarkdown(s.first_request) || '(nessuna richiesta)'),
        h('div', 'sub', `${fmtDate(s.updated)} · ${s.user_messages} richieste · ${s.tool_calls} strumenti · ${s.models.join(', ') || '—'}` +
          (s.chiusura ? ` · chiusa (${closeLabel(s.chiusura.motivo)})` : '')));
        return a;
      }));
      if (!shown.length && lastList !== null) v.list.append(h('div', 'pg-empty', sessions.length ? 'Nessuna corrispondenza.' : 'Nessuna sessione salvata.'));
    }
    async function refreshList() {
      if (!user) return;
      const of = user, data = await api.request('GET', base()), body = JSON.stringify(data);
      if (!alive() || of !== user || body === lastList) return;
      lastList = body;
      sessions = data;
      renderList();
    }
    const failed = (e) => { if (alive()) v.list.replaceChildren(h('div', 'pg-empty', e.message)); };

    function identityLine(identity) {
      const text = !identity ? 'Condomino non identificato' : identity.invalid ? 'File di identità non leggibile'
        : identity.soggetto ? [identity.soggetto, identity.condominio, identity.data && 'dal ' + fmtDate(identity.data)].filter(Boolean).join(' · ')
          : `Identità non ancora verificata · ${identity.tentativi || 0} tentativi`;
      return add(h('div', 'pg-ident'), h('span', 'sub', text));
    }
    function detailsBox(id, className, summaryNodes, bodyNodes, defaultOpen) {
      const d = h('details', className);
      d.open = openState.has(id) ? openState.get(id) : defaultOpen;
      d.addEventListener('toggle', () => openState.set(id, d.open));
      const s = add(h('summary'), ...summaryNodes);
      const inner = add(h('div', 'inner'), ...bodyNodes);
      d.append(s, inner);
      return d;
    }

    function contentText(content) {
      if (typeof content === 'string') return content;
      return (content || []).filter((c) => c.type === 'text').map((c) => c.text).join('\n');
    }

    function renderToolOutput(result) {
      if (!result) return [h('div', 'sys', 'Nessun risultato registrato (strumento interrotto o in esecuzione).')];
      const msg = result.message;
      const nodes = [];
      for (const c of (Array.isArray(msg.content) ? msg.content : [{ type: 'text', text: String(msg.content ?? '') }])) {
        if (c.type === 'text') nodes.push(h('pre', msg.isError ? 'err' : '', c.text));
        else if (c.type === 'image' && c.data) {
          const img = h('img', 'tool-img');
          img.src = `data:${c.mimeType || 'image/png'};base64,${c.data}`;
          nodes.push(img);
        } else nodes.push(h('pre', '', pretty(c)));
      }
      if (msg.details && Object.keys(msg.details).length) {
        nodes.push(h('p', 'label', 'Dettagli'), h('pre', '', pretty(msg.details)));
      }
      return nodes;
    }

    function renderToolCall(call, result) {
      const status = !result ? h('span', 'pg-chip warn', 'senza risposta')
        : result.message.isError ? h('span', 'pg-chip err', 'errore') : h('span', 'pg-chip ok', 'ok');
      const args = call.arguments ?? {};
      const argsLine = typeof args === 'string' ? args : JSON.stringify(args);
      const dur = result ? fmtDur(tsMs(result) - result.callStart) : '';
      const outLen = result ? contentText(result.message.content).length : 0;
      return detailsBox('tc:' + call.id, 'tc',
        [h('span', 'pg-chip tool', 'strumento'), h('span', 'name', call.name), status,
         h('span', 'peek', argsLine), dur && h('span', 'pg-chip', dur)],
        [h('p', 'label', 'Input'), h('pre', '', pretty(args)),
         h('p', 'label', `Output${result ? ` · ${fmtInt(outLen)} caratteri` : ''}`), ...renderToolOutput(result),
         h('div', 'sys', `id ${call.id}`)],
        false);
    }

    const STOP_LABEL = { toolUse: 'chiama strumenti', stop: 'risposta finale', length: 'troncata (limite token)',
                         error: 'errore', aborted: 'interrotta' };

    function usageCost(u) { return (u && u.cost && u.cost.total) || 0; }

    function renderAssistant(entry, results) {
      const m = entry.message;
      const isErr = m.stopReason === 'error' || m.stopReason === 'aborted' || m.errorMessage;
      const step = h('div', 'step' + (isErr ? ' error' : ''));
      const u = m.usage || {};
      const meta = add(h('div', 'step-meta'),
        h('span', 'model', m.model || '?'),
        m.provider && h('span', '', m.provider),
        h('span', '', fmtTime(m.timestamp)),
        h('span', '', `durata ${fmtDur(tsMs(entry) - m.timestamp)}`),
        h('span', '', `input ${fmtInt(u.input)}`),
        h('span', '', `output ${fmtInt(u.output)}`),
        (u.cacheRead || u.cacheWrite) && h('span', '', `cache ${fmtInt(u.cacheRead)} lette / ${fmtInt(u.cacheWrite)} scritte`),
        h('span', 'cost', fmtCost(usageCost(u))),
        h('span', `pg-chip ${isErr ? 'err' : m.stopReason === 'toolUse' ? 'tool' : 'ok'}`, STOP_LABEL[m.stopReason] || m.stopReason || '—'),
      );
      if (u.cost) meta.title = `input ${fmtCost(u.cost.input)} · output ${fmtCost(u.cost.output)} · cache lette ${fmtCost(u.cost.cacheRead)} · cache scritte ${fmtCost(u.cost.cacheWrite)}`;
      step.append(meta);
      for (const [i, c] of (m.content || []).entries()) {
        if (c.type === 'thinking') {
          if (!showThinking || !c.thinking) continue;
          step.append(detailsBox(`th:${entry.id}:${i}`, 'think', [`Ragionamento · ${fmtInt(c.thinking.length)} caratteri`],
            [h('pre', '', c.thinking)], false));
        } else if (c.type === 'text') {
          if (c.text && c.text.trim()) step.append(md('div', 'text a', c.text));
        } else if (c.type === 'toolCall') {
          step.append(renderToolCall(c, results.get(c.id)));
        } else {
          step.append(h('pre', '', pretty(c)));
        }
      }
      if (m.errorMessage) step.append(h('div', 'err-box', m.errorMessage));
      if (!(m.content || []).length && !m.errorMessage) step.append(h('div', 'sys', 'Risposta vuota'));
      return step;
    }

    function buildTurns(entries) {
      // Risultati degli strumenti indicizzati per id della chiamata; callStart = inizio dell'esecuzione
      const results = new Map();
      let lastAssistantEnd = null;
      for (const e of entries) {
        if (e.type !== 'message') continue;
        if (e.message.role === 'assistant') lastAssistantEnd = tsMs(e);
        if (e.message.role === 'toolResult') results.set(e.message.toolCallId, { ...e, callStart: lastAssistantEnd });
      }
      const pre = [];  // eventi prima della prima richiesta
      const turns = [];
      let cur = null;
      for (const e of entries) {
        if (e.type === 'message' && e.message.role === 'user') {
          cur = { user: e, items: [], cost: 0, input: 0, output: 0, tools: 0, end: tsMs(e) };
          turns.push(cur);
          continue;
        }
        if (e.type === 'message' && e.message.role === 'toolResult') continue; // mostrato con la sua chiamata
        (cur ? cur.items : pre).push(e);
        if (cur && e.type === 'message' && e.message.role === 'assistant') {
          const u = e.message.usage || {};
          cur.cost += usageCost(u); cur.input += u.input || 0; cur.output += u.output || 0;
          cur.tools += (e.message.content || []).filter((c) => c.type === 'toolCall').length;
          cur.end = tsMs(e);
        }
      }
      return { results, pre, turns };
    }

    function renderEvent(e, results) {
      if (e.type === 'message' && e.message.role === 'assistant') return renderAssistant(e, results);
      if (e.type === 'model_change') return add(h('div', 'sys'), `${fmtTime(e.timestamp)} · modello → `, h('code', '', `${e.provider}/${e.modelId}`));
      if (e.type === 'thinking_level_change') return h('div', 'sys', `${fmtTime(e.timestamp)} · livello di ragionamento → ${e.thinkingLevel}`);
      if (e.type === 'session') return h('div', 'sys', `${fmtDate(e.timestamp)} · sessione avviata in ${e.cwd || '?'}`);
      if (e.type === 'invalid') return add(h('div', 'block'), h('p', 'label', 'Riga non leggibile'), h('pre', 'err', e.raw));
      return add(h('div', 'block'), h('p', 'label', e.type || 'evento'), h('pre', '', pretty(e)));
    }

    function stat(k, v, d) { return add(h('div', 'pg-stat'), h('div', 'k', k), h('div', 'v', v), d && h('div', 'd', d)); }

    function costTable(entries) {
      const byModel = new Map();
      for (const e of entries) {
        if (e.type !== 'message' || e.message.role !== 'assistant') continue;
        const m = e.message, u = m.usage || {}, c = u.cost || {};
        const key = m.model || '?';
        const r = byModel.get(key) || { calls: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cIn: 0, cOut: 0, cCache: 0, total: 0 };
        r.calls++; r.input += u.input || 0; r.output += u.output || 0; r.cacheRead += u.cacheRead || 0; r.cacheWrite += u.cacheWrite || 0;
        r.cIn += c.input || 0; r.cOut += c.output || 0; r.cCache += (c.cacheRead || 0) + (c.cacheWrite || 0); r.total += c.total || 0;
        byModel.set(key, r);
      }
      if (!byModel.size) return null;
      const t = h('table', 'pg-table costs');
      t.append(add(h('tr'), ...['Modello', 'Chiamate', 'Token input', 'Token output', 'Cache (lette/scritte)', 'Costo input', 'Costo output', 'Costo cache', 'Totale'].map((t) => h('th', '', t))));
      const tot = { calls: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cIn: 0, cOut: 0, cCache: 0, total: 0 };
      const row = (name, r) => add(h('tr'), h('td', '', name), h('td', '', fmtInt(r.calls)), h('td', '', fmtInt(r.input)),
        h('td', '', fmtInt(r.output)), h('td', '', `${fmtInt(r.cacheRead)} / ${fmtInt(r.cacheWrite)}`),
        h('td', '', fmtCost(r.cIn)), h('td', '', fmtCost(r.cOut)), h('td', '', fmtCost(r.cCache)), h('td', '', fmtCost(r.total)));
      for (const [name, r] of byModel) {
        t.append(row(name, r));
        for (const k in tot) tot[k] += r[k];
      }
      t.append(row('Totale', tot));
      return add(h('div', 'pg-scroll'), t);
    }

    function renderDetail(chat, file, data) {
      const { summary: s, entries } = data;
      const root = v.detail;
      const { results, pre, turns } = buildTurns(entries);

      const thinkToggle = h('label');
      const cb = h('input'); cb.type = 'checkbox'; cb.checked = showThinking;
      cb.addEventListener('change', () => { showThinking = cb.checked; renderDetail(chat, file, data); });
      thinkToggle.append(cb, ' ragionamento');
      const expand = h('button', 'btn btn-light btn-sm', 'Apri strumenti');
      expand.addEventListener('click', () => {
        const boxes = root.querySelectorAll('details.tc');
        const open = [...boxes].some((d) => !d.open);
        boxes.forEach((d) => { d.open = open; });
        expand.textContent = open ? 'Chiudi strumenti' : 'Apri strumenti';
      });

      const title = add(h('div', 'pg-title'), h('h2', '', 'Chat ' + chatLabel(chat)), h('span', 'sub mono', `${chat}/${file}`),
        add(h('div', 'tools'), thinkToggle, expand));

      const dur = s.started && s.updated ? Date.parse(s.updated) - Date.parse(s.started) : null;
      const stats = add(h('div', 'pg-stats'),
        stat('Costo totale', fmtCost(s.cost), `${s.assistant_messages} chiamate al modello`),
        stat('Token', fmtInt(s.tokens.input + s.tokens.output), `in ${fmtInt(s.tokens.input)} · out ${fmtInt(s.tokens.output)}` +
          (s.tokens.cacheRead || s.tokens.cacheWrite ? ` · cache ${fmtInt(s.tokens.cacheRead)}/${fmtInt(s.tokens.cacheWrite)}` : '')),
        stat('Richieste', fmtInt(s.user_messages), s.user_messages ? `media ${fmtCost(s.cost / s.user_messages)} a richiesta` : ''),
        stat('Strumenti', fmtInt(s.tool_calls), s.tool_errors ? `${s.tool_errors} con errore` : 'nessun errore'),
        stat('Errori del modello', fmtInt(s.errors)),
        stat('Periodo', fmtDur(dur) || '—', `dal ${fmtDate(s.started)} al ${fmtDate(s.updated)}`),
      );

      const nodes = [title, identityLine(data.identity), stats, costTable(entries),
                     ...pre.map((e) => renderEvent(e, results))];
      turns.forEach((t, i) => {
        const turn = h('section', 'turn');
        turn.append(add(h('div', 'turn-head'), h('b', '', `Richiesta ${i + 1}`), h('span', '', fmtDate(t.user.timestamp)),
          h('span', 'right', `${fmtCost(t.cost)} · token ${fmtInt(t.input)}/${fmtInt(t.output)} · ${t.tools} strumenti · ${fmtDur(t.end - tsMs(t.user))}`)));
        const body = h('div', 'turn-body');
        body.append(add(h('div', 'block'), h('p', 'label', 'Richiesta'), md('div', 'text q', contentText(t.user.message.content))));
        if (t.items.length) body.append(h('p', 'label', 'Elaborazione e risposta'));
        else body.append(h('div', 'sys', 'Nessuna risposta registrata per questa richiesta.'));
        for (const e of t.items) body.append(renderEvent(e, results));
        turn.append(body);
        nodes.push(turn);
      });
      if (!turns.length) nodes.push(h('div', 'pg-empty', 'Nessuna richiesta in questa sessione.'));
      root.replaceChildren(...nodes.filter(Boolean));
    }

    async function refreshDetail(force) {
      if (!selected) return;
      const key = keyOf(), { chat, file } = selected;
      let data;
      try { data = await api.request('GET', `${base()}/${path(chat, file)}`); } catch (e) {
        if (alive() && key === keyOf() && (force || e.status === 404)) {
          lastDetail = null;
          v.detail.replaceChildren(h('div', 'pg-empty', e.message));
        }
        return;
      }
      const body = JSON.stringify(data);
      if (!alive() || key !== keyOf() || (!force && body === lastDetail && detailKey === key)) return; // conserva lo scorrimento
      const stick = !force && detailKey === key && window.innerHeight + window.scrollY >= document.body.scrollHeight - 40;
      lastDetail = body;
      detailKey = key;
      renderDetail(chat, file, data);
      if (stick) window.scrollTo(0, document.body.scrollHeight);
    }
    function route(sub) {
      const [u, chat, file] = parts(sub);
      const next = /^\d+$/.test(u || '') ? u : '';
      if (next !== user) {
        user = next;
        sessions = [];
        lastList = null;
        q.value = '';
        if (user) refreshList().catch(failed);
      }
      selected = user && chat && file ? { chat, file } : null;
      openState.clear();
      who.value = user;
      v.link.href = '#sessioni' + (user && '/' + user);
      v.select(Boolean(selected));
      renderList();
      if (selected) refreshDetail(true);
      else v.detail.replaceChildren(h('div', 'pg-empty', user ? 'Seleziona una sessione dall\'elenco.' : 'Nessun amministratore scelto.'));
    }
    renderUsers();
    route(sub);
    api.request('GET', 'api/amministratori').then((d) => { if (alive()) { users = d.amministratori; renderUsers(); } }).catch(failed);
    poll(alive, 4000, async () => { await refreshList(); await refreshDetail(false); });
    return route;
  }

  const pages = window.CONFIG_PAGES;
  pages.splice(pages.findIndex((p) => p.id === 'password'), 0,
    { id: 'sessioni', title: 'Dettaglio sessioni', icon: 'sessioni', render: sessioni });
})();
