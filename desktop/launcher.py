"""
Nethen desktop launcher.

Boots the Flask server (main.py) in this process's thread, polls the dashboard
URL until it responds, opens the default browser, and keeps the console open
until Ctrl+C / window close terminates it.

When frozen by PyInstaller this becomes the exe entry point. Unfrozen, it's
still a useful dev wrapper.
"""

from __future__ import annotations

import os
import sys
import time
import signal
import logging
import threading
import webbrowser
from urllib.request import urlopen
from urllib.error import URLError


BANNER = r"""
================================================================
  NETHEN  //  AI Phone Agent
  desktop launcher
================================================================
"""


def _resource_root() -> str:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return base
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(here)  # repo root


def _ensure_repo_on_path() -> None:
    root = _resource_root()
    if root not in sys.path:
        sys.path.insert(0, root)


def _load_dotenv_next_to_exe() -> None:
    """When frozen, prefer a .env sitting next to the exe."""
    if getattr(sys, "frozen", False):
        env_path = os.path.join(os.path.dirname(sys.executable), ".env")
        if os.path.exists(env_path):
            try:
                from dotenv import load_dotenv
                load_dotenv(env_path, override=True)
            except Exception:
                pass


def _poll_ready(url: str, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urlopen(url, timeout=1.5) as r:
                if 200 <= r.status < 500:
                    return True
        except (URLError, OSError):
            pass
        time.sleep(0.35)
    return False


def _check_port_free(port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def main() -> int:
    print(BANNER, flush=True)

    _ensure_repo_on_path()
    _load_dotenv_next_to_exe()

    port = int(os.getenv("PORT", "8080"))

    if not _check_port_free(port):
        print(
            f"\n[error] Port {port} is busy. Close whatever is using it, "
            f"or set PORT in .env next to the exe.\n",
            flush=True,
        )
        return 2

    # Import main AFTER path/env are set so load_dotenv() inside picks up values.
    print(f"[launcher] Starting server on port {port} ...", flush=True)
    import main as server  # type: ignore

    # Optional localtunnel; if npx is missing we still serve locally.
    tunnel_proc = None
    try:
        url, tunnel_proc = server.start_tunnel(port)
        server.tunnel_url = url
        print(f"[launcher] Public tunnel: {url}", flush=True)
    except Exception as exc:  # pragma: no cover - best effort
        print(f"[launcher] tunnel unavailable ({exc}); local UI only", flush=True)

    dashboard_url = f"http://localhost:{port}/dashboard"

    def _serve() -> None:
        logging.getLogger("werkzeug").setLevel(logging.WARNING)
        # use_reloader=False because we're in a subprocess-ish embedded context
        server.app.run(host="0.0.0.0", port=port, threaded=True, use_reloader=False)

    server_thread = threading.Thread(target=_serve, daemon=True, name="flask-server")
    server_thread.start()

    if _poll_ready(dashboard_url):
        print(f"[launcher] Server ready at http://localhost:{port}", flush=True)
        print(f"[launcher] Opening dashboard: {dashboard_url}", flush=True)
        try:
            webbrowser.open(dashboard_url, new=1, autoraise=True)
        except Exception:
            pass
    else:
        print(
            "[launcher] Server did not come up within 15s. "
            "Leaving console open so you can see logs.",
            flush=True,
        )

    print("[launcher] Press Ctrl+C to shut down.", flush=True)

    stop = threading.Event()

    def _handle_signal(signum, _frame):
        print(f"\n[launcher] Signal {signum} received, shutting down...", flush=True)
        stop.set()

    try:
        signal.signal(signal.SIGINT, _handle_signal)
    except (ValueError, AttributeError):
        pass
    try:
        signal.signal(signal.SIGTERM, _handle_signal)
    except (ValueError, AttributeError):
        pass

    try:
        while not stop.is_set():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if tunnel_proc is not None:
            try:
                tunnel_proc.terminate()
            except Exception:
                pass
        print("[launcher] Goodbye.", flush=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())
