"""
AI Phone Agent — ACS + Gemini Live API real-time voice conversation.

Dials a phone number, bridges the call audio bidirectionally with Gemini
Live API so the caller talks to an AI agent in real time.

Features:
  - Live injection (/inject) to steer the agent mid-call
  - Optional endpoint auth via AUTH_TOKEN env var
  - Per-call transcripts + raw audio recordings in recordings/
  - Optional parallel Whisper transcription of caller audio

Usage:
  1. Set .env with ACS + Gemini credentials (see .env.example)
  2. python main.py
  3. POST /call  or  POST /call?target=+1XXXXXXXXXX
"""

import os
import json
import time
import base64
import audioop
import logging
import threading
import queue
import asyncio
import re
import subprocess
import wave
from datetime import datetime
from functools import wraps
from flask import Flask, request, Response, jsonify
from flask_sock import Sock
from dotenv import load_dotenv
from azure.communication.callautomation import (
    CallAutomationClient,
    PhoneNumberIdentifier,
    CallInvite,
    MediaStreamingOptions,
    StreamingTransportType,
    MediaStreamingContentType,
    MediaStreamingAudioChannelType,
    AudioFormat,
)

load_dotenv()

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
ACS_CONNECTION_STRING = os.getenv("ACS_CONNECTION_STRING", "")
ACS_PHONE_NUMBER = os.getenv("ACS_PHONE_NUMBER", "")
TARGET_PHONE_NUMBER = os.getenv("TARGET_PHONE_NUMBER", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = "gemini-3.1-flash-live-preview"
GEMINI_WS_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
    f"?key={GEMINI_API_KEY}"
)
PORT = int(os.getenv("PORT", "8080"))

# Optional shared-secret for /call, /inject, /hangup. Empty → endpoints are open.
AUTH_TOKEN = os.getenv("AUTH_TOKEN", "")

# Parallel Whisper transcription of caller audio (independent of Gemini's own ASR).
WHISPER_ENABLED = os.getenv("WHISPER_ENABLED", "0").lower() in ("1", "true", "yes")
WHISPER_MODEL_SIZE = os.getenv("WHISPER_MODEL", "base")
WHISPER_CHUNK_SECONDS = float(os.getenv("WHISPER_CHUNK_SECONDS", "4"))

RECORDINGS_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "recordings"
)
os.makedirs(RECORDINGS_DIR, exist_ok=True)

DEFAULT_SYSTEM_PROMPT = (
    "You are an AI phone agent calling on behalf of the user. "
    "Keep your responses conversational, concise, and natural — "
    "like a real phone conversation. Don't use markdown or special "
    "formatting since this is voice-only. Be warm and personable."
)
active_system_prompt = DEFAULT_SYSTEM_PROMPT
GEMINI_VOICE = os.getenv("GEMINI_VOICE", "Kore")

# ---------------------------------------------------------------------------
# Flask + WebSocket
# ---------------------------------------------------------------------------
app = Flask(__name__)
sock = Sock(app)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

tunnel_url = None
call_connection_id = None

# Thread-safe queue for injecting text into the live Gemini session.
inject_queue: "queue.Queue[str]" = queue.Queue()


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
def require_auth(f):
    """Gate an endpoint behind AUTH_TOKEN. Token from X-Auth header or ?auth=."""
    @wraps(f)
    def wrapped(*args, **kwargs):
        if AUTH_TOKEN:
            supplied = request.headers.get("X-Auth") or request.args.get("auth", "")
            if supplied != AUTH_TOKEN:
                return jsonify({"error": "unauthorized"}), 401
        return f(*args, **kwargs)
    return wrapped


# ---------------------------------------------------------------------------
# Per-call recording (transcript JSONL + raw PCM → WAV on disconnect)
# ---------------------------------------------------------------------------
current_recording: dict = {}
recording_lock = threading.Lock()


def start_recording(call_id: str):
    """Initialize buffers for a new call."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    short = (call_id or "unknown")[:8]
    base = os.path.join(RECORDINGS_DIR, f"call_{ts}_{short}")
    with recording_lock:
        current_recording.clear()
        current_recording.update({
            "call_id": call_id,
            "start_ts": time.time(),
            "transcript_path": base + ".jsonl",
            "caller_wav_path": base + "_caller.wav",
            "nethen_wav_path": base + "_nethen.wav",
            "caller_pcm": bytearray(),
            "nethen_pcm": bytearray(),
        })
    logger.info("Recording started: %s", base)
    log_event("call_start", {"call_id": call_id})


def log_event(kind: str, data):
    """Append a JSONL entry to the active call transcript."""
    with recording_lock:
        path = current_recording.get("transcript_path")
    if not path:
        return
    entry = {"ts": time.time(), "kind": kind}
    if isinstance(data, str):
        entry["text"] = data
    elif isinstance(data, dict):
        entry.update(data)
    else:
        entry["data"] = str(data)
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as e:
        logger.warning("transcript write failed: %s", e)


def append_pcm(direction: str, pcm: bytes):
    """Accumulate PCM bytes for caller or nethen WAV file (both 16kHz mono)."""
    key = f"{direction}_pcm"
    with recording_lock:
        buf = current_recording.get(key)
        if buf is not None:
            buf.extend(pcm)


def finalize_recording():
    """Flush buffered PCM to WAV and write a call_end entry."""
    with recording_lock:
        if not current_recording:
            return
        rec = dict(current_recording)
        current_recording.clear()

    for direction in ("caller", "nethen"):
        pcm = rec.get(f"{direction}_pcm")
        wav_path = rec.get(f"{direction}_wav_path")
        if not pcm or not wav_path:
            continue
        try:
            with wave.open(wav_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(bytes(pcm))
            duration = len(pcm) / (16000 * 2)
            logger.info("Saved %s (%.1fs)", os.path.basename(wav_path), duration)
        except OSError as e:
            logger.warning("wav write failed: %s", e)

    log_path = rec.get("transcript_path")
    if log_path and os.path.exists(log_path):
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": time.time(), "kind": "call_end"}) + "\n")
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Optional parallel Whisper transcription of caller audio
# ---------------------------------------------------------------------------
_whisper_model = None
_whisper_model_lock = threading.Lock()


def _load_whisper():
    global _whisper_model
    if _whisper_model is not None:
        return _whisper_model
    with _whisper_model_lock:
        if _whisper_model is None:
            from faster_whisper import WhisperModel
            logger.info("Loading Whisper model (%s)...", WHISPER_MODEL_SIZE)
            _whisper_model = WhisperModel(
                WHISPER_MODEL_SIZE, device="cpu", compute_type="int8"
            )
    return _whisper_model


def whisper_worker(pcm_q: "queue.Queue[bytes]", stop_event: threading.Event):
    """Drain caller PCM chunks, transcribe in the background, log results."""
    try:
        import numpy as np
        model = _load_whisper()
    except Exception as e:
        logger.warning("Whisper disabled (%s)", e)
        # Drain queue so producer doesn't block
        while not stop_event.is_set():
            try:
                if pcm_q.get(timeout=0.5) is None:
                    return
            except queue.Empty:
                continue
        return

    sample_rate = 16000
    chunk_bytes = int(sample_rate * 2 * WHISPER_CHUNK_SECONDS)
    buf = bytearray()
    last_flush = time.time()

    def flush():
        nonlocal buf
        if not buf:
            return
        audio = np.frombuffer(bytes(buf), dtype=np.int16).astype(np.float32) / 32768.0
        buf = bytearray()
        try:
            segments, _ = model.transcribe(
                audio, language="en", beam_size=1, no_speech_threshold=0.5
            )
            text = " ".join(s.text.strip() for s in segments).strip()
        except Exception as e:
            logger.warning("Whisper transcribe error: %s", e)
            return
        if text:
            logger.info("[WhisperCaller]: %s", text)
            log_event("whisper_caller", text)

    while not stop_event.is_set():
        try:
            pcm = pcm_q.get(timeout=0.5)
        except queue.Empty:
            if buf and time.time() - last_flush > WHISPER_CHUNK_SECONDS * 1.5:
                flush()
                last_flush = time.time()
            continue
        if pcm is None:
            break
        buf.extend(pcm)
        if len(buf) >= chunk_bytes:
            flush()
            last_flush = time.time()
    flush()


# ---------------------------------------------------------------------------
# Gemini Live API bridge (runs in asyncio thread)
# ---------------------------------------------------------------------------
def run_gemini_bridge(to_gemini_q, from_gemini_q, stop_event):
    """Run the Gemini Live session in its own asyncio event loop."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(
            gemini_session(to_gemini_q, from_gemini_q, stop_event)
        )
    except Exception as e:
        logger.error("Gemini bridge error: %s", e)
    finally:
        loop.close()
        logger.info("Gemini bridge stopped")


async def gemini_session(to_gemini_q, from_gemini_q, stop_event):
    """Connect to Gemini Live API and bridge audio bidirectionally."""
    import websockets

    logger.info("Connecting to Gemini Live API (%s)...", GEMINI_MODEL)

    async with websockets.connect(GEMINI_WS_URL, max_size=None) as ws:
        config = {
            "setup": {
                "model": f"models/{GEMINI_MODEL}",
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": GEMINI_VOICE}
                        }
                    },
                },
                "systemInstruction": {
                    "parts": [{"text": active_system_prompt}]
                },
                "realtimeInputConfig": {
                    "automaticActivityDetection": {"disabled": False},
                },
                "outputAudioTranscription": {},
                "inputAudioTranscription": {},
            }
        }
        await ws.send(json.dumps(config))
        logger.info("Gemini config sent, waiting for setup response...")
        await ws.recv()
        logger.info("Gemini setup complete")

        # Kick Gemini into speaking first with a simulated greeting.
        await ws.send(json.dumps({"realtimeInput": {"text": "Hello?"}}))
        logger.info("Sent greeting trigger to make Gemini speak first")

        async def send_caller_audio():
            """Forward caller audio from ACS → Gemini."""
            loop = asyncio.get_event_loop()
            while not stop_event.is_set():
                try:
                    pcm = await loop.run_in_executor(
                        None, lambda: to_gemini_q.get(timeout=0.5)
                    )
                except queue.Empty:
                    continue
                if pcm is None:
                    logger.info("Caller audio stream ended")
                    await ws.send(json.dumps({
                        "realtimeInput": {"audioStreamEnd": True}
                    }))
                    break
                msg = {
                    "realtimeInput": {
                        "audio": {
                            "data": base64.b64encode(pcm).decode(),
                            "mimeType": "audio/pcm;rate=16000",
                        }
                    }
                }
                await ws.send(json.dumps(msg))

        async def recv_gemini_audio():
            """Receive Gemini audio + transcriptions → ACS + recorder."""
            resample_state = None
            try:
                async for message in ws:
                    if stop_event.is_set():
                        break
                    resp = json.loads(message)

                    if "serverContent" in resp:
                        sc = resp["serverContent"]

                        # Model audio output (24kHz PCM from Gemini).
                        if "modelTurn" in sc and "parts" in sc["modelTurn"]:
                            for part in sc["modelTurn"]["parts"]:
                                if "inlineData" in part:
                                    audio_24k = base64.b64decode(
                                        part["inlineData"]["data"]
                                    )
                                    # Resample 24kHz → 16kHz for ACS + recording.
                                    audio_16k, resample_state = audioop.ratecv(
                                        audio_24k, 2, 1, 24000, 16000,
                                        resample_state
                                    )
                                    append_pcm("nethen", audio_16k)
                                    from_gemini_q.put(("audio", audio_16k))

                        if "inputTranscription" in sc:
                            text = sc["inputTranscription"].get("text", "")
                            if text.strip():
                                logger.info("[Caller]: %s", text)
                                log_event("caller", text)

                        if "outputTranscription" in sc:
                            text = sc["outputTranscription"].get("text", "")
                            if text.strip():
                                logger.info("[Nethen]: %s", text)
                                log_event("nethen", text)

                        if sc.get("interrupted"):
                            logger.info("Caller interrupted — stopping audio")
                            from_gemini_q.put(("stop", None))

                    if "usageMetadata" in resp:
                        tokens = resp["usageMetadata"].get("totalTokenCount", 0)
                        if tokens:
                            logger.info("Gemini tokens: %d", tokens)

            except Exception as e:
                if not stop_event.is_set():
                    logger.error("Gemini recv error: %s", e)

        async def send_injections():
            """Forward out-of-band text prompts (from /inject) → Gemini."""
            loop = asyncio.get_event_loop()
            # Drain anything queued before the call started.
            while not inject_queue.empty():
                try:
                    inject_queue.get_nowait()
                except queue.Empty:
                    break
            while not stop_event.is_set():
                try:
                    text = await loop.run_in_executor(
                        None, lambda: inject_queue.get(timeout=0.5)
                    )
                except queue.Empty:
                    continue
                if text is None:
                    break
                logger.info("[Inject]: %s", text)
                log_event("inject", text)
                await ws.send(json.dumps({"realtimeInput": {"text": text}}))

        sender = asyncio.create_task(send_caller_audio())
        receiver = asyncio.create_task(recv_gemini_audio())
        injector = asyncio.create_task(send_injections())

        done, pending = await asyncio.wait(
            [sender, receiver, injector], return_when=asyncio.FIRST_COMPLETED
        )
        for t in pending:
            t.cancel()


# ---------------------------------------------------------------------------
# ACS WebSocket handler — bridges caller audio with Gemini + recorder + whisper
# ---------------------------------------------------------------------------
@sock.route("/ws")
def audio_ws(ws):
    """Handle bidirectional audio stream from ACS."""
    logger.info("ACS WebSocket connected — starting Gemini bridge")

    to_gemini_q = queue.Queue(maxsize=500)
    from_gemini_q = queue.Queue(maxsize=500)
    stop_event = threading.Event()

    gemini_thread = threading.Thread(
        target=run_gemini_bridge,
        args=(to_gemini_q, from_gemini_q, stop_event),
        daemon=True,
    )
    gemini_thread.start()

    # Optional parallel Whisper transcription of caller audio.
    whisper_q: "queue.Queue[bytes] | None" = None
    whisper_thread = None
    if WHISPER_ENABLED:
        whisper_q = queue.Queue(maxsize=500)
        whisper_thread = threading.Thread(
            target=whisper_worker,
            args=(whisper_q, stop_event),
            daemon=True,
        )
        whisper_thread.start()

    def acs_sender():
        """Forward Gemini audio responses back to ACS."""
        while not stop_event.is_set():
            try:
                kind, data = from_gemini_q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if kind == "audio" and data:
                    b64 = base64.b64encode(data).decode()
                    msg = json.dumps({
                        "Kind": "AudioData",
                        "AudioData": {"Data": b64},
                        "StopAudio": None,
                    })
                    ws.send(msg)
                elif kind == "stop":
                    msg = json.dumps({
                        "Kind": "StopAudio",
                        "AudioData": None,
                        "StopAudio": {},
                    })
                    ws.send(msg)
            except Exception as e:
                logger.error("ACS send error: %s", e)
                break

    sender_thread = threading.Thread(target=acs_sender, daemon=True)
    sender_thread.start()

    # Main loop: receive ACS caller audio → forward to Gemini (+ recorder + whisper).
    while True:
        try:
            raw = ws.receive(timeout=120)
        except Exception:
            break
        if raw is None:
            break

        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue

        kind = msg.get("kind", "")

        if kind == "AudioMetadata":
            meta = msg.get("audioMetadata", {})
            logger.info("ACS audio: encoding=%s rate=%d channels=%d",
                        meta.get("encoding"), meta.get("sampleRate"),
                        meta.get("channels"))

        elif kind == "AudioData":
            ad = msg.get("audioData", {})
            data_b64 = ad.get("data", "")
            silent = ad.get("silent", False)

            if data_b64 and not silent:
                pcm = base64.b64decode(data_b64)
                append_pcm("caller", pcm)
                try:
                    to_gemini_q.put_nowait(pcm)
                except queue.Full:
                    pass
                if whisper_q is not None:
                    try:
                        whisper_q.put_nowait(pcm)
                    except queue.Full:
                        pass

    logger.info("ACS WebSocket disconnected")
    stop_event.set()
    to_gemini_q.put(None)
    if whisper_q is not None:
        whisper_q.put(None)
    gemini_thread.join(timeout=5)
    if whisper_thread is not None:
        whisper_thread.join(timeout=10)


# ---------------------------------------------------------------------------
# ACS callback endpoint
# ---------------------------------------------------------------------------
@app.route("/api/callbacks", methods=["POST"])
def callbacks():
    global call_connection_id
    events = request.json or []

    for event_dict in events:
        event_type = event_dict.get("type", "")
        event_data = event_dict.get("data", {})
        conn_id = event_data.get("callConnectionId", "")

        logger.info("Event: %s", event_type)
        log_event("acs_event", {"type": event_type, "call_id": conn_id})

        if event_type == "Microsoft.Communication.CallConnected":
            call_connection_id = conn_id
            logger.info("Call connected — AI agent is live!")

        elif event_type == "Microsoft.Communication.CallDisconnected":
            logger.info("Call disconnected.")
            call_connection_id = None
            finalize_recording()

    return Response(status=200)


# ---------------------------------------------------------------------------
# Trigger: POST /call
# ---------------------------------------------------------------------------
@app.route("/call", methods=["POST"])
@require_auth
def make_call():
    if not ACS_CONNECTION_STRING:
        return {"error": "ACS_CONNECTION_STRING not set"}, 400
    if not GEMINI_API_KEY:
        return {"error": "GEMINI_API_KEY not set"}, 400
    if not tunnel_url:
        return {"error": "tunnel not ready"}, 503

    global active_system_prompt
    target = request.args.get("target", TARGET_PHONE_NUMBER)
    if not target:
        return {"error": "target phone required (via ?target= or TARGET_PHONE_NUMBER)"}, 400

    prompt = request.args.get("prompt")
    active_system_prompt = prompt if prompt else DEFAULT_SYSTEM_PROMPT

    ws_url = tunnel_url.replace("https://", "wss://") + "/ws"
    callback_url = f"{tunnel_url}/api/callbacks"

    logger.info("Calling %s (AI agent)", target)

    media_streaming = MediaStreamingOptions(
        transport_url=ws_url,
        transport_type=StreamingTransportType.WEBSOCKET,
        content_type=MediaStreamingContentType.AUDIO,
        audio_channel_type=MediaStreamingAudioChannelType.MIXED,
        start_media_streaming=True,
        enable_bidirectional=True,
        audio_format=AudioFormat.PCM16_K_MONO,
    )

    client = CallAutomationClient.from_connection_string(ACS_CONNECTION_STRING)
    caller = PhoneNumberIdentifier(ACS_PHONE_NUMBER)
    call_invite = CallInvite(
        target=PhoneNumberIdentifier(target),
        source_caller_id_number=caller,
    )

    result = client.create_call(call_invite, callback_url, media_streaming=media_streaming)
    logger.info("Call created — id: %s", result.call_connection_id)

    # Kick off per-call recording so transcript + WAVs collect from the start.
    start_recording(result.call_connection_id)
    log_event("system_prompt", active_system_prompt)

    return {
        "status": "calling",
        "callConnectionId": result.call_connection_id,
        "target": target,
        "agent": "Nethen",
        "voice": GEMINI_VOICE,
    }


# ---------------------------------------------------------------------------
# Inject text into the live Gemini session (mid-call prompt steering)
# ---------------------------------------------------------------------------
@app.route("/inject", methods=["POST"])
@require_auth
def inject():
    """Feed text into Gemini mid-call.

    Body: {"text": "..."}  (or ?text=... query param)
    The text is delivered via realtimeInput.text — Gemini will typically
    respond verbally unless told otherwise.
    """
    payload = request.get_json(silent=True) or {}
    text = payload.get("text") or request.args.get("text", "")
    text = text.strip()
    if not text:
        return {"error": "text required"}, 400
    if call_connection_id is None:
        return {"error": "no active call"}, 409
    inject_queue.put(text)
    return {"status": "queued", "text": text}


# ---------------------------------------------------------------------------
# Hangup endpoint
# ---------------------------------------------------------------------------
@app.route("/hangup", methods=["POST"])
@require_auth
def hangup():
    if not call_connection_id:
        return {"error": "No active call"}, 400
    client = CallAutomationClient.from_connection_string(ACS_CONNECTION_STRING)
    client.get_call_connection(call_connection_id).hang_up(is_for_everyone=True)
    return {"status": "hanging up"}


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return {
        "agent": "Nethen",
        "model": GEMINI_MODEL,
        "voice": GEMINI_VOICE,
        "acsPhone": ACS_PHONE_NUMBER or "(not set)",
        "target": TARGET_PHONE_NUMBER,
        "callActive": call_connection_id is not None,
        "whisperEnabled": WHISPER_ENABLED,
        "authRequired": bool(AUTH_TOKEN),
        "instructions": "POST /call to start AI phone call, POST /hangup to end",
    }


# ---------------------------------------------------------------------------
# Tunnel + startup
# ---------------------------------------------------------------------------
def start_tunnel(port):
    proc = subprocess.Popen(
        ["npx", "-y", "localtunnel", "--port", str(port)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, shell=True,
    )
    url = None
    for line in proc.stdout:
        line = line.strip()
        if line:
            logger.info("tunnel: %s", line)
        m = re.search(r"https://[^\s]+", line)
        if m:
            url = m.group(0)
            break
    if not url:
        raise RuntimeError("Tunnel failed to start")

    def _drain():
        for line in proc.stdout:
            pass
    threading.Thread(target=_drain, daemon=True).start()
    return url, proc


if __name__ == "__main__":
    logger.info("Starting AI Phone Agent (Nethen)...")
    tunnel_url, _ = start_tunnel(PORT)
    logger.info("Public URL: %s", tunnel_url)
    logger.info("WebSocket:  %s/ws", tunnel_url.replace("https://", "wss://"))

    if not GEMINI_API_KEY:
        logger.warning("GEMINI_API_KEY not set!")
    if not ACS_CONNECTION_STRING:
        logger.warning("ACS_CONNECTION_STRING not set!")
    if not AUTH_TOKEN:
        logger.warning("AUTH_TOKEN not set — /call, /inject, /hangup are OPEN")
    if WHISPER_ENABLED:
        logger.info("Whisper parallel transcription: ENABLED (%s)", WHISPER_MODEL_SIZE)

    logger.info("POST %s/call to start a call with Nethen AI agent", tunnel_url)
    app.run(host="0.0.0.0", port=PORT)
