"""Lightweight LiveKit participant worker for VisionClaw.

Watches active LiveKit rooms, joins as `agent-visionclaw`, listens to
transcribed voice (via local faster-whisper through the FastAPI bridge) and
latest camera frames, routes through the 3-tier router on :8000, updates
`lk.agent.state`, publishes `lk.transcription` captions, and optionally speaks
replies via local espeak/espeak-ng if installed.
"""
import asyncio
import io
import logging
import os
import wave
from pathlib import Path
from typing import Optional

import av
import edge_tts
import httpx
import numpy as np
from livekit import api, rtc
from PIL import Image

logging.basicConfig(level=logging.INFO, format="%(asctime)s [livekit-agent] %(message)s")
log = logging.getLogger("livekit-agent")

LIVEKIT_API_KEY = os.environ.get("LIVEKIT_API_KEY", "devkey")
LIVEKIT_API_SECRET = os.environ.get("LIVEKIT_API_SECRET", "secret")
LIVEKIT_LOCAL_URL = os.environ.get("LIVEKIT_LOCAL_URL") or os.environ.get("LIVEKIT_URL", "ws://127.0.0.1:7880")
LIVEKIT_HTTP_URL = (
    LIVEKIT_LOCAL_URL.replace("wss://", "https://").replace("ws://", "http://")
)
BRIDGE_URL = os.environ.get("VISIONCLAW_BRIDGE_URL", "http://127.0.0.1:8000")
AGENT_IDENTITY = "agent-visionclaw"
SAMPLE_RATE = 16000
SPEECH_RMS_THRESHOLD = float(os.environ.get("VISIONCLAW_VAD_RMS", "450"))
END_SILENCE_SEC = float(os.environ.get("VISIONCLAW_END_SILENCE_SEC", "1.1"))
MIN_UTTERANCE_SEC = 0.45
MAX_UTTERANCE_SEC = 15.0
TTS_SAMPLE_RATE = 24000
TTS_VOICE = os.environ.get("VISIONCLAW_TTS_VOICE", "en-US-AriaNeural")


def _mint_agent_token(room_name: str) -> str:
    return (
        api.AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
        .with_identity(AGENT_IDENTITY)
        .with_name("VisionClaw Bridge")
        .with_kind("agent")
        .with_attributes({"lk.agent.state": "listening"})
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
                can_update_own_metadata=True,
                agent=True,
            )
        )
        .to_jwt()
    )


def _pcm_to_wav_bytes(pcm_int16: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_int16)
    return buf.getvalue()


def _frame_to_jpeg(frame: rtc.VideoFrame) -> Optional[bytes]:
    try:
        rgba = frame.convert(rtc.VideoBufferType.RGBA)
        img = Image.frombytes("RGBA", (rgba.width, rgba.height), rgba.data.tobytes()).convert("RGB")
        img.thumbnail((1024, 1024))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=80)
        return out.getvalue()
    except Exception as exc:
        log.warning("frame conversion failed: %s", exc)
        return None


async def _synthesize_pcm(text: str, sample_rate: int = TTS_SAMPLE_RATE) -> Optional[bytes]:
    """Synthesize speech with edge-tts and decode MP3 bytes to mono int16 PCM via PyAV."""
    try:
        comm = edge_tts.Communicate(text, voice=TTS_VOICE)
        mp3_buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                mp3_buf.extend(chunk["data"])
        if not mp3_buf:
            return None

        def _decode(data: bytes) -> bytes:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=sample_rate)
            pcm = bytearray()
            with av.open(io.BytesIO(data), format="mp3") as container:
                for frame in container.decode(audio=0):
                    for out in resampler.resample(frame):
                        pcm.extend(out.to_ndarray().tobytes())
                for out in resampler.resample(None):
                    pcm.extend(out.to_ndarray().tobytes())
            return bytes(pcm)

        return await asyncio.to_thread(_decode, bytes(mp3_buf))
    except Exception as exc:
        log.warning("edge-tts synthesis failed: %s", exc)
        return None


class RoomWorker:
    def __init__(self, room_name: str):
        self.room_name = room_name
        self.room = rtc.Room()
        self.latest_jpeg: Optional[bytes] = None
        self.audio_source: Optional[rtc.AudioSource] = None
        self.busy_lock = asyncio.Lock()
        self.stop_event = asyncio.Event()
        self.tasks: list[asyncio.Task] = []

    async def set_state(self, state: str):
        try:
            await self.room.local_participant.set_attributes({"lk.agent.state": state})
            log.info("room=%s lk.agent.state=%s", self.room_name, state)
        except Exception as exc:
            log.warning("room=%s failed to set lk.agent.state=%s: %s", self.room_name, state, exc)

    async def greet(self):
        await self.set_state("listening")
        if self.busy_lock.locked():
            return
        async with self.busy_lock:
            await self.set_state("speaking")
            await self.send_caption("Ready")
            await self.speak("Ready")
            await self.set_state("listening")

    async def send_caption(self, text: str):
        try:
            await self.room.local_participant.send_text(text, topic="lk.transcription")
        except Exception as exc:
            log.warning("failed sending caption: %s", exc)

    async def speak(self, text: str):
        if not self.audio_source:
            return
        raw = await _synthesize_pcm(text, TTS_SAMPLE_RATE)
        if not raw:
            return
        try:
            samples_per_chunk = TTS_SAMPLE_RATE // 50  # 20ms = 480 samples
            step = samples_per_chunk * 2  # mono int16 = 2 bytes/sample
            for i in range(0, len(raw), step):
                chunk = raw[i : i + step]
                if len(chunk) < step:
                    chunk += b"\x00" * (step - len(chunk))
                frame = rtc.AudioFrame(chunk, TTS_SAMPLE_RATE, 1, samples_per_chunk)
                await self.audio_source.capture_frame(frame)
            log.info("room=%s spoke %d bytes PCM via %s", self.room_name, len(raw), TTS_VOICE)
        except Exception as exc:
            log.warning("audio playback failed: %s", exc)

    async def handle_turn(self, transcript: Optional[str] = None, wav_bytes: Optional[bytes] = None):
        async with self.busy_lock:
            await self.set_state("thinking")
            data = {}
            files = {}
            if transcript:
                data["transcript"] = transcript
            if wav_bytes:
                files["audio"] = ("utterance.wav", wav_bytes, "audio/wav")
            if self.latest_jpeg:
                files["image"] = ("frame.jpg", self.latest_jpeg, "image/jpeg")
            try:
                async with httpx.AsyncClient(timeout=960) as client:
                    resp = await client.post(
                        f"{BRIDGE_URL}/visionclaw/webhook",
                        data=data or None,
                        files=files or None,
                    )
                if resp.status_code != 200:
                    log.warning("bridge error %s: %s", resp.status_code, resp.text[:200])
                    await self.set_state("listening")
                    return
                body = resp.json()
                reply = body.get("tts_reply", "").strip()
                log.info("room=%s route=%s q=%r a=%r",
                         self.room_name, body.get("route_used"), body.get("transcript"), reply[:120])
                if reply:
                    await self.set_state("speaking")
                    await self.send_caption(reply)
                    await self.speak(reply)
            except Exception as exc:
                log.warning("turn handling failed: %s", exc)
            finally:
                await self.set_state("listening")

    async def _watch_video(self, track: rtc.Track):
        last_ts = 0.0
        stream = rtc.VideoStream(track)
        try:
            async for ev in stream:
                if self.stop_event.is_set():
                    break
                now = asyncio.get_running_loop().time()
                if now - last_ts < 1.0:
                    continue
                last_ts = now
                jpeg = await asyncio.to_thread(_frame_to_jpeg, ev.frame)
                if jpeg:
                    self.latest_jpeg = jpeg
        except asyncio.CancelledError:
            pass
        finally:
            await stream.aclose()

    async def _watch_audio(self, track: rtc.Track):
        stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1)
        buf = bytearray()
        in_speech = False
        silence_sec = 0.0
        speech_sec = 0.0
        try:
            async for ev in stream:
                if self.stop_event.is_set():
                    break
                raw = ev.frame.data.tobytes()
                samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
                if samples.size == 0:
                    continue
                rms = float(np.sqrt(np.mean(samples * samples)))
                dur = ev.frame.samples_per_channel / float(ev.frame.sample_rate or SAMPLE_RATE)

                if rms >= SPEECH_RMS_THRESHOLD:
                    in_speech = True
                    silence_sec = 0.0
                    buf.extend(raw)
                    speech_sec += dur
                elif in_speech:
                    buf.extend(raw)
                    silence_sec += dur
                    speech_sec += dur

                if in_speech and (silence_sec >= END_SILENCE_SEC or speech_sec >= MAX_UTTERANCE_SEC):
                    if speech_sec >= MIN_UTTERANCE_SEC:
                        wav = _pcm_to_wav_bytes(bytes(buf))
                        asyncio.create_task(self.handle_turn(wav_bytes=wav))
                    buf.clear()
                    in_speech = False
                    silence_sec = 0.0
                    speech_sec = 0.0
        except asyncio.CancelledError:
            pass
        finally:
            await stream.aclose()

    async def run(self):
        @self.room.on("track_subscribed")
        def _on_track(track, publication, participant):
            if participant.identity.startswith("agent"):
                return
            if track.kind == rtc.TrackKind.KIND_VIDEO:
                log.info("room=%s subscribed video from %s", self.room_name, participant.identity)
                self.tasks.append(asyncio.create_task(self._watch_video(track)))
            elif track.kind == rtc.TrackKind.KIND_AUDIO:
                log.info("room=%s subscribed audio from %s", self.room_name, participant.identity)
                self.tasks.append(asyncio.create_task(self._watch_audio(track)))

        @self.room.on("track_published")
        def _on_published(publication, participant):
            if participant.identity.startswith("agent"):
                return
            if not publication.subscribed:
                log.info("room=%s subscribing %s track from %s", self.room_name, publication.kind, participant.identity)
                publication.set_subscribed(True)

        @self.room.on("participant_connected")
        def _on_part_joined(participant):
            if participant.identity.startswith("agent"):
                return
            log.info("room=%s human joined: %s", self.room_name, participant.identity)
            self.tasks.append(asyncio.create_task(self.greet()))

        @self.room.on("disconnected")
        def _on_disconnect(*_):
            self.stop_event.set()

        @self.room.on("participant_disconnected")
        def _on_part_left(_participant):
            if not any(not p.identity.startswith("agent") for p in self.room.remote_participants.values()):
                log.info("room=%s empty, leaving", self.room_name)
                self.stop_event.set()

        def _register_text(topic: str):
            def _handler(reader, participant_identity):
                if participant_identity.startswith("agent"):
                    return
                async def _consume():
                    text = (await reader.read_all()).strip()
                    if text:
                        await self.handle_turn(transcript=text)
                self.tasks.append(asyncio.create_task(_consume()))
            self.room.register_text_stream_handler(topic, _handler)

        for topic in ("lk.chat", "lk.transcription"):
            try:
                _register_text(topic)
            except Exception:
                pass

        token = _mint_agent_token(self.room_name)
        try:
            await self.room.connect(LIVEKIT_LOCAL_URL, token, options=rtc.RoomOptions(auto_subscribe=True))
            for rp in self.room.remote_participants.values():
                if rp.identity.startswith("agent"):
                    continue
                for pub in rp.track_publications.values():
                    if not pub.subscribed:
                        pub.set_subscribed(True)
            self.audio_source = rtc.AudioSource(TTS_SAMPLE_RATE, 1)
            track = rtc.LocalAudioTrack.create_audio_track("agent-voice", self.audio_source)
            await self.room.local_participant.publish_track(track)
            await self.set_state("listening")
            log.info("joined room=%s (tts=edge-tts:%s)", self.room_name, TTS_VOICE)
            self.tasks.append(asyncio.create_task(self.greet()))
            await self.stop_event.wait()
        except Exception as exc:
            log.warning("room=%s worker error: %s", self.room_name, exc)
        finally:
            for t in self.tasks:
                t.cancel()
            await self.room.disconnect()
            log.info("left room=%s", self.room_name)


async def main():
    active: dict[str, asyncio.Task] = {}
    log.info("LiveKit worker starting (local_url=%s, tts=edge-tts:%s)", LIVEKIT_LOCAL_URL, TTS_VOICE)
    while True:
        try:
            lk = api.LiveKitAPI(LIVEKIT_HTTP_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
            try:
                res = await lk.room.list_rooms(api.ListRoomsRequest())
                for rm in res.rooms:
                    name = rm.name
                    if name in active and not active[name].done():
                        continue
                    parts = await lk.room.list_participants(api.ListParticipantsRequest(room=name))
                    if any(not p.identity.startswith("agent") for p in parts.participants):
                        worker = RoomWorker(name)
                        active[name] = asyncio.create_task(worker.run())
            finally:
                await lk.aclose()
        except Exception as exc:
            log.warning("room poll failed: %s", exc)
        for name in [k for k, t in active.items() if t.done()]:
            active.pop(name, None)
        await asyncio.sleep(2.0)


if __name__ == "__main__":
    asyncio.run(main())
