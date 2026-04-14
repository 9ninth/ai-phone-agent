"""
MCP server that wraps the ai-phone-agent Flask HTTP API.

Exposes tools for placing calls, injecting text mid-call, hanging up, checking
status, and browsing per-call recordings. Talks to a locally running Flask
server (main.py) over HTTP via httpx. Stdio transport.

Environment:
  AI_PHONE_BASE_URL       Flask base URL (default http://localhost:8080)
  AI_PHONE_AUTH_TOKEN     Optional; sent as X-Auth on mutation calls
  AI_PHONE_RECORDINGS_DIR Optional; defaults to <repo>/recordings
"""

import json
import os
import re
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

BASE_URL = os.getenv("AI_PHONE_BASE_URL", "http://localhost:8080").rstrip("/")
AUTH_TOKEN = os.getenv("AI_PHONE_AUTH_TOKEN", "")

_DEFAULT_RECORDINGS = Path(__file__).resolve().parent.parent / "recordings"
RECORDINGS_DIR = Path(
    os.getenv("AI_PHONE_RECORDINGS_DIR", str(_DEFAULT_RECORDINGS))
)

mcp = FastMCP("ai-phone-agent")

_client: httpx.Client | None = None


def _http() -> httpx.Client:
    """Lazily build the shared httpx client so module import stays offline."""
    global _client
    if _client is None:
        _client = httpx.Client(base_url=BASE_URL, timeout=30.0)
    return _client


def _auth_headers() -> dict[str, str]:
    return {"X-Auth": AUTH_TOKEN} if AUTH_TOKEN else {}


def _request(method: str, path: str, **kwargs: Any) -> dict[str, Any] | list[Any]:
    """Call the Flask API and translate transport/HTTP errors into tool errors."""
    try:
        resp = _http().request(method, path, **kwargs)
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        raise RuntimeError(
            f"cannot reach ai-phone-agent at {BASE_URL} "
            f"(is `python main.py` running?): {e}"
        ) from e
    except httpx.HTTPError as e:
        raise RuntimeError(
            f"HTTP error talking to {BASE_URL} (is `python main.py` running?): {e}"
        ) from e

    if resp.status_code == 401:
        raise RuntimeError("auth failed - check AI_PHONE_AUTH_TOKEN")

    if resp.status_code >= 400:
        # Surface the server's error body verbatim so callers see root cause.
        body = resp.text.strip() or f"HTTP {resp.status_code}"
        raise RuntimeError(f"{resp.status_code}: {body}")

    if not resp.content:
        return {}
    try:
        return resp.json()
    except ValueError:
        return {"raw": resp.text}


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
@mcp.tool()
def place_call(target: str, prompt: str | None = None) -> dict[str, Any]:
    """Place an outbound AI phone call.

    Args:
      target: E.164 phone number, e.g. "+15551234567".
      prompt: Optional system prompt to steer the agent for this call.
    """
    params: dict[str, str] = {"target": target}
    if prompt:
        params["prompt"] = prompt
    return _request("POST", "/call", params=params, headers=_auth_headers())


@mcp.tool()
def inject_text(text: str) -> dict[str, Any]:
    """Inject text into the live Gemini session mid-call.

    The agent will typically speak the text (or a response to it) aloud.
    """
    return _request(
        "POST",
        "/inject",
        json={"text": text},
        headers=_auth_headers(),
    )


@mcp.tool()
def hangup() -> dict[str, Any]:
    """End the currently active call."""
    return _request("POST", "/hangup", headers=_auth_headers())


@mcp.tool()
def get_status() -> dict[str, Any]:
    """Fetch the agent's current status (active call, model, voice, etc.)."""
    return _request("GET", "/")


_CALL_FILENAME_RE = re.compile(
    r"^call_(?P<ts>\d{8}_\d{6})_(?P<short>[0-9a-fA-F]{1,8})\.jsonl$"
)


def _parse_start_iso(ts: str) -> str:
    # "20260414_153012" -> "2026-04-14T15:30:12"
    return (
        f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]}T"
        f"{ts[9:11]}:{ts[11:13]}:{ts[13:15]}"
    )


@mcp.tool()
def list_recordings(limit: int = 20) -> list[dict[str, Any]]:
    """List the most recent call recordings, newest first.

    Each entry includes the call short id, ISO start time, and paths to the
    transcript JSONL plus caller/agent WAV files.
    """
    if not RECORDINGS_DIR.exists():
        return []

    entries: list[dict[str, Any]] = []
    for path in RECORDINGS_DIR.glob("call_*.jsonl"):
        m = _CALL_FILENAME_RE.match(path.name)
        if not m:
            continue
        stem = path.with_suffix("").name
        caller_wav = RECORDINGS_DIR / f"{stem}_caller.wav"
        nethen_wav = RECORDINGS_DIR / f"{stem}_nethen.wav"
        entries.append({
            "call_id": m.group("short"),
            "start_iso": _parse_start_iso(m.group("ts")),
            "transcript_path": str(path),
            "caller_wav_path": str(caller_wav) if caller_wav.exists() else None,
            "nethen_wav_path": str(nethen_wav) if nethen_wav.exists() else None,
            "file_mtime": path.stat().st_mtime,
        })

    entries.sort(key=lambda e: e["file_mtime"], reverse=True)
    if limit > 0:
        entries = entries[:limit]
    return entries


@mcp.tool()
def get_transcript(call_id_or_filename: str) -> list[dict[str, Any]]:
    """Return the parsed JSONL transcript events for a call.

    Matches either an exact filename (e.g. "call_20260414_153012_abc12345.jsonl")
    or the 8-char short id embedded in the filename.
    """
    if not RECORDINGS_DIR.exists():
        raise RuntimeError(f"recordings dir not found: {RECORDINGS_DIR}")

    needle = call_id_or_filename.strip()
    candidate = RECORDINGS_DIR / needle
    if candidate.is_file():
        target = candidate
    else:
        matches = []
        for path in RECORDINGS_DIR.glob("call_*.jsonl"):
            m = _CALL_FILENAME_RE.match(path.name)
            if m and m.group("short").lower() == needle.lower():
                matches.append(path)
        if not matches:
            raise RuntimeError(
                f"no transcript found matching {call_id_or_filename!r} "
                f"in {RECORDINGS_DIR}"
            )
        # Newest wins if the same short id ever repeats.
        matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        target = matches[0]

    events: list[dict[str, Any]] = []
    with target.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                events.append({"kind": "parse_error", "raw": line})
    return events


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
