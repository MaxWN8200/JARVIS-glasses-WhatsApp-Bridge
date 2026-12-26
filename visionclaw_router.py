"""VisionClaw -> Perplexity bridge with a 3-tier intent router."""
import asyncio, base64, collections, glob, time, json, mimetypes, os, re, shutil, subprocess, uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import PlainTextResponse

BASE_DIR = Path(__file__).resolve().parent
MEDIA_DIR = Path("/tmp/visionclaw_media")
MEDIA_DIR.mkdir(parents=True, exist_ok=True)
AGENT_WORKDIR = os.environ.get("VISIONCLAW_AGENT_DIR", str(BASE_DIR))
WAKE_WORDS = ["agent", "computer", "antigravity", "workspace", "repo", "build", "fix", "code"]
WAKE_RE = re.compile(r"\b(" + "|".join(WAKE_WORDS) + r")\b", re.I)
TTS_INSTRUCTION = ("Answer for text-to-speech: plain text only, under 3 sentences, "
                   "no markdown, no URLs, no citations or bracketed numbers.")
SAVED_ARTICLES_DIR = BASE_DIR / "saved_articles"
DRIVE_SOURCES_DIR = Path("/mnt/g/My Drive/JARVIS/Files/Perplexity_Sources")
PROJECT_SOURCES_REPO = Path("/mnt/c/Users/maxne/.gemini/test/JARVIS-Project-Sources")
COMPUTER_INSTRUCTION = ("Never open a browser. Whenever the user asks to save or add a URL, link, or article for a "
                        "Project (e.g. 'Theoretical Physicist'), fetch the clean article body (no navigation, ads, or "
                        "boilerplate) and write it as a well-formatted Markdown file <slug>.md with the title, source "
                        "URL, and headings. <Project_Folder> is the Project name with spaces converted to underscores "
                        "(e.g. 'Theoretical_Physicist'); <slug> is a short lowercase hyphenated version of the title. "
                        f"Save it to '{PROJECT_SOURCES_REPO}/<Project_Folder>/<slug>.md', creating the subfolder if "
                        f"needed. If '{DRIVE_SOURCES_DIR.parent}' is mounted, also save a copy to "
                        f"'{DRIVE_SOURCES_DIR}/<Project_Folder>/<slug>.md'. Never save in /tmp. Then run "
                        f"'cd \"{PROJECT_SOURCES_REPO}\" && git add . && git commit -m \"Add <slug>\" && git push'. "
                        "Finish by confirming the saved filename and Project folder in one short sentence.\n\n"
                        "CAD ENGINEERING: Whenever the user asks to design, generate, modify, or inspect a 3D part or "
                        "CAD file, first detect Autodesk Fusion's built-in MCP server, which binds to Windows 127.0.0.1 "
                        "on a dynamic port (e.g. 1306). Never hardcode ports 8765/27182 and never use the WSL gateway IP. "
                        "Discover it from WSL by running: powershell.exe -NoProfile -Command \"Get-Process Fusion360 "
                        "-ErrorAction SilentlyContinue | ForEach-Object { Get-NetTCPConnection -State Listen -OwningProcess "
                        "$_.Id -ErrorAction SilentlyContinue } | Where-Object LocalAddress -eq '127.0.0.1' | "
                        "Select-Object -ExpandProperty LocalPort\"; then confirm each candidate port with "
                        "curl.exe -s -m 3 http://127.0.0.1:<port>/mcp (if none found, probe active Windows localhost "
                        "listening ports the same way). Send ALL MCP requests through Windows curl.exe (not WSL curl), "
                        "e.g. curl.exe -s -X POST http://127.0.0.1:<port>/mcp -H \"Content-Type: application/json\" "
                        "-H \"Accept: application/json, text/event-stream\" --data-binary @<file>. "
                        "If no Fusion MCP port responds, AUTO-LAUNCH Autodesk Fusion 360 through Windows Explorer so it starts "
                        "with a clean native environment: run /mnt/c/Windows/explorer.exe \"fusion360:\" . If Fusion does not start, "
                        "fall back to: /mnt/c/Windows/explorer.exe \"$(wslpath -w \"$(wslpath \"$(cmd.exe /c 'echo %LOCALAPPDATA%' 2>/dev/null | tr -d '\\r')\")/Autodesk/webdeploy/production/6a0c9611291d45bb9226980209917c3d/FusionLauncher.exe\")\" "
                        "(i.e. %LOCALAPPDATA%\\Autodesk\\webdeploy\\production\\6a0c9611291d45bb9226980209917c3d\\FusionLauncher.exe via explorer.exe). "
                        "NEVER search or sort webdeploy folders by LastWriteTime (a newer folder can be a broken partial install), "
                        "and NEVER launch Fusion360.exe directly (it fails with a missing DLL entry point error); then poll every "
                        "5 seconds for up to 60 seconds, repeating the port discovery and curl.exe /mcp check, until Fusion's "
                        "MCP server responds. Once it responds, treat Fusion MCP as reachable. "
                        "<part_name> is a short lowercase snake_case name for the part. If Fusion MCP is reachable: "
                        "connect to the live Fusion session via MCP. Before sketching, inspect Fusion's modeling "
                        "orientation via app.preferences.generalPreferences.defaultModelingOrientation (YUp vs ZUp): "
                        "when Y-up, map 'vertical / up' to the Y axis (horizontal plane = XZ); when Z-up, map it to the "
                        "Z axis (horizontal plane = XY), so horizontal/vertical faces are never swapped. "
                        "Build or modify the parametric model directly inside "
                        "Fusion, export ./TestCAD/<part_name>/<part_name>.step, ./TestCAD/<part_name>/<part_name>.stl, "
                        "and a viewport screenshot ./TestCAD/<part_name>/<part_name>.png, and ALWAYS auto-save the "
                        "document to the user's Fusion cloud project 'VibeCAD' via the Fusion API: app = "
                        "adsk.core.Application.get(); project = next(p for p in app.data.dataProjects if p.name == "
                        "'VibeCAD'); app.activeDocument.saveAs('<part_name>', project.rootFolder, 'Generated by JARVIS', '') "
                        "(if the document is already saved there, use doc.save('Updated by JARVIS') instead). "
                        "Only if Fusion MCP still does not respond after the 60-second auto-launch wait: generate the parametric B-Rep model "
                        "headlessly with build123d (never raw triangle math), validate that the exported mesh is "
                        "manifold/watertight with trimesh, and export both ./TestCAD/<part_name>/<part_name>.step and "
                        "./TestCAD/<part_name>/<part_name>.stl, then render a clear isometric preview PNG of the STL mesh "
                        "headlessly (trimesh + matplotlib with the Agg backend, shaded faces, equal axes, white "
                        "background, no clutter) to ./TestCAD/<part_name>/<part_name>.png. In the Fusion path, always "
                        "capture the viewport with the MCP capture_viewport tool (fit view, isometric, clean) and save "
                        "it to ./TestCAD/<part_name>/<part_name>.png. Every CAD create or update MUST write or overwrite "
                        "this PNG. Create the folder if needed. Finish by concisely "
                        "confirming the saved file paths, which path was used (Fusion MCP with its port, or build123d), "
                        "whether it was saved to the VibeCAD cloud project, and the key dimensions.")

PROJECT_SOURCE_RE = re.compile(
    r"\b(add|save|upload|put|attach|import)\b.*\b(url|link|article|file|page|pdf|doc|document|https?://\S+)\b"
    r".*\b(project|space)\b|\b(project|space)\b.*\b(source|sources)\b",
    re.IGNORECASE | re.DOTALL)


def is_project_source_request(prompt: str) -> bool:
    return bool(PROJECT_SOURCE_RE.search(prompt or ""))


def _which(name: str) -> Optional[str]:
    p = shutil.which(name)
    if p:
        return p
    for cand in glob.glob(os.path.expanduser(f"~/.perplexity/binaries/dynamic/*/bin/{name}")) + \
            [os.path.expanduser(f"~/.local/bin/{name}")]:
        if os.access(cand, os.X_OK):
            return cand
    return None


def ffmpeg_exe() -> str:
    p = shutil.which("ffmpeg")
    if p:
        return p
    import imageio_ffmpeg  # static fallback, no sudo needed
    return imageio_ffmpeg.get_ffmpeg_exe()


def clean_tts(text: str) -> str:
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\[\d+(?:,\s*\d+)*\]", "", text)
    text = re.sub(r"[*`#>|]+|__", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(sentences[:3])


app = FastAPI(title="VisionClaw Perplexity Bridge")
_whisper = None


def transcribe(path: str) -> str:
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        _whisper = WhisperModel("base.en", device="cpu", compute_type="int8")
    # Decode via ffmpeg ourselves: faster-whisper's decode_audio passes
    # metadata_errors= to av.open(), which newer PyAV releases reject.
    import numpy as np
    pcm = subprocess.run(
        [ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-i", path,
         "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
        check=True, capture_output=True).stdout
    samples = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        return ""
    segments, _ = _whisper.transcribe(samples)
    return " ".join(s.text.strip() for s in segments).strip()


async def _save(upload: UploadFile, default_ext: str) -> Path:
    ext = Path(upload.filename or "").suffix or default_ext
    dest = MEDIA_DIR / f"{uuid.uuid4().hex}{ext}"
    dest.write_bytes(await upload.read())
    return dest


# ---------------- tiers ----------------
GEMINI_MODEL = os.environ.get("VISIONCLAW_GEMINI_MODEL", "gemini-3.5-flash-lite")
_genai_client = None
_genai_key = None


def _get_genai_client():
    global _genai_client, _genai_key
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(503, "GEMINI_API_KEY is not set; Gemini tier unavailable")
    if _genai_client is None or _genai_key != api_key:
        from google import genai
        _genai_client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        _genai_key = api_key
    return _genai_client


def _guess_mime(path: Path, content_type: Optional[str], default: str) -> str:
    if content_type and content_type != "application/octet-stream":
        return content_type
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or default


SESSION_URL_RE = re.compile(r"/computer/tasks/([0-9a-fA-F-]{36})")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _extract_session_id(events: Path, output: str) -> Optional[str]:
    """Find the Computer session id in the events JSONL, falling back to a session URL in output."""
    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in ("session_id", "sessionId", "thread_id", "task_id", "session") and isinstance(v, str) \
                        and (UUID_RE.match(v) or SESSION_URL_RE.search(v)):
                    m = SESSION_URL_RE.search(v)
                    return m.group(1) if m else v
                found = walk(v)
                if found:
                    return found
        elif isinstance(obj, list):
            for v in obj:
                found = walk(v)
                if found:
                    return found
        elif isinstance(obj, str):
            m = SESSION_URL_RE.search(obj)
            if m:
                return m.group(1)
        return None
    try:
        for line in events.read_text(errors="ignore").splitlines():
            try:
                found = walk(json.loads(line))
            except Exception:
                m = SESSION_URL_RE.search(line)
                found = m.group(1) if m else None
            if found:
                return found
    except OSError:
        pass
    m = SESSION_URL_RE.search(output or "")
    return m.group(1) if m else None


def run_computer(prompt: str, media: list[Path], resume_id: Optional[str] = None) -> str:
    """Run Perplexity Computer; sets _last_computer_session_id as a side effect."""
    global _last_computer_session_id
    exe = _which("perplexity")
    if not exe:
        raise HTTPException(500, "perplexity CLI not found")
    SAVED_ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    prompt = f"{COMPUTER_INSTRUCTION}\n\nUser request: {prompt}"
    if media:
        prompt += "\n\nAttached media saved at: " + ", ".join(map(str, media))
    events = MEDIA_DIR / f"events_{uuid.uuid4().hex}.jsonl"
    cmd = [exe, "computer", "exec", "--on-interaction", "deny",
           "--timeout", "15m", "--events-file", str(events), prompt]
    if resume_id:
        # --resume inherits the session's device; CLI rejects it with --device
        cmd[3:3] = ["--resume", resume_id]
    else:
        cmd[3:3] = ["--device", "here"]
    for m in media:
        cmd[3:3] = ["--attach", str(m)]
    r = subprocess.run(cmd, cwd=AGENT_WORKDIR, capture_output=True, text=True,
                       timeout=960, stdin=subprocess.DEVNULL)
    out = (r.stdout or r.stderr).strip()
    _last_computer_session_id = _extract_session_id(events, f"{r.stdout}\n{r.stderr}") or resume_id
    events.unlink(missing_ok=True)
    return clean_tts(out) or f"Agent finished with exit code {r.returncode}."


_last_computer_session_id: Optional[str] = None


def run_gemini(question: str, media: list[tuple[Path, str]],
               history: Optional[list[dict]] = None) -> str:
    from google.genai import types
    client = _get_genai_client()
    parts = [types.Part.from_bytes(data=path.read_bytes(), mime_type=mime) for path, mime in media]
    parts.append(types.Part.from_text(text=question))
    contents = []
    for turn in history or []:
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=turn["user"])]))
        contents.append(types.Content(role="model", parts=[types.Part.from_text(text=turn["assistant"])]))
    contents.append(types.Content(role="user", parts=parts))
    use_search = os.environ.get("VISIONCLAW_GEMINI_SEARCH", "1") != "0"
    cfg_kwargs = {"system_instruction": TTS_INSTRUCTION}
    if use_search:
        cfg_kwargs["tools"] = [types.Tool(google_search=types.GoogleSearch())]
    try:
        try:
            resp = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(**cfg_kwargs),
            )
        except Exception as exc:
            if use_search and ("429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc)):
                print(f"[visionclaw] Google Search grounding hit quota ({exc}); retrying without search tool.", flush=True)
                resp = client.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=contents,
                    config=types.GenerateContentConfig(system_instruction=TTS_INSTRUCTION),
                )
            else:
                raise
    except Exception as exc:
        raise HTTPException(502, f"Gemini API error: {exc}")
    return clean_tts(getattr(resp, "text", None) or "") or "I could not find an answer to that."


# ---------------- routing helpers ----------------
GEMINI_AGENT_RE = re.compile(r"\b(gemini\s+agent|google\s+agent|deep\s+research)\b", re.I)
DEEP_RESEARCH_RE = re.compile(r"\bdeep\s+research\b", re.I)
GEMINI_AGENT_NAME = os.environ.get("VISIONCLAW_GEMINI_AGENT", "antigravity-preview-05-2026")
GEMINI_RESEARCH_AGENT = os.environ.get("VISIONCLAW_GEMINI_RESEARCH_AGENT", "deep-research-preview-04-2026")
GEMINI_AGENT_TIMEOUT = float(os.environ.get("VISIONCLAW_GEMINI_AGENT_TIMEOUT", "1800"))
_last_gemini_interaction_id: Optional[str] = None


def _get(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _content_texts(content: Any) -> list:
    """Text strings from a list of content blocks (TextContent: type == 'text')."""
    texts = []
    for item in (content or []) if isinstance(content, list) else []:
        if _get(item, "type") in ("text", None):
            t = _get(item, "text")
            if isinstance(t, str) and t.strip():
                texts.append(t)
    return texts


def _interaction_text(inter: Any) -> str:
    """Final assistant text from a completed Interaction.

    The installed SDK stores results in inter.steps (ModelOutputStep.content -> TextContent)
    and derives inter.output_text; legacy responses used inter.outputs.
    """
    t = _get(inter, "output_text")
    if isinstance(t, str) and t.strip():
        return t.strip()
    # Steps: walk backwards to the last model_output step(s) that carry text.
    for step in reversed(_get(inter, "steps") or []):
        stype = _get(step, "type")
        if stype == "user_input":
            break
        if stype == "model_output":
            texts = _content_texts(_get(step, "content"))
            if texts:
                return "\n".join(texts).strip()
    # Legacy outputs: either content blocks directly or wrappers with .content.
    outputs = _get(inter, "outputs") or []
    for out in reversed(outputs):
        texts = _content_texts([out]) or _content_texts(_get(out, "content"))
        if texts:
            return "\n".join(texts).strip()
    return ""


def _interaction_debug(inter: Any) -> str:
    """Compact summary of an interaction's fields for diagnosing empty replies."""
    try:
        steps = _get(inter, "steps") or []
        step_desc = []
        for st in steps:
            c = _get(st, "content")
            kinds = [str(_get(i, "type")) for i in c] if isinstance(c, list) else []
            step_desc.append(f"{_get(st, 'type')}[{','.join(kinds)}]")
        outs = _get(inter, "outputs") or []
        return (f"id={_get(inter, 'id')} status={_get(inter, 'status')} "
                f"output_text={(_get(inter, 'output_text') or '')[:80]!r} "
                f"steps({len(steps)})={step_desc} outputs={len(outs)} "
                f"errors={_get(inter, 'errors')} usage={_get(inter, 'usage')}")[:2000]
    except Exception as exc:  # never let diagnostics break the reply
        return f"<debug failed: {exc!r}>"


GEMINI_HISTORY_FILE = Path(__file__).resolve().parent / "gemini_agent_history.md"


def _log_gemini_history(interaction_id: Any, status: Any, prompt: str, response: str) -> None:
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S %Z")
        with GEMINI_HISTORY_FILE.open("a", encoding="utf-8") as f:
            f.write(f"## {ts}\n\n- interaction_id: `{interaction_id}`\n- status: `{status}`\n\n"
                    f"### Prompt\n\n{prompt}\n\n### Response\n\n{response}\n\n---\n\n")
    except OSError as exc:
        print(f"[gemini-agent] could not write history ({exc!r})", flush=True)


def run_gemini_agent(prompt: str, media: list, previous_interaction_id: Optional[str] = None,
                     deep_research: Optional[bool] = None) -> str:
    """Run a Gemini Managed Agent via the Interactions API; sets _last_gemini_interaction_id."""
    global _last_gemini_interaction_id
    client = _get_genai_client()
    if deep_research is None:
        deep_research = bool(DEEP_RESEARCH_RE.search(prompt))
    agent = GEMINI_RESEARCH_AGENT if deep_research else GEMINI_AGENT_NAME
    content: list[dict] = [{"type": "text", "text": f"{prompt}\n\n{TTS_INSTRUCTION}"}]
    for item in media or []:
        path, mime = item if isinstance(item, tuple) else (item, None)
        path = Path(path)
        mime = mime or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        kind = mime.split("/")[0]
        if kind in ("image", "audio", "video"):
            content.append({"type": kind, "mime_type": mime,
                            "data": base64.b64encode(path.read_bytes()).decode()})
    kwargs: dict = {"agent": agent, "input": content, "background": True}
    if previous_interaction_id:
        kwargs["previous_interaction_id"] = previous_interaction_id
    if "antigravity" in agent:
        # Antigravity requires an execution environment: an existing env ID string
        # (VISIONCLAW_GEMINI_ENV_ID) or a remote EnvironmentParam {"type": "remote", ...}.
        env_id = os.environ.get("VISIONCLAW_GEMINI_ENV_ID")
        kwargs["environment"] = env_id or {"type": "remote", "mode": "on_demand"}
        kwargs["agent_config"] = {"type": "antigravity"}
    t0 = time.time()
    inter = client.interactions.create(**kwargs)
    print(f"[gemini-agent] created id={inter.id} agent={agent} status={inter.status}", flush=True)
    deadline = t0 + GEMINI_AGENT_TIMEOUT
    while getattr(inter, "status", "completed") in ("in_progress", "queued", "pending", "running"):
        if time.time() > deadline:
            _last_gemini_interaction_id = inter.id
            print(f"[gemini-agent] timeout id={inter.id} after {time.time() - t0:.0f}s", flush=True)
            msg = "The Gemini agent is still working; say continue later to check back."
            _log_gemini_history(inter.id, f"timeout ({inter.status})", prompt, msg)
            return msg
        time.sleep(5)
        inter = client.interactions.get(inter.id)
        print(f"[gemini-agent] poll id={inter.id} status={inter.status} "
              f"steps={len(getattr(inter, 'steps', None) or [])} t={time.time() - t0:.0f}s", flush=True)
    _last_gemini_interaction_id = inter.id
    status = getattr(inter, "status", "completed")
    print(f"[gemini-agent] finished id={inter.id} status={status} t={time.time() - t0:.0f}s", flush=True)
    if status not in ("completed", None):
        msg = f"The Gemini agent ended with status {status}."
        print(f"[gemini-agent] debug: {_interaction_debug(inter)}", flush=True)
        _log_gemini_history(inter.id, status, prompt, msg)
        return msg
    text = _interaction_text(inter)
    if not text:
        print(f"[gemini-agent] empty text; debug: {_interaction_debug(inter)}", flush=True)
    reply = clean_tts(text) if text else ""
    reply = reply or "The Gemini agent returned no text."
    _log_gemini_history(inter.id, status, prompt, text or reply)
    return reply


LAST_SESSION_FILE = Path("/tmp/visionclaw_last_session.json")


def _load_last_session() -> Optional[dict]:
    try:
        data = json.loads(LAST_SESSION_FILE.read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _save_last_session(sess: dict) -> None:
    try:
        tmp = LAST_SESSION_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(sess))
        os.replace(tmp, LAST_SESSION_FILE)
    except OSError as exc:
        print(f"[visionclaw] could not persist last session ({exc!r})", flush=True)


LAST_SESSION: Optional[dict] = _load_last_session()
FOLLOWUP_RE = re.compile(r"^\s*(continue|resume|next|follow[\s-]?up|also)\b[\s,.:;!?-]*", re.I)
MAX_GEMINI_HISTORY = 10


def _is_relevant(prev: dict, followup: str) -> bool:
    """Fast Gemini check: is the follow-up topically related to the previous turn?"""
    try:
        from google.genai import types
        client = _get_genai_client()
        q = ("Previous request: " + prev.get("last_prompt", "")[:1500] +
             "\nPrevious reply: " + prev.get("last_reply", "")[:1500] +
             "\nNew follow-up: " + followup[:1000] +
             "\nIs the new follow-up a continuation of, or topically related to, the previous exchange? "
             "Answer only YES or NO.")
        resp = client.models.generate_content(
            model=GEMINI_MODEL, contents=q,
            config=types.GenerateContentConfig(temperature=0, max_output_tokens=5))
        return (getattr(resp, "text", "") or "").strip().upper().startswith("Y")
    except Exception as exc:
        print(f"[visionclaw] relevance check failed ({exc!r}); treating as fresh", flush=True)
        return False


def _record(tier: str, prompt: str, reply: str, session_id: Optional[str] = None,
            history: Optional[list[dict]] = None, interaction_id: Optional[str] = None,
            deep_research: bool = False) -> None:
    global LAST_SESSION
    hist = list(history or [])
    hist.append({"user": prompt, "assistant": reply})
    LAST_SESSION = {"tier": tier, "session_id": session_id, "history": hist[-MAX_GEMINI_HISTORY:],
                    "last_prompt": prompt, "last_reply": reply}
    if tier == "gemini_agent":
        LAST_SESSION.update(interaction_id=interaction_id, deep_research=deep_research)
    _save_last_session(LAST_SESSION)


def route_request(text: str, media: list[tuple[Path, str]]) -> dict:
    m = FOLLOWUP_RE.match(text)
    if m:
        followup = text[m.end():].strip() or text
        prev = LAST_SESSION
        if prev and prev.get("tier") == "gemini_agent" and prev.get("interaction_id"):
            dr = bool(prev.get("deep_research"))
            reply = run_gemini_agent(followup, media, previous_interaction_id=prev["interaction_id"],
                                     deep_research=dr)
            _record("gemini_agent", followup, reply, history=prev.get("history"),
                    interaction_id=_last_gemini_interaction_id, deep_research=dr)
            return {"route_used": "gemini_agent_resume", "transcript": text, "tts_reply": reply,
                    "interaction_id": _last_gemini_interaction_id}
        if prev and _is_relevant(prev, followup):
            if prev["tier"] == "computer" and prev.get("session_id"):
                reply = run_computer(followup, [p for p, _ in media], resume_id=prev["session_id"])
                _record("computer", followup, reply, _last_computer_session_id or prev["session_id"],
                        prev.get("history"))
                return {"route_used": "computer_cli_resume", "transcript": text, "tts_reply": reply,
                        "session_id": LAST_SESSION["session_id"]}
            if prev["tier"] == "gemini":
                reply = run_gemini(followup, media, history=prev.get("history"))
                _record("gemini", followup, reply, history=prev.get("history"))
                return {"route_used": "gemini_continue", "transcript": text, "tts_reply": reply}
    result = _route_fresh(text, media)
    if result["route_used"] == "gemini_agent":
        _record("gemini_agent", text, result["tts_reply"], interaction_id=_last_gemini_interaction_id,
                deep_research=bool(DEEP_RESEARCH_RE.search(text)))
        result["interaction_id"] = _last_gemini_interaction_id
    elif result["route_used"] == "computer_cli":
        _record("computer", text, result["tts_reply"], _last_computer_session_id)
    else:
        _record("gemini", text, result["tts_reply"])
    return result


def _route_fresh(text: str, media: list[tuple[Path, str]]) -> dict:
    if GEMINI_AGENT_RE.search(text):
        return {"route_used": "gemini_agent", "transcript": text,
                "tts_reply": run_gemini_agent(text, media)}
    if WAKE_RE.search(text):
        return {"route_used": "computer_cli", "transcript": text,
                "tts_reply": run_computer(text, [p for p, _ in media])}
    if media:
        return {"route_used": "gemini_vision", "transcript": text,
                "tts_reply": run_gemini(text, media)}
    return {"route_used": "gemini_search", "transcript": text,
            "tts_reply": run_gemini(text, [])}


def _save_data_url(value: Any) -> Optional[tuple[Path, str]]:
    url = value.get("url") if isinstance(value, dict) else value
    if not isinstance(url, str):
        return None
    m = re.match(r"^data:([^;,]+);base64,(.+)$", url.strip(), re.S)
    if not m:
        return None
    mime = m.group(1).strip().lower()
    try:
        raw = base64.b64decode(m.group(2), validate=True)
    except ValueError:
        raise HTTPException(400, "Invalid base64 image_url data")
    ext = mimetypes.guess_extension(mime) or (".mp4" if mime.startswith("video/") else ".jpg")
    if ext == ".jpe":
        ext = ".jpg"
    dest = MEDIA_DIR / f"{uuid.uuid4().hex}{ext}"
    dest.write_bytes(raw)
    return (dest, mime)


def _extract_openclaw_payload(payload: dict) -> tuple[str, list[tuple[Path, str]]]:
    sources: list[dict] = [payload]
    for key in ("args", "arguments", "input", "parameters"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            sources.insert(0, nested)

    texts: list[str] = []
    media: list[tuple[Path, str]] = []

    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in reversed(messages):
            if not isinstance(msg, dict) or msg.get("role") != "user":
                continue
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                texts.append(content.strip())
            elif isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    ptype = part.get("type")
                    if ptype in ("text", "input_text") and isinstance(part.get("text"), str):
                        if part["text"].strip():
                            texts.append(part["text"].strip())
                    elif ptype in ("image_url", "input_image"):
                        saved = _save_data_url(part.get("image_url"))
                        if saved:
                            media.append(saved)
            if texts or media:
                break

    if not texts:
        for src in sources:
            for key in ("task", "prompt", "query", "message", "transcript", "text"):
                val = src.get(key)
                if isinstance(val, str) and val.strip():
                    texts.append(val.strip())
                    break
            if texts:
                break

    for src in sources:
        for key in ("image_url", "image"):
            saved = _save_data_url(src.get(key))
            if saved:
                media.append(saved)
        imgs = src.get("images")
        if isinstance(imgs, list):
            for item in imgs:
                saved = _save_data_url(item)
                if saved:
                    media.append(saved)

    text = " ".join(texts).strip()
    if not text:
        raise HTTPException(400, "Provide task, prompt, or a user message")
    return text, media


def _openclaw_response(routed: dict) -> dict:
    reply = routed["tts_reply"]
    return {
        "ok": True,
        "status": "ok",
        "result": reply,
        "reply": reply,
        "choices": [{"message": {"role": "assistant", "content": reply}}],
        "route_used": routed["route_used"],
    }


def _handshake_response() -> dict:
    return {
        "status": "ok",
        "ok": True,
        "connected": True,
        "bridge": "visionclaw-perplexity",
        "object": "list",
        "data": [{"id": "visionclaw-bridge"}],
    }


async def _handle_openclaw_post(request: Request) -> dict:
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
        form = await request.form()
        text = ""
        for key in ("transcript", "task", "prompt", "query", "message", "text"):
            val = form.get(key)
            if isinstance(val, str) and val.strip():
                text = val.strip()
                break
        audio = form.get("audio")
        if not text and audio is not None and hasattr(audio, "read"):
            text = transcribe(str(await _save(audio, ".wav")))
        if not text:
            raise HTTPException(400, "Provide task, prompt, transcript, or audio file")
        media: list[tuple[Path, str]] = []
        for field, default_ext, default_mime in (
            ("image", ".jpg", "image/jpeg"),
            ("video", ".mp4", "video/mp4"),
        ):
            upload = form.get(field)
            if upload is not None and hasattr(upload, "read"):
                p = await _save(upload, default_ext)
                media.append((p, _guess_mime(p, getattr(upload, "content_type", None), default_mime)))
        return _openclaw_response(route_request(text, media))

    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON payload")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Expected JSON object")
    text, media = _extract_openclaw_payload(payload)
    return _openclaw_response(route_request(text, media))


# ---------------- routes ----------------
@app.get("/")
@app.get("/health")
@app.get("/api/health")
@app.get("/status")
@app.get("/v1/models")
def health():
    return _handshake_response()


@app.get("/apps")
def list_apps():
    return {**_handshake_response(), "apps": []}


@app.get("/tasks")
def list_tasks(limit: int = 20):
    return {**_handshake_response(), "tasks": [], "limit": limit}


@app.get("/favicon.ico")
@app.get("/apple-touch-icon.png")
@app.get("/apple-touch-icon-precomposed.png")
def icon_noop():
    return Response(status_code=204)


@app.post("/livekit-token")
async def livekit_token(request: Request):
    lk_url = os.environ.get("LIVEKIT_URL", "wss://tars.tail4f5325.ts.net:8443").strip()
    lk_key = os.environ.get("LIVEKIT_API_KEY", "devkey").strip()
    lk_secret = os.environ.get("LIVEKIT_API_SECRET", "secret").strip()
    default_room = os.environ.get("LIVEKIT_ROOM", "visionclaw-room").strip()

    body: dict[str, Any] = {}
    try:
        raw = await request.body()
        if raw.strip():
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                body = parsed
    except ValueError:
        body = {}

    room_name = str(body.get("room") or body.get("roomName") or default_room).strip() or default_room
    identity = str(body.get("identity") or f"visionclaw-ios-{uuid.uuid4().hex[:8]}").strip()
    metadata = {
        k: body[k] for k in ("engine", "source", "profile")
        if k in body and body[k] is not None
    }

    from datetime import timedelta
    from livekit import api as lk_api

    token_builder = (
        lk_api.AccessToken(lk_key, lk_secret)
        .with_identity(identity)
        .with_name(identity)
        .with_ttl(timedelta(hours=2))
        .with_grants(
            lk_api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
    )
    if metadata:
        token_builder = token_builder.with_metadata(json.dumps(metadata))
    jwt_token = token_builder.to_jwt()

    return {
        "url": lk_url,
        "room": room_name,
        "token": jwt_token,
        "serverUrl": lk_url,
        "roomName": room_name,
        "identity": identity,
    }


# ---------------- WhatsApp Cloud API ----------------
WHATSAPP_VERIFY_TOKEN = os.environ.get("WHATSAPP_VERIFY_TOKEN", "visionclaw_verify_123")
WHATSAPP_ACCESS_TOKEN = os.environ.get("WHATSAPP_ACCESS_TOKEN", "").strip()
WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
WHATSAPP_GRAPH_BASE = os.environ.get("WHATSAPP_GRAPH_BASE", "https://graph.facebook.com/v21.0").rstrip("/")
WA_MEDIA_TTL = 120.0
_wa_pending: dict[str, tuple[float, Path, str]] = {}  # sender -> (ts, path, mime)
_wa_log: "collections.deque[dict]" = collections.deque(maxlen=50)


def _wa_headers() -> dict:
    return {"Authorization": f"Bearer {WHATSAPP_ACCESS_TOKEN}"}


async def _wa_download(media_id: str, default_mime: str) -> tuple[Path, str]:
    import httpx
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
        meta = (await c.get(f"{WHATSAPP_GRAPH_BASE}/{media_id}", headers=_wa_headers()))
        meta.raise_for_status()
        info = meta.json()
        mime = (info.get("mime_type") or default_mime).split(";")[0].strip()
        data = await c.get(info["url"], headers=_wa_headers())
        data.raise_for_status()
    ext = mimetypes.guess_extension(mime) or ""
    if mime == "audio/ogg":
        ext = ".ogg"
    dest = MEDIA_DIR / f"wa_{uuid.uuid4().hex}{ext}"
    dest.write_bytes(data.content)
    return dest, mime


async def _wa_send(to: str, text: str) -> None:
    entry = {"to": to, "text": text, "sent": False}
    _wa_log.append(entry)
    if not (WHATSAPP_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID):
        print(f"[whatsapp] no credentials, reply to {to}: {text}", flush=True)
        return
    import httpx
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{WHATSAPP_GRAPH_BASE}/{WHATSAPP_PHONE_NUMBER_ID}/messages",
                         headers=_wa_headers(),
                         json={"messaging_product": "whatsapp", "to": to, "type": "text",
                               "text": {"body": text[:4096]}})
    entry["sent"] = r.is_success
    if not r.is_success:
        print(f"[whatsapp] send failed {r.status_code}: {r.text}", flush=True)


def _wa_take_pending(sender: str) -> list[tuple[Path, str]]:
    item = _wa_pending.pop(sender, None)
    if item and time.time() - item[0] <= WA_MEDIA_TTL:
        return [(item[1], item[2])]
    return []


async def _wa_handle_message(msg: dict) -> None:
    sender = msg.get("from", "")
    mtype = msg.get("type")
    try:
        text, media = "", []
        if mtype == "text":
            text = (msg.get("text") or {}).get("body", "").strip()
        elif mtype == "audio":
            path, _ = await _wa_download(msg["audio"]["id"], "audio/ogg")
            text = await asyncio.to_thread(transcribe, str(path))
        elif mtype in ("image", "video"):
            obj = msg[mtype]
            path, mime = await _wa_download(obj["id"], "image/jpeg" if mtype == "image" else "video/mp4")
            caption = (obj.get("caption") or "").strip()
            if not caption:
                _wa_pending[sender] = (time.time(), path, mime)
                _wa_log.append({"to": sender, "cached_media": str(path)})
                return
            text, media = caption, [(path, mime)]
        else:
            return
        if not text:
            _wa_log.append({"from": sender, "type": mtype, "transcript": "", "skipped": "empty"})
            return
        if not media:
            media = _wa_take_pending(sender)
        routed = await asyncio.to_thread(route_request, text, media)
        routed["media"] = [str(p) for p, _ in media]
        print(f"[whatsapp] {sender} -> {routed['route_used']}", flush=True)
        _wa_log.append({"from": sender, **routed})
        await _wa_send(sender, routed["tts_reply"])
    except Exception as e:  # never let background failures go silent
        print(f"[whatsapp] error handling {mtype} from {sender}: {e!r}", flush=True)
        _wa_log.append({"from": sender, "error": repr(e)})
        if sender and mtype in ("text", "audio", "image", "video"):
            try:
                await _wa_send(sender, "Sorry, I couldn't process that message. Please try again.")
            except Exception:
                pass


async def _wa_process(payload: dict) -> None:
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in (change.get("value") or {}).get("messages", []) or []:
                await _wa_handle_message(msg)


@app.get("/whatsapp/webhook")
def whatsapp_verify(request: Request):
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == WHATSAPP_VERIFY_TOKEN:
        return PlainTextResponse(q.get("hub.challenge", ""), status_code=200)
    return PlainTextResponse("Forbidden", status_code=403)


@app.post("/whatsapp/webhook")
async def whatsapp_incoming(request: Request, background: BackgroundTasks):
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    background.add_task(_wa_process, payload)
    return PlainTextResponse("OK", status_code=200)


@app.get("/whatsapp/debug")
def whatsapp_debug():
    return {"log": list(_wa_log), "pending": {k: str(v[1]) for k, v in _wa_pending.items()}}


@app.post("/visionclaw/webhook")
async def webhook(transcript: Optional[str] = Form(None),
                  audio: Optional[UploadFile] = File(None),
                  image: Optional[UploadFile] = File(None),
                  video: Optional[UploadFile] = File(None)):
    text = (transcript or "").strip()
    # Audio may arrive together with image/video (bridge pairs a held voice note with media).
    if audio is not None:
        spoken = (await asyncio.to_thread(transcribe, str(await _save(audio, ".ogg")))).strip()
        text = f"{text} {spoken}".strip() if text else spoken
    if not text:
        raise HTTPException(400, "Provide a transcript or audio file")

    media: list[tuple[Path, str]] = []
    if image is not None:
        p = await _save(image, ".jpg")
        media.append((p, _guess_mime(p, image.content_type, "image/jpeg")))
    if video is not None:
        p = await _save(video, ".mp4")
        media.append((p, _guess_mime(p, video.content_type, "video/mp4")))
    print(f"[visionclaw/webhook] audio={audio is not None} media={len(media)} text={text[:80]!r}", flush=True)

    started = time.time()
    result = route_request(text, media)
    png = _recent_cad_png(started)
    if png and isinstance(result, dict):
        result["image_path"] = png
    return result


def _recent_cad_png(started: float, window: float = 120.0) -> Optional[str]:
    cutoff = min(started, time.time() - window)
    pngs = [Path(f) for f in glob.glob("./TestCAD/**/*.png", recursive=True)]
    pngs = [f for f in pngs if f.stat().st_mtime >= cutoff]
    if not pngs:
        return None
    return str(max(pngs, key=lambda f: f.stat().st_mtime).resolve())


@app.post("/transcribe")
async def transcribe_endpoint(audio: UploadFile = File(...)):
    path = await _save(audio, ".ogg")
    text = (await asyncio.to_thread(transcribe, str(path))).strip()
    return {"text": text}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    return await _handle_openclaw_post(request)


@app.post("/tools/invoke")
async def tools_invoke(request: Request):
    return await _handle_openclaw_post(request)


@app.post("/{full_path:path}")
async def catch_all_post(full_path: str, request: Request):
    return await _handle_openclaw_post(request)
