"""Simulated VisionClaw glasses traffic against the running bridge on :8000."""
import os, subprocess
from pathlib import Path

import httpx, pytest
from PIL import Image, ImageDraw, ImageFont

from visionclaw_router import ffmpeg_exe, AGENT_WORKDIR

URL = "http://127.0.0.1:8000"
IMG, VID = Path("/tmp/sim_screen.jpg"), Path("/tmp/sim_clip.mp4")


@pytest.fixture(scope="session", autouse=True)
def sim_media():
    im = Image.new("RGB", (1024, 300), "black")
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("DejaVuSansMono.ttf", 32)
    except OSError:
        font = ImageFont.load_default(size=32)
    d.text((20, 40), "$ python app.py", fill="white", font=font)
    d.text((20, 120), "Error: ConnectionRefusedError on port 5432", fill="red", font=font)
    im.save(IMG, quality=95)
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=duration=2:size=640x360:rate=25", "-pix_fmt", "yuv420p", str(VID)],
                   check=True)
    assert IMG.exists() and VID.exists()


def post(data, files=None, timeout=120):
    r = httpx.post(f"{URL}/visionclaw/webhook", data=data, files=files, timeout=timeout)
    assert r.status_code == 200, r.text
    body = r.json()
    print(body)
    return body


def test_a_voice_only():
    b = post({"transcript": "What is the current population of Krakow?"})
    assert b["route_used"] == "gemini_search"


def test_b_photo():
    with IMG.open("rb") as f:
        b = post({"transcript": "What error is shown on my monitor?"},
                 {"image": ("sim_screen.jpg", f, "image/jpeg")})
    assert b["route_used"] == "gemini_vision"


def test_c_video():
    with VID.open("rb") as f:
        b = post({"transcript": "Summarize what happens in this clip"},
                 {"video": ("sim_clip.mp4", f, "video/mp4")})
    assert b["route_used"] == "gemini_vision"


def test_d_agent():
    target = Path(AGENT_WORKDIR) / "hello_glasses.txt"
    target.unlink(missing_ok=True)
    b = post({"transcript": "Agent, create a hello_glasses.txt file in the current directory "
                            "confirming this test passed"}, timeout=1000)
    assert b["route_used"] == "computer_cli"
    assert target.exists(), f"{target} not created"


# ---------------- WhatsApp Cloud API webhook ----------------
# Media/reply tests need the bridge started with a mock Graph API, e.g.:
#   WHATSAPP_GRAPH_BASE=http://127.0.0.1:8001 WHATSAPP_ACCESS_TOKEN=test \
#   WHATSAPP_PHONE_NUMBER_ID=12345 ./restart.sh
import json, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GRAPH_PORT = 8001
SENT: list[dict] = []
MEDIA_FILES = {"img1": (IMG, "image/jpeg"), "img2": (IMG, "image/jpeg"),
               "aud1": (Path("/tmp/sim_voice.ogg"), "audio/ogg")}


class _Graph(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, code, body, ctype="application/json"):
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        key = self.path.strip("/").split("/")[-1]
        if self.path.startswith("/file/") and key in MEDIA_FILES:
            p, mime = MEDIA_FILES[key]
            return self._send(200, p.read_bytes(), mime)
        if key in MEDIA_FILES:
            return self._send(200, json.dumps({"url": f"http://127.0.0.1:{GRAPH_PORT}/file/{key}",
                                               "mime_type": MEDIA_FILES[key][1]}).encode())
        self._send(404, b"{}")

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        SENT.append(json.loads(self.rfile.read(n)))
        self._send(200, b'{"messages":[{"id":"wamid.x"}]}')


@pytest.fixture(scope="module")
def graph():
    Path("/tmp/sim_voice.ogg").unlink(missing_ok=True)
    # Synthesize a spoken-ish clip if espeak exists, otherwise a tone (transcript may be empty).
    if subprocess.run(["which", "espeak-ng"], capture_output=True).returncode == 0:
        subprocess.run(["espeak-ng", "-w", "/tmp/sim_voice.wav", "What is the capital of Poland?"], check=True)
        src = ["-i", "/tmp/sim_voice.wav"]
    else:
        src = ["-f", "lavfi", "-i", "sine=frequency=440:duration=1"]
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", *src, "-c:a", "libopus",
                    "/tmp/sim_voice.ogg"], check=True)
    srv = ThreadingHTTPServer(("127.0.0.1", GRAPH_PORT), _Graph)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield
    srv.shutdown()


def wa_payload(msg: dict) -> dict:
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{
        "field": "messages", "value": {"messaging_product": "whatsapp",
                                       "metadata": {"phone_number_id": "12345"},
                                       "messages": [{"from": "48500111222", "id": "wamid.in",
                                                     "timestamp": str(int(time.time())), **msg}]}}]}]}


def wa_post(msg: dict):
    t0 = time.time()
    r = httpx.post(f"{URL}/whatsapp/webhook", json=wa_payload(msg), timeout=10)
    assert r.status_code == 200 and r.text == "OK"
    assert time.time() - t0 < 2, "webhook must ack immediately"


def wa_wait(pred, timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        log = httpx.get(f"{URL}/whatsapp/debug").json()["log"]
        hit = [e for e in log if pred(e)]
        if hit:
            print(hit[-1]); return hit[-1]
        time.sleep(1)
    raise AssertionError("no matching WhatsApp result")


def test_wa_verify():
    ok = httpx.get(f"{URL}/whatsapp/webhook", params={"hub.mode": "subscribe",
                   "hub.verify_token": "visionclaw_verify_123", "hub.challenge": "CH4LL3NGE"})
    assert ok.status_code == 200 and ok.text == "CH4LL3NGE"
    bad = httpx.get(f"{URL}/whatsapp/webhook", params={"hub.mode": "subscribe",
                    "hub.verify_token": "wrong", "hub.challenge": "x"})
    assert bad.status_code == 403


def test_wa_text(graph):
    wa_post({"type": "text", "text": {"body": "What is the tallest mountain in Poland?"}})
    e = wa_wait(lambda e: e.get("transcript") == "What is the tallest mountain in Poland?")
    assert e["route_used"] == "gemini_search"


def test_wa_image_caption(graph):
    wa_post({"type": "image", "image": {"id": "img1", "caption": "What error is on this screen?"}})
    e = wa_wait(lambda e: e.get("transcript") == "What error is on this screen?")
    assert e["route_used"] == "gemini_vision" and e["media"]


def test_wa_image_then_text(graph):
    wa_post({"type": "image", "image": {"id": "img2"}})
    wa_wait(lambda e: "cached_media" in e)
    wa_post({"type": "text", "text": {"body": "Which port is mentioned here?"}})
    e = wa_wait(lambda e: e.get("transcript") == "Which port is mentioned here?")
    assert e["route_used"] == "gemini_vision" and e["media"]


def test_wa_voice(graph):
    wa_post({"type": "audio", "audio": {"id": "aud1", "voice": True}})
    # With espeak-ng: real speech is transcribed and routed. Without it: a tone is
    # downloaded + transcribed to "" and skipped (still proves the audio pipeline).
    e = wa_wait(lambda e: e.get("type") == "audio" or "capital" in e.get("transcript", "").lower()
                or "error" in e)
    assert "error" not in e, e


def test_wa_replies_sent(graph):
    assert any(m.get("to") == "48500111222" and m["text"]["body"] for m in SENT)
