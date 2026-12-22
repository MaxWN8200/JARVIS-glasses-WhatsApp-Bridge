#!/usr/bin/env bash
set -euo pipefail
pkill -f "uvicorn|whatsapp_baileys_bridge|livekit" 2>/dev/null || true
echo "JARVIS WhatsApp Bridge and router stopped."
