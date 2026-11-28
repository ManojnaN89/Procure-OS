"""Where the links in emails point: one public base address for the whole process, whatever company a mail is for.

Set `PUBLIC_BASE_URL` in `.env` (for example `https://procure.example.com`). When it is not set, a server started on
another port (`uvicorn ... --port 8091`) mails links to that port, not to 8000.
"""

import os
import sys

from p2p.config import get_settings

DEFAULT_PORT = 8000


def _running_port() -> int:
    """The port this server was started on (its --port argument or PORT), else the usual 8000."""
    args = sys.argv
    for i, arg in enumerate(args):
        if arg == "--port" and i + 1 < len(args) and args[i + 1].isdigit():
            return int(args[i + 1])
        if arg.startswith("--port=") and arg[7:].isdigit():
            return int(arg[7:])
    port = os.environ.get("PORT", "")
    return int(port) if port.isdigit() else DEFAULT_PORT


def base() -> str:
    """The public base address, without a trailing slash."""
    configured = get_settings().public_base_url.strip()
    return (configured or f"http://127.0.0.1:{_running_port()}").rstrip("/")


def url(path: str) -> str:
    """A full address for a path ('/supplier/<token>') or an app route ('#/requisitions/REQ-1')."""
    return f"{base()}{path if path.startswith('/') else '/' + path}"
