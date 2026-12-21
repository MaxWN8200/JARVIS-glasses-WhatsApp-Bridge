# JARVIS Glasses WhatsApp Bridge

A WhatsApp assistant bridge for Ray-Ban Meta glasses. A Baileys linked device on a dedicated WhatsApp Business account listens for incoming messages (`fromMe == false`) from the owner's personal number only (phone JID or `@lid`). Text, voice notes, photos and videos are forwarded to `visionclaw_router.py`, which routes them through a 3-tier router, and the reply is sent back as short single-sentence messages the glasses can read aloud.

## Architecture

```
Ray-Ban Meta glasses --"Hey Meta, send a WhatsApp..."--> personal WhatsApp number
                                                           |  message to Business account
                              whatsapp_baileys_bridge.js  (Baileys linked device on the Business account)
                                - accepts only fromMe == false from WA_PRIMARY_JID / WA_ALLOWED_JIDS
                                - captionless photo/video: waits 5 s for a question, then auto-describes
                                - replies: one sentence per message, CHUNK_MAX = 110, CHUNK_DELAY_MS = 2500
                                                           |  POST /visionclaw/webhook
                              visionclaw_router.py  (FastAPI, port 8000)
                                |- Tier 1: computer_cli   Perplexity Computer CLI (wake word)
                                |- Tier 2: gemini_vision  Gemini multimodal (image/video)
                                '- Tier 3: gemini_search  Gemini + Google Search grounding (text)
```

| File | Role |
|------|------|
| `whatsapp_baileys_bridge.js` | WhatsApp linked-device bridge (Baileys). Filters to incoming messages from the personal number, handles media and the 5-second auto-describe timer, chunks and sends replies. |
| `visionclaw_router.py` | FastAPI router: `/visionclaw/webhook`, `/health`, plus OpenClaw-compatible and LiveKit endpoints shared with the VisionClaw build. |
| `livekit_agent.py` | Optional LiveKit voice path for the VisionClaw phone app (shared with JARVIS-glasses-VisionClaw-Bridge). |
| `restart.sh` | Restarts the router, the WhatsApp bridge and optional LiveKit services. |
| `test_simulator.py` | pytest end-to-end tests against a running router. |

## 3-tier routing

`route_request()` picks the tier per request:

1. `computer_cli` - when a wake word is present (`agent`, `computer`, `antigravity`, `workspace`, `repo`, `build`, `fix`, `code`), the request goes to `perplexity computer exec --device here`. This is the only tier that spends Perplexity Computer credits.
2. `gemini_vision` - requests with an image or video go to Gemini multimodal.
3. `gemini_search` - all other questions go to Gemini with Google Search grounding (falls back to no-search on a 429/quota error).

All replies pass through `clean_tts()`: URLs, citation markers and markdown are removed and the answer is cut to 3 sentences.

## 110-character TTS chunking

The glasses read incoming WhatsApp messages aloud and cut off long ones. The bridge's `splitReply()` sends one message per sentence, and splits any sentence longer than `CHUNK_MAX = 110` characters at word boundaries (hard-cutting single overlong words), and waits `CHUNK_DELAY_MS = 2500` ms between messages, so each one is read in full.

## Setup

Requirements: Linux/WSL, Python 3.10+, Node 18+, ffmpeg (or bundled `imageio-ffmpeg`), the [Perplexity CLI](https://www.perplexity.ai) logged in, a Gemini API key, and Tailscale if you use the phone app remotely.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
npm install

# livekit-server binary for the VisionClaw app path
mkdir -p bin && curl -sSL https://get.livekit.io | bash   # then copy livekit-server into bin/

export GEMINI_API_KEY=...          # put in ~/.bashrc or .env (never commit)
export WA_PRIMARY_JID=<number>@s.whatsapp.net
export WA_ALLOWED_JIDS=<number>@s.whatsapp.net,<lid>@lid
./restart.sh
```

On first run, scan `qr.png` (or the terminal QR) with the WhatsApp Business app > Linked devices. The session is stored in `wa_auth/` (ignored by git; treat it as a secret).

### Environment variables

| Variable | Purpose |
|----------|---------|
| `GEMINI_API_KEY` | Gemini tiers (required) |
| `VISIONCLAW_GEMINI_MODEL`, `VISIONCLAW_GEMINI_SEARCH=0` | Model override / disable search grounding |
| `VISIONCLAW_AGENT_DIR` | Working directory for Computer CLI tasks |
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | LiveKit server (defaults to local `--dev` server) |
| `WA_PRIMARY_JID`, `WA_ALLOWED_JIDS` | Personal number (phone JID and LID) allowed to send requests |
| `VISIONCLAW_URL` | Router URL used by the WhatsApp bridge |
| `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN` | Optional legacy WhatsApp Cloud API webhook |

### Logs and health

```bash
curl http://127.0.0.1:8000/health
tail -f /tmp/visionclaw_uvicorn.log /tmp/visionclaw_whatsapp.log /tmp/visionclaw_livekit_agent.log
```

### Tests

```bash
.venv/bin/pytest -v test_simulator.py
```
