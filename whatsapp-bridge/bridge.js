// Ponte WhatsApp (Baileys) avviato da whatsapp.py come sottoprocesso.
// Protocollo JSONL, come l'RPC di Pi:
//   stdout -> {type:"status", state, qr, me} | {type:"message", ...} | {type:"send_result", id, ok, error}
//   stdin  <- {type:"send", id, jid, text}
// stdout è riservato al protocollo: i log vanno su stderr.
// Il ponte non decide chi è autorizzato: lo fa bot_whatsapp.py, come bot_telegram.py per Telegram.

import fs from 'node:fs'
import path from 'node:path'
import readline from 'node:readline'
import makeWASocket, {
  Browsers,
  DisconnectReason,
  fetchLatestBaileysVersion,
  isJidBroadcast,
  isJidGroup,
  isJidNewsletter,
  isJidStatusBroadcast,
  isLidUser,
  jidDecode,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys'
import pino from 'pino'
import QRCode from 'qrcode'

const AUTH_DIR = process.env.WHATSAPP_AUTH_DIR
const REPLY_DELAY_MS = Number(process.env.WHATSAPP_REPLY_DELAY_MS ?? 1500)
if (!AUTH_DIR) {
  console.error('WHATSAPP_AUTH_DIR non impostata')
  process.exit(1)
}

const emit = (event) => process.stdout.write(JSON.stringify(event) + '\n')
const status = (state, extra = {}) => emit({ type: 'status', state, qr: null, me: null, ...extra })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const userPart = (jid) => jidDecode(jid)?.user || ''

// Rimuove gli "involucri" (messaggi effimeri, view-once, ecc.)
function unwrap(message) {
  let m = message
  for (let i = 0; i < 5 && m; i++) {
    const inner =
      m.ephemeralMessage?.message ||
      m.viewOnceMessage?.message ||
      m.viewOnceMessageV2?.message ||
      m.documentWithCaptionMessage?.message
    if (!inner) break
    m = inner
  }
  return m
}

// Numero di telefono del mittente (solo cifre), gestendo gli ID anonimi "@lid"
async function resolveSender(sock, key) {
  const candidates = [key.remoteJidAlt, key.remoteJid]
  for (const jid of candidates) {
    if (jid && !isLidUser(jid)) return userPart(jid)
  }
  const lid = candidates.find(Boolean)
  if (!lid) return ''
  try {
    const pn = await sock.signalRepository?.lidMapping?.getPNForLID(lid)
    if (pn) return userPart(pn)
  } catch { /* si ripiega sul LID */ }
  return userPart(lid) // il LID (cifre) è utilizzabile anche nell'allowlist
}

function clearAuth() {
  for (const entry of fs.readdirSync(AUTH_DIR)) {
    fs.rmSync(path.join(AUTH_DIR, entry), { recursive: true, force: true })
  }
}

let sock = null

async function start() {
  fs.mkdirSync(AUTH_DIR, { recursive: true })
  status('connecting')
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR)
  const { version } = await fetchLatestBaileysVersion().catch(() => ({ version: undefined }))

  const current = makeWASocket({
    version,
    auth: state,
    logger: pino({ level: 'silent' }),
    browser: Browsers.ubuntu('Condominio'),
    markOnlineOnConnect: false, // così il telefono continua a ricevere le notifiche
    syncFullHistory: false,
  })
  sock = current

  current.ev.on('creds.update', saveCreds)

  current.ev.on('connection.update', async ({ connection, lastDisconnect, qr }) => {
    if (qr) status('qr', { qr: await QRCode.toDataURL(qr, { margin: 2, width: 320 }) })
    if (connection === 'open') status('open', { me: userPart(current.user?.id) })
    if (connection === 'close') {
      const code = lastDisconnect?.error?.output?.statusCode
      if (code === DisconnectReason.loggedOut) {
        // Dispositivo rimosso dal telefono: la sessione è inutilizzabile, si riparte con un nuovo QR
        console.error('Sessione scollegata dal telefono: cancello le credenziali')
        clearAuth()
      } else {
        console.error(`Connessione chiusa (codice ${code}): riconnessione`)
      }
      status('connecting')
      setTimeout(() => start().catch(fatal), 3000)
    }
  })

  current.ev.on('messages.upsert', async ({ messages, type }) => {
    if (type !== 'notify') return // ignora la sincronizzazione dello storico
    for (const msg of messages) {
      try {
        await forward(current, msg)
      } catch (e) {
        console.error('Errore nella gestione del messaggio:', e.message)
      }
    }
  })
}

// Solo testo in chat private, inviato da altri: tutto il resto non arriva mai al bot.
async function forward(current, msg) {
  const jid = msg.key.remoteJid
  if (!msg.message || msg.key.fromMe || !jid) return
  if (isJidGroup(jid) || isJidBroadcast(jid) || isJidNewsletter(jid) || isJidStatusBroadcast(jid)) return
  const content = unwrap(msg.message)
  const text = content?.conversation || content?.extendedTextMessage?.text
  if (!text) return
  emit({
    type: 'message',
    id: msg.key.id,
    jid,
    sender: await resolveSender(current, msg.key),
    name: msg.pushName || null,
    text,
  })
}

async function handleCommand(line) {
  let cmd
  try {
    cmd = JSON.parse(line)
  } catch {
    console.error('Comando non JSON ignorato')
    return
  }
  if (cmd.type !== 'send') return
  try {
    await sleep(REPLY_DELAY_MS) // un piccolo ritardo riduce il rischio di sospensione del numero
    await sock.sendMessage(cmd.jid, { text: cmd.text })
    emit({ type: 'send_result', id: cmd.id, ok: true })
  } catch (e) {
    emit({ type: 'send_result', id: cmd.id, ok: false, error: e.message })
  }
}

function fatal(e) {
  console.error(e)
  process.exit(1)
}

readline.createInterface({ input: process.stdin })
  .on('line', handleCommand)
  .on('close', () => process.exit(0)) // il bot è terminato

start().catch(fatal)
