// WhatsApp Linked Device bridge (Baileys) -> VisionClaw router, for a dedicated secondary account; only the primary number can trigger it.
const fs = require('fs');
const path = require('path');
const http = require('http');
const https = require('https');

// POST FormData via http.request (avoids undici's 300s headersTimeout in global fetch).
const LONG_TIMEOUT_MS = 1_200_000; // 20 minutes
async function postForm(url, form, timeoutMs = LONG_TIMEOUT_MS) {
  const encoded = new Response(form);
  const ctype = encoded.headers.get('content-type');
  const buf = Buffer.from(await encoded.arrayBuffer());
  const u = new URL(url);
  const lib = u.protocol === 'https:' ? https : http;
  return new Promise((resolve, reject) => {
    const req = lib.request(u, {
      method: 'POST',
      headers: { 'content-type': ctype, 'content-length': buf.length },
    }, (res) => {
      const parts = [];
      res.on('data', (c) => parts.push(c));
      res.on('end', () => {
        const text = Buffer.concat(parts).toString('utf8');
        const status = res.statusCode || 0;
        resolve({ status, ok: status >= 200 && status < 300, text: async () => text,
          json: async () => JSON.parse(text) });
      });
      res.on('error', reject);
    });
    req.setTimeout(timeoutMs, () => req.destroy(new Error(`timeout after ${timeoutMs / 1000}s`)));
    req.on('error', reject);
    req.end(buf);
  });
}

const ROUTER_URL = process.env.VISIONCLAW_URL || 'http://127.0.0.1:8000/visionclaw/webhook';
const AUTH_DIR = path.join(__dirname, 'wa_auth');
const MEDIA_DIR = '/tmp/visionclaw_media';
const QR_PNG = path.join(__dirname, 'qr.png');
const PRIMARY_JID = process.env.WA_PRIMARY_JID || '14164022641@s.whatsapp.net';
// Personal number may arrive as phone JID or LID (157475059847180@lid).
const ALLOWED_JIDS = new Set([PRIMARY_JID, '157475059847180@lid',
  ...(process.env.WA_ALLOWED_JIDS || '').split(',').map((s) => s.trim()).filter(Boolean)]);
const MEDIA_TTL_MS = 10 * 1000; // auto-describe captionless photo/video after 10s
const PROMPT_TTL_MS = 60000; // wait up to 60s for media after explicit visual-reference phrase
const TRANSCRIBE_URL = process.env.VISIONCLAW_TRANSCRIBE_URL || new URL('/transcribe', ROUTER_URL).href;
const VISUAL_REF_PHRASES = ['from the photo', 'from the image', 'in the following photo', 'in the following image',
  'the following photo', 'the following image', 'from this photo', 'from this image', 'in this photo', 'in this image',
  'in the photo', 'in the image', 'attached photo', 'attached image'];
const normalizeText = (t) => (t || '').toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, ' ').replace(/\s+/g, ' ').trim();
const hasVisualRef = (t) => { const n = ` ${normalizeText(t)} `; return VISUAL_REF_PHRASES.some((p) => n.includes(` ${p} `)); };
const pendingPrompts = new Map();
const DEFAULT_MEDIA_PROMPT = 'Describe what is shown in this image or video concisely and highlight anything important or actionable';
const mediaCache = new Map(); // sender jid -> { field, buf, mime, name, ts }

const CHUNK_MAX = 110;
const CHUNK_DELAY_MS = 2500;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Sentence split: only on . ! ? followed by whitespace or end-of-string; never inside
// decimals (60.0, M2.5) or file paths / extensions (part.step, /TestCAD/x.stl).
function splitSentences(text) {
  const out = [];
  let start = 0;
  for (let i = 0; i < text.length; i++) {
    if (!'.!?'.includes(text[i])) continue;
    let j = i;
    while (j + 1 < text.length && '.!?'.includes(text[j + 1])) j++;
    while (j + 1 < text.length && `"')]`.includes(text[j + 1])) j++;
    const next = text[j + 1];
    if (next !== undefined && !/\s/.test(next)) { i = j; continue; } // e.g. 60.0, .step, part.stl
    const seg = text.slice(start, j + 1).trim();
    if (seg) out.push(seg);
    start = j + 1;
    i = j;
  }
  const rest = text.slice(start).trim();
  if (rest) out.push(rest);
  return out.length ? out : [text];
}

// Split text into one message per sentence; sentences longer than max are split at word boundaries (then hard cuts).
function splitReply(text, max = CHUNK_MAX) {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (!clean) return [];
  const sentences = splitSentences(clean);
  const pieces = [];
  for (const s of sentences) {
    if (s.length <= max) { pieces.push(s); continue; }
    let cur = '';
    for (let w of s.split(' ')) {
      while (w.length > max) { if (cur) { pieces.push(cur); cur = ''; } pieces.push(w.slice(0, max)); w = w.slice(max); }
      if (!w) continue;
      if (cur && (cur + ' ' + w).length > max) { pieces.push(cur); cur = w; } else cur = cur ? cur + ' ' + w : w;
    }
    if (cur) pieces.push(cur);
  }
  return pieces;
}

fs.mkdirSync(MEDIA_DIR, { recursive: true });

(async () => {
  const baileys = await import('@whiskeysockets/baileys');
  const makeWASocket = baileys.default?.default || baileys.default || baileys.makeWASocket;
  const { useMultiFileAuthState, DisconnectReason, downloadMediaMessage,
          fetchLatestBaileysVersion, jidNormalizedUser } = baileys;
  const qrTerm = require('qrcode-terminal');
  const QRCode = require('qrcode');
  const logger = require('pino')({ level: process.env.WA_LOG_LEVEL || 'warn' });

  const sentIds = new Set(); // ids of our own replies (extra loop guard)

  async function start() {
    const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
    let version;
    try { ({ version } = await fetchLatestBaileysVersion()); } catch {}
    const sock = makeWASocket({ auth: state, logger, version, browser: ['VisionClaw', 'Chrome', '1.0'] });
    sock.ev.on('creds.update', saveCreds);

    sock.ev.on('connection.update', async ({ connection, lastDisconnect, qr }) => {
      if (qr) {
        console.log('\nScan with iPhone WhatsApp > Settings > Linked Devices > Link a Device:\n');
        qrTerm.generate(qr, { small: true });
        await QRCode.toFile(QR_PNG, qr, { width: 400 }).catch(() => {});
        console.log(`QR also saved to ${QR_PNG}`);
      }
      if (connection === 'open') {
        try { fs.unlinkSync(QR_PNG); } catch {}
        console.log(`Connected as ${sock.user.id}${sock.user.lid ? ' / ' + sock.user.lid : ''}`);
      }
      if (connection === 'close') {
        const code = lastDisconnect?.error?.output?.statusCode;
        if (code === DisconnectReason.loggedOut) {
          console.log('Logged out. Delete ./wa_auth and restart to re-link.');
          process.exit(1);
        }
        console.log(`Connection closed (${code}), reconnecting...`);
        setTimeout(start, 2000);
      }
    });

    sock.ev.on('messages.upsert', async ({ messages, type }) => {
      if (type !== 'notify') return;
      for (const msg of messages) {
        try { await handle(msg); } catch (e) { console.error('handle error:', e.message); }
      }
    });

    async function handle(msg) {
      const jid = msg.key.remoteJid;
      if (!jid) return;
      // Sender may arrive as a LID; check the phone-number alternates too.
      const candidates = [jid, msg.key.remoteJidAlt, msg.key.senderPn, msg.key.senderLid,
                          msg.key.participant, msg.key.participantAlt]
        .filter(Boolean).map((j) => jidNormalizedUser(j));
      const allowed = candidates.some((c) => ALLOWED_JIDS.has(c));
      const preview = (msg.message?.conversation || msg.message?.extendedTextMessage?.text || '')
        .slice(0, 60);
      console.log(`[incoming] id=${msg.key.id} remoteJid=${jid} fromMe=${!!msg.key.fromMe} ` +
        `candidates=${JSON.stringify(candidates)} allowed=${allowed} ` +
        `types=${Object.keys(msg.message || {}).join(',')} text=${JSON.stringify(preview)}`);
      if (jid.endsWith('@g.us') || jid.endsWith('@broadcast') || jid.endsWith('@newsletter')) return;
      if (sentIds.has(msg.key.id)) { console.log('[incoming] skip: own bot reply'); return; }
      // Bridge is linked to the WhatsApp Business account; only incoming messages
      // (fromMe == false) from the personal number are handled.
      if (msg.key.fromMe) return;
      if (!allowed) { console.log(`[incoming] ignored: sender not allowed`); return; }
      let m = msg.message;
      if (!m) return;
      m = m.ephemeralMessage?.message || m.viewOnceMessage?.message || m.viewOnceMessageV2?.message || m;

      let text = (m.conversation || m.extendedTextMessage?.text ||
                    m.imageMessage?.caption || m.videoMessage?.caption || '').trim();

      let field = null, ext = null, mime = null;
      if (m.audioMessage) { field = 'audio'; ext = 'ogg'; mime = 'audio/ogg'; }
      else if (m.imageMessage) { field = 'image'; ext = 'jpg'; mime = 'image/jpeg'; }
      else if (m.videoMessage) { field = 'video'; ext = 'mp4'; mime = 'video/mp4'; }
      if (!text && !field) return;

      let media = null;
      if (field) {
        const buf = await downloadMediaMessage({ ...msg, message: m }, 'buffer', {},
          { logger, reuploadRequest: sock.updateMediaMessage });
        const file = path.join(MEDIA_DIR, `${Date.now()}_${msg.key.id}.${ext}`);
        fs.writeFileSync(file, buf);
        media = { field, buf, mime, name: path.basename(file), ts: Date.now() };
        console.log(`saved ${field}: ${file}`);
      }

      // Photo/video (captioned or not): if a voice-note/visual-reference prompt is pending, pair them now.
      if (media && media.field !== 'audio') {
        const pending = pendingPrompts.get(jid);
        if (pending) {
          clearTimeout(pending.timer);
          pendingPrompts.delete(jid);
          console.log(`pairing pending prompt with ${media.field} for ${jid}`);
          await route(jid, [pending.text, text].filter(Boolean).join(' ') || null, media, pending.audio, msg);
          return;
        }
      }
      // Photo/video without caption: cache it, wait 10s for a follow-up question.
      if (media && media.field !== 'audio' && !text) {
        const prev = mediaCache.get(jid);
        if (prev?.timer) clearTimeout(prev.timer);
        media.msg = msg;
        media.timer = setTimeout(() => {
          if (mediaCache.get(jid) !== media) return;
          mediaCache.delete(jid);
          console.log(`no follow-up for ${jid} in ${MEDIA_TTL_MS / 1000}s; flushing ${media.field} with default prompt`);
          route(jid, DEFAULT_MEDIA_PROMPT, media, null, media.msg)
            .catch((e) => console.error('flush error:', e.message));
        }, MEDIA_TTL_MS);
        mediaCache.set(jid, media);
        console.log(`cached ${media.field} for ${jid} (${MEDIA_TTL_MS / 1000}s)`);
        return;
      }

      const cached = mediaCache.get(jid);
      if (cached?.timer) clearTimeout(cached.timer);
      mediaCache.delete(jid);
      const visual = (media && media.field !== 'audio') ? media : (cached || null);
      let audioMedia = media && media.field === 'audio' ? media : null;
      // Standalone voice note: transcribe immediately so it dispatches as text with zero delay.
      if (audioMedia) {
        try {
          const tf = new FormData();
          tf.append('audio', new Blob([audioMedia.buf], { type: audioMedia.mime }), audioMedia.name);
          const tr = await postForm(TRANSCRIBE_URL, tf);
          const tb = await tr.json().catch(() => ({}));
          const spoken = tr.ok ? (tb.text || '').trim() : '';
          console.log(`transcribe response (${tr.status}): ${JSON.stringify(spoken)} | normalized: ${JSON.stringify(normalizeText(spoken))}`);
          if (spoken) {
            console.log(`transcribed voice note: ${JSON.stringify(spoken.slice(0, 80))}`);
            text = [text, spoken].filter(Boolean).join(' ');
            audioMedia = null; media = null;
          }
        } catch (e) { console.error('transcribe error:', e.message); }
      }
      // Hold 60s for incoming media ONLY when text/transcribed voice explicitly references a photo/image.
      if (!visual && text && hasVisualRef(text)) {
        const prev = pendingPrompts.get(jid);
        if (prev) {
          clearTimeout(prev.timer);
          pendingPrompts.delete(jid);
          route(jid, prev.text, null, prev.audio, prev.msg).catch((e) => console.error('flush error:', e.message));
        }
        const entry = { text, audio: audioMedia, msg };
        entry.timer = setTimeout(() => {
          if (pendingPrompts.get(jid) !== entry) return;
          pendingPrompts.delete(jid);
          console.log(`no media for ${jid} in ${PROMPT_TTL_MS / 1000}s; flushing ${entry.audio ? 'audio' : 'text'}-only prompt`);
          route(jid, entry.text, null, entry.audio, entry.msg).catch((e) => console.error('flush error:', e.message));
        }, PROMPT_TTL_MS);
        pendingPrompts.set(jid, entry);
        console.log(`holding visual-reference prompt for ${jid} (${PROMPT_TTL_MS / 1000}s)`);
        return;
      }
      await route(jid, text, visual, media && media.field === 'audio' ? media : null, msg);
    }

    async function route(jid, text, visual, audio, quoted) {
      const form = new FormData();
      if (text) form.append('transcript', text);
      for (const f of [visual, audio]) {
        if (f) form.append(f.field, new Blob([f.buf], { type: f.mime }), f.name);
      }
      console.log(`-> router: ${text ? JSON.stringify(text.slice(0, 80)) : ''} ` +
        `${[visual?.field, audio ? 'audio' : null].filter(Boolean).join('+')}`);
      await sock.sendPresenceUpdate('composing', jid).catch(() => {});

      let reply, imagePath;
      try {
        const res = await postForm(ROUTER_URL, form);
        const body = await res.json().catch(() => ({}));
        reply = res.ok ? (body.tts_reply || body.reply || '').trim() : `router error ${res.status}`;
        imagePath = res.ok ? body.image_path : undefined;
      } catch (e) { reply = `router unreachable: ${e.message}`; }
      await sock.sendPresenceUpdate('paused', jid).catch(() => {});
      if (!reply) return;
      const chunks = splitReply(reply);
      for (let i = 0; i < chunks.length; i++) {
        if (i > 0) await sleep(CHUNK_DELAY_MS);
        const sent = await sock.sendMessage(jid, { text: chunks[i] });
        if (sent?.key?.id) sentIds.add(sent.key.id);
        console.log(`<- reply ${i + 1}/${chunks.length}: ${chunks[i]}`);
      }
      if (imagePath && fs.existsSync(imagePath)) {
        try {
          const sentImg = await sock.sendMessage(jid, { image: fs.readFileSync(imagePath) });
          if (sentImg?.key?.id) sentIds.add(sentImg.key.id);
          console.log(`<- image: ${imagePath}`);
        } catch (e) { console.log(`image send failed: ${e.message}`); }
      }
    }
  }
  start();
})();
