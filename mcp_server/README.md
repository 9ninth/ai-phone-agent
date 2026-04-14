# ai-phone-agent MCP server

A Model Context Protocol (MCP) server that wraps the `ai-phone-agent` Flask
HTTP API so MCP clients (Claude Code, etc.) can place phone calls, steer the
live agent, hang up, and browse recordings as first-class tools.

## Prerequisites

Start the Flask server in another terminal **before** the MCP client tries to
talk to this server:

```bash
python main.py
```

The MCP server does not start/stop the Flask process; it just calls it over
HTTP.

## Install

```bash
pip install -r mcp_server/requirements.txt
```

## Register with Claude Code

### Option 1 — `.mcp.json`

Drop this block into your project-level `.mcp.json` (or user settings):

```json
{
  "mcpServers": {
    "ai-phone-agent": {
      "command": "python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "C:/Users/juani/ai-phone-agent",
      "env": {
        "AI_PHONE_BASE_URL": "http://localhost:8080",
        "AI_PHONE_AUTH_TOKEN": ""
      }
    }
  }
}
```

Set `AI_PHONE_AUTH_TOKEN` to whatever `AUTH_TOKEN` you put in the Flask
server's `.env`. Leave empty if the Flask server runs with no auth.

### Option 2 — `claude mcp add`

```bash
claude mcp add ai-phone-agent \
  --env AI_PHONE_BASE_URL=http://localhost:8080 \
  --env AI_PHONE_AUTH_TOKEN=your-token-here \
  -- python -m mcp_server.server
```

Run this from the repo root so `cwd` resolves correctly.

## Environment variables

| Var | Default | Purpose |
|---|---|---|
| `AI_PHONE_BASE_URL` | `http://localhost:8080` | Flask server URL |
| `AI_PHONE_AUTH_TOKEN` | (empty) | Sent as `X-Auth` on mutation calls |
| `AI_PHONE_RECORDINGS_DIR` | `<repo>/recordings` | Where to scan for JSONL + WAVs |

## Tools

| Tool | Args | Description |
|---|---|---|
| `place_call` | `target: str`, `prompt?: str` | POST `/call` — dials `target`; optional system prompt |
| `inject_text` | `text: str` | POST `/inject` — feeds text to the live Gemini session |
| `hangup` | — | POST `/hangup` — ends the active call |
| `get_status` | — | GET `/` — agent/model/voice/active-call status |
| `list_recordings` | `limit?: int = 20` | Lists `call_*.jsonl` in the recordings dir with wav paths |
| `get_transcript` | `call_id_or_filename: str` | Parses a transcript JSONL; matches by full filename or 8-char short id |

## Example usage

> Place a call to +15551234567, then after the caller says hello, inject "Hey
> Nate, got your test call."

The client will chain `place_call` → watch `get_status` / `get_transcript` →
`inject_text` → `hangup` as needed.
