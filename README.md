# VisionClaw Perplexity Bridge

A voice/vision assistant bridge for Ray-Ban Meta glasses. Requests arrive by WhatsApp (sent hands-free from the glasses) or from the VisionClaw phone app over LiveKit, are routed through a 3-tier credit-saving router, and answered with short, TTS-friendly replies.

## Architecture

```
Ray-Ban Meta glasses ──"Hey Meta, send a WhatsApp…"──▶ WhatsApp (self-chat)
                                                          │
                              whatsapp_baileys_bridge.js  (Baileys linked device, Node)
                                                          │  POST /visionclaw/webhook
VisionClaw iOS/Android ──LiveKit (WebRTC over Tailscale)──▶ livekit_agent.py
                                                          │  (Whisper STT, edge-tts)
                                                          ▼
                              visionclaw_router.py  (FastAPI, port 8000)
                                ├─ Tier 1: Gemini + Google Search grounding  (text)
                                ├─ Tier 2: Gemini vision                     (image/video)
                                └─ Tier 3: Perplexity Computer CLI           (wake word)
```

| File | Role |
|------|------|
| `visionclaw_router.py` | FastAPI app: `/visionclaw/webhook`, OpenClaw-compatible `/v1/chat/completions` and `/tools/invoke`, `/livekit-token`, `/health`, plus legacy WhatsApp Cloud API webhook (`/whatsapp/webhook`). |
| `livekit_agent.py` | LiveKit participant: receives audio/video from the VisionClaw app, transcribes with faster-whisper, calls the router, speaks replies with edge-tts. |
| `whatsapp_baileys_bridge.js` | WhatsApp linked-device bridge (Baileys). Listens to allowed JIDs (self-chat), forwards text/voice/images to the router, sends replies back. |
| `restart.sh` | Stops and restarts livekit-server, uvicorn, the LiveKit agent and the WhatsApp bridge. |
| `test_simulator.py` | pytest end-to-end tests against a running bridge. |

## 3-tier credit-saving routing

`route_request()` picks the cheapest tier that can answer:

1. `gemini_search` – plain questions go to Gemini with Google Search grounding (falls back to no-search on a 429/quota error).
2. `gemini_vision` – requests with an image or video go to Gemini multimodal.
3. `computer_cli` – only when a wake word is present (`agent`, `computer`, `antigravity`, `workspace`, `repo`, `build`, `fix`, `code`) is the request sent to `perplexity computer exec --device here`, which runs an agent on this machine. This is the only tier that spends Perplexity Computer credits.

All replies pass through `clean_tts()`: URLs, citation markers and markdown are removed and the answer is cut to 3 sentences.

## 110-character TTS chunking

The glasses read incoming WhatsApp messages aloud and cut off long ones. The bridge's `splitReply()` sends one message per sentence, and splits any sentence longer than `CHUNK_MAX = 110` characters at word boundaries (hard-cutting single overlong words), so each message is read in full.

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

On first run, scan `qr.png` (or the terminal QR) from WhatsApp > Linked devices. The session is stored in `wa_auth/` (ignored by git; treat it as a secret).

### Environment variables

| Variable | Purpose |
|----------|---------|
| `GEMINI_API_KEY` | Gemini tiers (required) |
| `VISIONCLAW_GEMINI_MODEL`, `VISIONCLAW_GEMINI_SEARCH=0` | Model override / disable search grounding |
| `VISIONCLAW_AGENT_DIR` | Working directory for Computer CLI tasks |
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | LiveKit server (defaults to local `--dev` server) |
| `WA_PRIMARY_JID`, `WA_ALLOWED_JIDS` | WhatsApp chats the bridge answers |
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
