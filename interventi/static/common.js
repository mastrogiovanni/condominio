// Funzioni comuni alle due dashboard: chiamate all'API, costruzione sicura del DOM (solo textContent,
// mai innerHTML con dati), moduli, finestre modali, avvisi e formati italiani.
"use strict";

class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function api(method, url, data) {
  const opt = { method, headers: { "X-Requested-With": "gi" }, credentials: "same-origin" };
  if (data instanceof FormData) opt.body = data;
  else if (data !== undefined) { opt.body = JSON.stringify(data); opt.headers["Content-Type"] = "application/json"; }
  let res;
  try { res = await fetch(url, opt); } catch { throw new ApiError(0, "Server non raggiungibile"); }
  let out = null;
  try { out = await res.json(); } catch { /* risposta vuota */ }
  if (!res.ok) {
    if (res.status === 401 && typeof window.onUnauthorized === "function" && !url.endsWith("/login")) window.onUnauthorized();
    throw new ApiError(res.status, (out && out.errore) || `Errore ${res.status}`);
  }
  return out;
}
const GET = (u) => api("GET", u), POST = (u, d) => api("POST", u, d ?? {}), PUT = (u, d) => api("PUT", u, d), DEL = (u) => api("DELETE", u);

// h("div.card#id", {onclick, href, ...}, figli...): stringhe come testo, null/false ignorati
function h(sel, attrs, ...kids) {
  if (attrs == null || typeof attrs !== "object" || attrs instanceof Node || Array.isArray(attrs)) { kids.unshift(attrs); attrs = {}; }
  const [, tag = "div", rest = ""] = sel.match(/^([a-z0-9]*)(.*)$/i);
  const el = document.createElement(tag || "div");
  for (const m of rest.matchAll(/([.#])([\w-]+)/g)) m[1] === "." ? el.classList.add(m[2]) : (el.id = m[2]);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") String(v).split(" ").filter(Boolean).forEach((c) => el.classList.add(c));
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "href" && /^\s*javascript:/i.test(v)) continue;
    else if (k in el && k !== "list" && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  const add = (c) => {
    if (c == null || c === false) return;
    if (Array.isArray(c)) c.forEach(add);
    else el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  };
  kids.forEach(add);
  return el;
}

function clear(el, ...kids) { el.replaceChildren(); kids.flat().forEach((k) => k && el.append(k)); return el; }

// --- Formati -----------------------------------------------------------------
const pad = (n) => String(n).padStart(2, "0");
function fmtDate(v) {
  if (!v) return "";
  const d = new Date(v.length === 10 ? v + "T00:00" : v);
  return isNaN(d) ? v : `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()}`;
}
function fmtDateTime(v) {
  if (!v) return "";
  const d = new Date(v);
  return isNaN(d) ? v : `${fmtDate(v)} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function fmtWhen(v) {  // "oggi 09:30", "domani 15:00", "lun 3 dic 10:00"
  if (!v) return "";
  const d = new Date(v), now = new Date();
  const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(d) - day(now)) / 86400000);
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (diff === 0) return `oggi ${hm}`;
  if (diff === 1) return `domani ${hm}`;
  if (diff === -1) return `ieri ${hm}`;
  return d.toLocaleDateString("it-IT", { weekday: "short", day: "numeric", month: "short" }) + " " + hm;
}
const euro = (v) => v == null || v === "" ? "" : Number(v).toLocaleString("it-IT", { style: "currency", currency: "EUR" });
const toLocalInput = (v) => v ? String(v).slice(0, 16) : "";
const bytes = (n) => n == null ? "" : n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1048576).toFixed(1)} MB`;

// Numero italiano per tel: e WhatsApp (wa.me vuole il prefisso internazionale senza +)
function phoneDigits(p) {
  let d = String(p || "").replace(/[^\d+]/g, "");
  if (d.startsWith("+")) return d.slice(1);
  if (d.startsWith("00")) return d.slice(2);
  if (/^3\d{8,9}$/.test(d) || /^0\d{5,10}$/.test(d)) return "39" + d;
  return d;
}
function contactButtons(tel, text) {
  if (!tel) return null;
  const d = phoneDigits(tel);
  return h("span.contact",
    h("a.btn.btn-sm", { href: `tel:+${d}`, title: `Chiama ${tel}` }, "📞 ", tel),
    h("a.btn.btn-sm", { href: `https://wa.me/${d}` + (text ? `?text=${encodeURIComponent(text)}` : ""), target: "_blank", rel: "noopener noreferrer", title: "Scrivi su WhatsApp" }, "💬 WhatsApp"));
}

// --- Avvisi e finestre -------------------------------------------------------
function toast(msg, err) {
  const t = h("div.toast", { class: err ? "err" : "" }, msg);
  document.body.append(t);
  setTimeout(() => t.remove(), err ? 5000 : 2800);
}

function modal({ title, subtitle, body, actions = [], onclose }) {
  const close = () => { ov.remove(); document.removeEventListener("keydown", esc); onclose && onclose(); };
  const esc = (e) => { if (e.key === "Escape") close(); };
  const foot = h("div.modal-foot");
  const ov = h("div.overlay", { onmousedown: (e) => { if (e.target === ov) close(); } },
    h("div.modal", { role: "dialog", "aria-modal": "true" },
      h("div.modal-head", h("div", h("h2", title), subtitle && h("p", subtitle)),
        h("button.btn.btn-ghost.btn-sm", { onclick: close, "aria-label": "Chiudi" }, "✕")),
      h("div.modal-body", body), foot));
  for (const a of actions) {
    const b = h("button.btn", { class: a.class || "", type: "button" }, a.label);
    b.addEventListener("click", async () => {
      if (!a.run) return close();
      b.disabled = true;
      try { if ((await a.run()) !== false) close(); }
      catch (e) { showFormError(body, e.message); }
      finally { b.disabled = false; }
    });
    foot.append(b);
  }
  document.body.append(ov);
  document.addEventListener("keydown", esc);
  const first = ov.querySelector("input:not([type=hidden]),select,textarea");
  if (first) setTimeout(() => first.focus(), 30);
  return { close, el: ov };
}

function confirmDialog(title, message, label = "Elimina") {
  return new Promise((resolve) => {
    let done = false;
    modal({ title, body: h("p", message), onclose: () => { if (!done) resolve(false); },
      actions: [{ label: "Annulla", class: "btn-ghost" },
        { label, class: "btn-dark", run: () => { done = true; resolve(true); } }] });
  });
}

function showFormError(container, msg) {
  let e = container.querySelector(".form-err");
  if (!e) { e = h("div.form-err.full", { role: "alert" }); (container.querySelector(".form") || container).prepend(e); }
  e.textContent = msg;
}

// Modulo da una descrizione dei campi: [{name, label, type, options, required, full, hint, placeholder}]
// options: [[valore, etichetta], ...]. Restituisce {el, values(), field(name)}
function buildForm(fields, values = {}) {
  const el = h("div.form");
  const inputs = {};
  for (const f of fields) {
    if (f.type === "section") { el.append(h("div.full", h("div.eyebrow", f.label))); continue; }
    const id = "f-" + f.name + "-" + Math.random().toString(36).slice(2, 7);
    const v = values[f.name] ?? f.value ?? "";
    let input;
    if (f.type === "textarea") input = h("textarea", { id, rows: f.rows || 4, placeholder: f.placeholder || "" }, String(v ?? ""));
    else if (f.type === "select") {
      input = h("select", { id }, (f.options || []).map(([ov, ol]) => h("option", { value: String(ov) }, ol)));
      input.value = String(v ?? "");
    } else if (f.type === "checkbox") {
      input = h("input", { id, type: "checkbox" });
      input.checked = !!v;
      inputs[f.name] = input;
      el.append(h("label.check", { class: f.full ? "full" : "", for: id }, input, f.label));
      continue;
    } else {
      const type = { datetime: "datetime-local", money: "text" }[f.type] || f.type || "text";
      input = h("input", { id, type, placeholder: f.placeholder || "", autocomplete: f.autocomplete || "off" });
      if (f.type === "money") input.inputMode = "decimal";
      if (f.min != null) input.min = f.min;
      if (f.accept) input.accept = f.accept;
      if (type !== "file") input.value = f.type === "datetime" ? toLocalInput(v) : String(v ?? "");
    }
    if (f.required) input.required = true;
    inputs[f.name] = input;
    el.append(h("div", { class: f.full ? "full" : "" },
      h("label.fl", { for: id }, f.label, f.required ? null : h("i", " · facoltativo")),
      input, f.hint && h("div.hint", f.hint)));
  }
  return {
    el, inputs,
    values() {
      const out = {};
      for (const f of fields) {
        const i = inputs[f.name];
        if (!i) continue;
        if (f.type === "checkbox") out[f.name] = i.checked;
        else if (f.type === "file") out[f.name] = i.files[0] || null;
        else {
          out[f.name] = i.value.trim();
          if (f.required && !out[f.name]) throw new Error(`Compila il campo «${f.label}»`);
        }
      }
      return out;
    },
  };
}

function formModal({ title, subtitle, fields, values, submit, label = "Salva" }) {
  const form = buildForm(fields, values);
  const m = modal({ title, subtitle, body: form.el, actions: [
    { label: "Annulla", class: "btn-ghost" },
    { label, class: "btn-primary", run: async () => submit(form.values(), form) }] });
  form.el.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.tagName === "INPUT" && e.target.type !== "file") {
      e.preventDefault(); m.el.querySelector(".btn-primary").click();
    }
  });
  return m;
}

function emptyState(title, text, action) {
  return h("div.empty", h("b", title), text, action && h("div", { class: "row" }, h("br"), action));
}

window.GI = { api, GET, POST, PUT, DEL, ApiError, h, clear, fmtDate, fmtDateTime, fmtWhen, euro, bytes, toLocalInput,
  phoneDigits, contactButtons, toast, modal, confirmDialog, buildForm, formModal, showFormError, emptyState };
