#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

# Load secrets from ~/.bashrc when not already in the environment
for var in GEMINI_API_KEY WHATSAPP_VERIFY_TOKEN WHATSAPP_ACCESS_TOKEN WHATSAPP_PHONE_NUMBER_ID NTFY_TOPIC; do
  if [ -z "${!var:-}" ]; then
    val="$(bash -ic "printf %s \"\${$var:-}\"" 2>/dev/null || true)"
    if [ -n "$val" ]; then
      export "$var=$val"
    fi
  fi
done
export WHATSAPP_VERIFY_TOKEN="${WHATSAPP_VERIFY_TOKEN:-visionclaw_verify_123}"

USER_LIVEKIT_URL="${LIVEKIT_URL:-}"
export LIVEKIT_URL="${LIVEKIT_URL:-wss://tars.tail4f5325.ts.net:8443}"

# Stop existing processes
for p in $(ps -eo pid,args | awk '$2 ~ /python/ && /uvicorn visionclaw_router:app/ {print $1}'); do
  kill "$p" 2>/dev/null || true
done
for p in $(ps -eo pid,args | awk '$2 ~ /python/ && /livekit_agent\.py/ {print $1}'); do
  kill "$p" 2>/dev/null || true
done
for p in $(ps -eo pid,args | awk '/livekit-server/ && !/awk/ {print $1}'); do
  kill "$p" 2>/dev/null || true
done
sleep 1

# Start local livekit-server unless using an external LiveKit Cloud URL
if [ -z "$USER_LIVEKIT_URL" ] || [ "$USER_LIVEKIT_URL" = "wss://tars.tail4f5325.ts.net:8443" ]; then
  export LIVEKIT_LOCAL_URL="${LIVEKIT_LOCAL_URL:-ws://127.0.0.1:7880}"
  if [ -x "./bin/livekit-server" ]; then
    setsid nohup ./bin/livekit-server --dev --bind 0.0.0.0 --node-ip 100.81.79.115 > /tmp/visionclaw_livekit.log 2>&1 < /dev/null &
    echo $! > /tmp/visionclaw_livekit.pid
    for _ in $(seq 1 20); do
      if curl -fsS http://127.0.0.1:7880 >/dev/null 2>&1; then
        break
      fi
      sleep 0.5
    done
  fi
fi

# Start FastAPI bridge
setsid nohup .venv/bin/uvicorn visionclaw_router:app --host 0.0.0.0 --port 8000 > /tmp/visionclaw_uvicorn.log 2>&1 < /dev/null &
echo $! > /tmp/visionclaw_uvicorn.pid
for _ in $(seq 1 20); do
  if curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

# Start LiveKit participant worker
setsid nohup .venv/bin/python livekit_agent.py > /tmp/visionclaw_livekit_agent.log 2>&1 < /dev/null &
echo $! > /tmp/visionclaw_livekit_agent.pid

# Start WhatsApp Linked Device bridge (Baileys, self-chat)
export WA_PRIMARY_JID="${WA_PRIMARY_JID:-14164022641@s.whatsapp.net}"
export WA_ALLOWED_JIDS="${WA_ALLOWED_JIDS:-14164022641@s.whatsapp.net,157475059847180@lid}"
for p in $(ps -eo pid,args | awk '$2 ~ /node/ && /whatsapp_baileys_bridge\.js/ {print $1}'); do
  kill "$p" 2>/dev/null || true
done
setsid nohup node whatsapp_baileys_bridge.js > /tmp/visionclaw_whatsapp.log 2>&1 < /dev/null &
echo $! > /tmp/visionclaw_whatsapp.pid
if [ ! -f wa_auth/creds.json ] || ! grep -q '"me"' wa_auth/creds.json 2>/dev/null; then
  for _ in $(seq 1 30); do grep -q "QR also saved" /tmp/visionclaw_whatsapp.log 2>/dev/null && break; sleep 0.5; done
  cat /tmp/visionclaw_whatsapp.log
  echo "WhatsApp QR: $(pwd)/qr.png  (log: /tmp/visionclaw_whatsapp.log)"
fi
