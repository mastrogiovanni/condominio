'use strict';

const $ = (id) => document.getElementById(id);
const chat = $('chat');
const list = $('list');
const input = $('input');
const sendBtn = $('send');

const rendered = new Map(); // id -> elemento, per non duplicare i messaggi arrivati due volte
let messages = [];
let lastId = 0;
let events = null;
let connected = false;
let typing = false;
let needsCode = true; // da api/session: false = chat senza codice d'accesso

// ---------- Formattazione ----------

const timeFmt = new Intl.DateTimeFormat('it-IT', { hour: '2-digit', minute: '2-digit' });
const dayFmt = new Intl.DateTimeFormat('it-IT', { day: 'numeric', month: 'long', year: 'numeric' });

function dayLabel(date) {
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (date.toDateString() === today.toDateString()) return 'Oggi';
  if (date.toDateString() === yesterday.toDateString()) return 'Ieri';
  return dayFmt.format(date);
}

const escapeHtml = (s) => s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// Markdown essenziale (come lo scrive il modello) reso nello stile di WhatsApp.
// Il testo è prima reso innocuo con escapeHtml: gli unici tag sono quelli aggiunti qui.
function format(text) {
  let html = escapeHtml(text);
  const code = [];
  html = html.replace(/`([^`\n]+)`/g, (_, c) => `\u0000${code.push(c) - 1}\u0000`);
  html = html
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/(^|[\s(])(https?:\/\/[^\s<]+[^\s<.,;:!?)])/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>')
    .replace(/^#{1,6} +(.+)$/gm, '<b>$1</b>')
    .replace(/^[-*] +/gm, '• ')
    .replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')
    .replace(/(^|[^\w*])\*(?!\s)([^*\n]+?)\*(?!\w)/g, '$1<b>$2</b>')
    .replace(/(^|[^\w])_(?!\s)([^_\n]+?)_(?!\w)/g, '$1<i>$2</i>')
    .replace(/(^|[^\w])~(?!\s)([^~\n]+?)~(?!\w)/g, '$1<s>$2</s>');
  return html.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${code[i]}</code>`);
}

// ---------- Disegno ----------

const TICK = '<svg class="tick" viewBox="0 0 16 11"><path d="M11.07.65 10.4.13a.48.48 0 0 0-.67.08L4.9 6.4 2.32 4a.45.45 0 0 0-.63.02l-.6.6a.45.45 0 0 0 .01.64l3.4 3.17c.2.18.5.16.67-.05l5.98-7.08a.45.45 0 0 0-.08-.65Z"/></svg>';
const TICKS = '<svg class="tick read" viewBox="0 0 16 11"><path d="M11.07.65 10.4.13a.48.48 0 0 0-.67.08L4.9 6.4 2.32 4a.45.45 0 0 0-.63.02l-.6.6a.45.45 0 0 0 .01.64l3.4 3.17c.2.18.5.16.67-.05l5.98-7.08a.45.45 0 0 0-.08-.65Zm4 0-.67-.52a.48.48 0 0 0-.67.08L8.9 6.4l-.82-.77-.95 1.12 1.5 1.4c.2.18.5.16.67-.05l5.98-7.08a.45.45 0 0 0-.08-.65Z"/></svg>';
const CLOCK = '<svg class="tick" viewBox="0 0 16 16"><path d="M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13Zm0 1.3a5.2 5.2 0 1 1 0 10.4A5.2 5.2 0 0 1 8 2.8Zm-.6 1.7v4.1l3.3 2 .6-1-2.7-1.6V4.5Z"/></svg>';

function bubble(m) {
  const div = document.createElement('div');
  div.className = `msg ${m.from === 'user' ? 'out' : 'in'}`;
  div.innerHTML = format(m.text);
  const meta = document.createElement('span');
  meta.className = 'meta';
  div.append(meta);
  return div;
}

function setMeta(div, m, state) {
  const time = timeFmt.format(m.ts ? new Date(m.ts) : new Date());
  const icon = m.from !== 'user' ? '' : state === 'pending' ? CLOCK : state === 'failed' ? ' ⚠️ non inviato' : state === 'read' ? TICKS : TICK;
  div.querySelector('.meta').innerHTML = escapeHtml(time) + icon;
  div.classList.toggle('pending', state === 'pending');
  div.classList.toggle('failed', state === 'failed');
}

// Ridisegna l'intera lista: separatori dei giorni, codine e spunte dipendono dai messaggi vicini
function render() {
  const nearBottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 120;
  const nodes = [];
  let prevDay = null;
  let prevFrom = null;
  const lastBot = messages.reduce((acc, m) => (m.from === 'bot' && m.id ? Math.max(acc, m.id) : acc), 0);
  for (const m of messages) {
    const date = m.ts ? new Date(m.ts) : new Date();
    const day = date.toDateString();
    if (day !== prevDay) {
      const sep = document.createElement('div');
      sep.className = 'day';
      sep.textContent = dayLabel(date);
      nodes.push(sep);
      prevFrom = null;
    }
    const key = m.id || m.tmp;
    let div = rendered.get(key);
    if (!div) {
      div = bubble(m);
      rendered.set(key, div);
    }
    div.classList.toggle('first', m.from !== prevFrom);
    setMeta(div, m, m.state || (m.from === 'user' && m.id && m.id < lastBot ? 'read' : 'sent'));
    nodes.push(div);
    prevDay = day;
    prevFrom = m.from;
  }
  list.replaceChildren(...nodes);
  $('typing').hidden = !typing;
  if (nearBottom || messages.at(-1)?.from === 'user') chat.scrollTop = chat.scrollHeight;
}

function addMessage(m) {
  if (m.id && messages.some((x) => x.id === m.id)) return;
  messages.push(m);
  messages.sort((a, b) => (a.id || Infinity) - (b.id || Infinity));
  if (m.id) lastId = Math.max(lastId, m.id);
}

function updateStatus() {
  $('status').textContent = typing ? 'sta scrivendo…' : connected ? 'online' : 'connessione in corso…';
}

// ---------- Rete ----------

async function api(path, options = {}) {
  const res = await fetch(path, {
    credentials: 'same-origin',
    ...options,
    headers: options.body ? { 'Content-Type': 'application/json' } : {},
  });
  if (res.status === 401) {
    // Cookie non più valido: con il codice si torna al login, senza se ne chiede uno nuovo
    if (needsCode) showLogin(); else location.reload();
    throw new Error('non autorizzato');
  }
  return res;
}

function listen() {
  if (events) events.close();
  events = new EventSource(`api/events?after=${lastId}`);
  events.addEventListener('open', () => { connected = true; updateStatus(); });
  events.addEventListener('message', (e) => {
    addMessage(JSON.parse(e.data));
    render();
  });
  events.addEventListener('typing', (e) => {
    typing = JSON.parse(e.data).typing;
    updateStatus();
    render();
  });
  events.addEventListener('error', () => {
    connected = false;
    updateStatus();
    // Il browser riprova da solo, salvo risposte diverse da 200 (es. cookie non più valido)
    if (events.readyState === EventSource.CLOSED) setTimeout(boot, 5000);
  });
}

async function send(text) {
  const tmp = `tmp-${Date.now()}-${Math.random()}`;
  const local = { tmp, from: 'user', text, ts: new Date().toISOString(), state: 'pending' };
  addMessage(local);
  render();
  try {
    const res = await api('api/messages', { method: 'POST', body: JSON.stringify({ text }) });
    if (!res.ok) throw new Error(await res.text());
    const saved = await res.json();
    messages = messages.filter((m) => m !== local);
    rendered.set(saved.id, rendered.get(tmp));
    rendered.delete(tmp);
    addMessage(saved);
  } catch {
    local.state = 'failed';
  }
  render();
}

// ---------- Avvio ----------

function showLogin() {
  if (events) events.close();
  chat.hidden = true;
  $('composer').hidden = true;
  $('login').hidden = false;
  $('status').textContent = 'Assistente del condominio';
  $('code').focus();
}

async function startChat() {
  $('login').hidden = true;
  chat.hidden = false;
  $('composer').hidden = false;
  const res = await api('api/messages');
  const data = await res.json();
  for (const m of data.messages) addMessage(m);
  typing = data.typing;
  render();
  chat.scrollTop = chat.scrollHeight;
  updateStatus();
  listen();
}

async function boot() {
  try {
    const res = await fetch('api/session', { credentials: 'same-origin' });
    const s = await res.json();
    needsCode = s.needs_code;
    if (s.authorized) await startChat();
    else showLogin();
  } catch {
    connected = false;
    updateStatus();
    setTimeout(boot, 5000);
  }
}

// Solo lettere e cifre, maiuscole, al massimo 5
$('code').addEventListener('input', (e) => {
  e.target.value = e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 5);
});

$('login').addEventListener('submit', async (e) => {
  e.preventDefault();
  const error = $('login-error');
  error.hidden = true;
  const res = await fetch('api/login', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code: $('code').value.trim().toUpperCase() }),
  }).catch(() => null);
  if (res?.ok) {
    $('code').value = '';
    await startChat();
  } else {
    error.textContent = res?.status === 429 ? 'Troppi tentativi: riprova più tardi.' : res ? 'Codice non valido.' : 'Connessione assente.';
    error.hidden = false;
  }
});

// Altezza dell'app = parte visibile dello schermo (esclude tastiera e barre del sistema).
// Con 100dvh/100vh su iPhone e in alcune app installate il fondo finisce sotto lo schermo e il
// campo per scrivere non si vede.
function fitViewport() {
  const h = window.visualViewport ? window.visualViewport.height : window.innerHeight;
  document.documentElement.style.setProperty('--app-height', `${Math.round(h)}px`);
  if (window.visualViewport) window.scrollTo(0, 0); // iOS sposta la pagina quando apre la tastiera
}
fitViewport();
(window.visualViewport || window).addEventListener('resize', fitViewport);
window.addEventListener('orientationchange', fitViewport);

function resize() {
  input.style.height = 'auto';
  input.style.height = `${input.scrollHeight}px`;
  sendBtn.disabled = !input.value.trim();
}

$('composer').addEventListener('submit', (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  resize();
  input.focus();
  send(text);
});

input.addEventListener('input', resize);
input.addEventListener('keydown', (e) => {
  // Da computer Invio spedisce (Maiusc+Invio va a capo); sul telefono Invio va a capo
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && matchMedia('(pointer: fine)').matches) {
    e.preventDefault();
    $('composer').requestSubmit();
  }
});

// Al ritorno sull'app (telefono in standby) la connessione può essere caduta senza errori
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && events && events.readyState === EventSource.CLOSED) listen();
});

// ---------- Installazione ----------
// Android e computer (Chrome, Edge, Samsung Internet) offrono la finestra di installazione con
// "beforeinstallprompt"; iPhone e iPad no: lì si spiega come aggiungerla dal menu Condividi.

const INSTALL_SNOOZE = 'install-dismissed';
const SNOOZE_DAYS = 30;
const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const ios = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
let installPrompt = null;

function snoozed() {
  try {
    return Date.now() - Number(localStorage.getItem(INSTALL_SNOOZE) || 0) < SNOOZE_DAYS * 864e5;
  } catch {
    return false; // memoria del browser non disponibile (es. navigazione privata)
  }
}

function hideInstall(snooze) {
  $('install').hidden = true;
  if (snooze) try { localStorage.setItem(INSTALL_SNOOZE, String(Date.now())); } catch { /* pazienza */ }
}

function offerInstall() {
  if (!standalone && !snoozed()) $('install').hidden = false;
}

window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault(); // la proponiamo noi con il pulsante, al posto della mini-barra del browser
  installPrompt = e;
  offerInstall();
});

window.addEventListener('appinstalled', () => {
  installPrompt = null;
  hideInstall(false);
});

$('install-btn').addEventListener('click', async () => {
  if (installPrompt) {
    const prompt = installPrompt;
    installPrompt = null; // si può usare una volta sola
    prompt.prompt();
    const { outcome } = await prompt.userChoice;
    hideInstall(outcome === 'dismissed');
  } else {
    const steps = $('install-ios');
    steps.hidden = !steps.hidden;
  }
});

$('install-close').addEventListener('click', () => hideInstall(true));

if (ios) offerInstall();

if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
boot();
