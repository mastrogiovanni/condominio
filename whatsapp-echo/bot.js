// Bot WhatsApp "eco": risponde ai mittenti autorizzati con lo stesso messaggio ricevuto.
// Usa Baileys (client WhatsApp Web non ufficiale, gratuito, senza browser).

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import makeWASocket, {
  Browsers,
  DisconnectReason,
  fetchLatestBaileysVersion,
  isJidBroadcast,
  isJidGroup,
  isJidNewsletter,
  isLidUser,
  jidDecode,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys'
import pino from 'pino'
import qrcode from 'qrcode-terminal'

const DIR = path.dirname(fileURLToPath(import.meta.url))
const CONFIG_PATH = process.env.CONFIG_PATH || path.join(DIR, 'config.json')
const AUTH_DIR = process.env.AUTH_DIR || path.join(DIR, 'auth')

// --- Configurazione ----------------------------------------------------------
function loadConfig() {
  if (!fs.existsSync(CONFIG_PATH)) {
    console.error(`File di configurazione non trovato: ${CONFIG_PATH}`)
    console.error('Copia config.example.json in config.json e modificalo.')
    process.exit(1)
  }
  const raw = JSON.parse(fs.readFileSync(CONFIG_PATH, 'utf8'))
  const onlyDigits = (s) => String(s).replace(/\D/g, '')
  return {
    allowedSenders: new Set((raw.allowedSenders || []).map(onlyDigits).filter(Boolean)),
    allowAll: raw.allowAll === true,
    replyInGroups: raw.replyInGroups === true,
    echoMedia: raw.echoMedia !== false,
    replyDelayMs: Number(raw.replyDelayMs ?? 1500),
    pairingPhone: onlyDigits(process.env.PAIRING_PHONE || raw.pairingPhone || ''),
    logLevel: raw.logLevel || 'info',
  }
}

const config = loadConfig()
const LEVELS = { debug: 10, info: 20, warn: 30, error: 40 }
const logAt = (lvl) => (...args) => {
  if (LEVELS[lvl] < (LEVELS[config.logLevel] ?? 20)) return
  const ts = new Date().toLocaleString('it-IT')
  const parts = args.map((a) => (typeof a === 'string' ? a : a instanceof Error ? a.stack : JSON.stringify(a)))
  console[lvl === 'debug' ? 'log' : lvl](`${ts} [${lvl.toUpperCase()}] ${parts.join(' ')}`)
}
const log = { debug: logAt('debug'), info: logAt('info'), warn: logAt('warn'), error: logAt('error') }
const baileysLogger = pino({ level: 'silent' })

if (!config.allowAll && config.allowedSenders.size === 0) {
  log.warn('Nessun mittente in "allowedSenders": il bot non risponderà a nessuno (vedrai solo i numeri nei log).')
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const userPart = (jid) => jidDecode(jid)?.user || ''

// Estrae il testo da un messaggio di solo testo (semplice o "esteso", es. con link)
function extractText(m) {
  return m?.conversation || m?.extendedTextMessage?.text || null
}

// Rimuove gli "involucri" (messaggi effimeri, view-once, ecc.)
function unwrap(message) {
  let m = message
  for (let i = 0; i < 5 && m; i++) {
    const inner =
      m.ephemeralMessage?.message ||
      m.viewOnceMessage?.message ||
      m.viewOnceMessageV2?.message ||
      m.documentWithCaptionMessage?.message ||
      m.editedMessage?.message
    if (!inner) break
    m = inner
  }
  return m
}

// Ricava il numero di telefono del mittente (solo cifre), gestendo gli ID "@lid"
async function resolveSenderNumber(sock, msg) {
  const key = msg.key
  const isGroup = isJidGroup(key.remoteJid)
  const candidates = isGroup
    ? [key.participantAlt, key.participant]
    : [key.remoteJidAlt, key.remoteJid]

  for (const jid of candidates) {
    if (jid && !isLidUser(jid)) return userPart(jid)
  }
  // Solo LID disponibile: proviamo a convertirlo nel numero di telefono
  const lid = candidates.find(Boolean)
  if (lid) {
    try {
      const pn = await sock.signalRepository?.lidMapping?.getPNForLID(lid)
      if (pn) return userPart(pn)
    } catch { /* ignora */ }
    return userPart(lid) // ultimo tentativo: ID LID (cifre), utilizzabile anche in allowedSenders
  }
  return ''
}

// --- Connessione -------------------------------------------------------------
async function start() {
  fs.mkdirSync(AUTH_DIR, { recursive: true })
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR)
  const { version } = await fetchLatestBaileysVersion().catch(() => ({ version: undefined }))

  const sock = makeWASocket({
    version,
    auth: state,
    logger: baileysLogger,
    browser: Browsers.ubuntu('Echo Bot'),
    markOnlineOnConnect: false, // così continui a ricevere le notifiche sul telefono
    syncFullHistory: false,
  })

  sock.ev.on('creds.update', saveCreds)

  let pairingRequested = false
  sock.ev.on('connection.update', async ({ connection, lastDisconnect, qr }) => {
    if (qr) {
      if (config.pairingPhone && !state.creds.registered && !pairingRequested) {
        pairingRequested = true
        try {
          const code = await sock.requestPairingCode(config.pairingPhone)
          log.info(`CODICE DI ABBINAMENTO: ${code.match(/.{1,4}/g).join('-')}`)
          log.info('Sul telefono: WhatsApp > Dispositivi collegati > Collega un dispositivo > Collega con numero di telefono')
        } catch (e) {
          log.error('Richiesta codice di abbinamento fallita:', e.message)
        }
      } else if (!config.pairingPhone) {
        console.log('\nScansiona questo QR con WhatsApp (Dispositivi collegati > Collega un dispositivo):\n')
        qrcode.generate(qr, { small: true })
      }
    }

    if (connection === 'open') {
      log.info(`Connesso come ${userPart(sock.user?.id)}. In ascolto...`)
      if (config.allowAll) log.warn('allowAll = true: il bot risponde a TUTTI i mittenti.')
      else log.info(`Mittenti autorizzati: ${[...config.allowedSenders].join(', ') || '(nessuno)'}`)
    }

    if (connection === 'close') {
      const code = lastDisconnect?.error?.output?.statusCode
      if (code === DisconnectReason.loggedOut) {
        log.error(`Sessione disconnessa dal telefono. Cancella la cartella "${AUTH_DIR}" e riavvia per ricollegare.`)
        process.exit(1)
      }
      log.warn(`Connessione chiusa (codice ${code}). Riconnessione tra 3 secondi...`)
      setTimeout(() => start().catch((e) => log.error(e)), 3000)
    }
  })

  sock.ev.on('messages.upsert', async ({ messages, type }) => {
    if (type !== 'notify') return // ignora la sincronizzazione dello storico
    for (const msg of messages) {
      try {
        await handleMessage(sock, msg)
      } catch (e) {
        log.error('Errore nella gestione del messaggio:', e.message)
      }
    }
  })
}

async function handleMessage(sock, msg) {
  const jid = msg.key.remoteJid
  if (!msg.message || msg.key.fromMe) return // niente eco dei propri messaggi (evita loop)
  if (!jid || isJidBroadcast(jid) || isJidNewsletter(jid)) return // stati, liste broadcast, canali
  if (isJidGroup(jid) && !config.replyInGroups) return

  const content = unwrap(msg.message)
  if (content?.protocolMessage || content?.reactionMessage || content?.pollUpdateMessage) return

  const sender = await resolveSenderNumber(sock, msg)
  const name = msg.pushName || '?'
  const allowed = config.allowAll || config.allowedSenders.has(sender)

  if (!allowed) {
    log.info(`Ignorato messaggio da ${sender} (${name})`)
    return
  }

  await sleep(config.replyDelayMs)

  const text = extractText(content)
  if (text) {
    await sock.sendMessage(jid, { text })
    log.info(`Eco testo a ${sender} (${name}): ${text.slice(0, 80)}`)
  } else if (config.echoMedia) {
    // Immagini, audio, video, sticker, documenti, posizione, contatti...
    await sock.sendMessage(jid, { forward: msg })
    log.info(`Eco contenuto (${Object.keys(content || {})[0]}) a ${sender} (${name})`)
  } else {
    log.info(`Messaggio non testuale da ${sender} ignorato (echoMedia = false)`)
  }
}

process.on('SIGINT', () => { log.info('Arresto.'); process.exit(0) })
process.on('SIGTERM', () => { log.info('Arresto.'); process.exit(0) })

start().catch((e) => {
  log.error(e)
  process.exit(1)
})
