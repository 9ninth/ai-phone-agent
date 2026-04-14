# Nethen desktop app

A single-file Windows exe that wraps the `main.py` Flask server with the
`/dashboard` web UI and opens it in the user's default browser.

## Build

```powershell
pwsh desktop/build.ps1
# or
bash desktop/build.sh
# or directly
pyinstaller desktop/phone-agent.spec --clean --noconfirm
```

Output: `dist/ai-phone-agent.exe`.

## Run

Double-click the exe (or run from a terminal to watch logs):

```
dist/ai-phone-agent.exe
```

A console window prints server/tunnel status, then the default browser opens
`http://localhost:8080/dashboard`. Close the console (or press Ctrl+C) to
shut down cleanly.

## Configuration

The exe loads a `.env` file **from the same directory as the exe**. You can
either:

- Place a pre-filled `.env` next to `ai-phone-agent.exe` before first launch, or
- Launch the exe with no `.env`, open the config drawer in the dashboard, fill
  in the fields, and click **save**. The dashboard writes `.env` next to the
  exe in place.

Required keys: `ACS_CONNECTION_STRING`, `ACS_PHONE_NUMBER`, `GEMINI_API_KEY`.
Optional: `TARGET_PHONE_NUMBER`, `GEMINI_VOICE`, `AUTH_TOKEN`, `WHISPER_ENABLED`,
`WHISPER_MODEL`, `PORT`.

`AUTH_TOKEN` gates `/call`, `/inject`, `/hangup`, and `POST /dashboard/config`.
If you set it, the dashboard JS will need that same token available in
`sessionStorage.authToken` to mutate state.

## Runtime prerequisites

- **`npx` on PATH** — localtunnel is launched via `npx -y localtunnel` to
  expose the local server to Azure Communication Services. Install Node.js on
  the target machine or the tunnel will fail to start (the UI still loads, but
  `POST /call` will return 503 until a tunnel is up).
- Outbound HTTPS to `generativelanguage.googleapis.com` and ACS endpoints.
- ACS phone number provisioned with outbound calling and `CallAutomation`
  enabled.

## Known limitations

- Single call at a time — the recording layer uses module-level state.
- Ctrl+C in the console is the only clean shutdown. Closing the console window
  hard-kills child processes.
- Secrets in `.env` are stored in plaintext next to the exe. Protect the
  directory with NTFS ACLs if needed.
- `WHISPER_ENABLED=1` adds ~1GB of model downloads on first use and CPU
  overhead; keep disabled unless needed.
