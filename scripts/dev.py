"""Start everything for development: Docker services, migrations (the app's own database login, its grants), backend
(port 8000, which also serves the web app) and the job worker.

    python scripts/dev.py

Stop with Ctrl-C.
"""

import os
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
PY = BACKEND / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / "python"
PORTS = {8000: "the backend"}


def _in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _stop(p: "subprocess.Popen[bytes]") -> None:
    """End a process and what it started (the reloader leaves a child that keeps the port)."""
    if p.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, check=False)  # noqa: S603, S607
    else:
        p.terminate()


def _app_password_set() -> bool:
    if os.environ.get("APP_DATABASE_PASSWORD"):
        return True
    env = ROOT / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.is_file() else []
    return any(line.strip().startswith("APP_DATABASE_PASSWORD=") and line.split("=", 1)[1].strip() for line in lines)


def main() -> int:
    busy = [f"port {port} ({what})" for port, what in PORTS.items() if _in_use(port)]
    if busy:
        print(
            "Something is already running on " + " and ".join(busy) + ".\n"
            "It is probably an earlier `python scripts/dev.py` that was not stopped, and it may be serving old code.\n"
            "Stop it first (close its terminal, or end the python process that listens on that port), then run this again."
        )
        return 1
    if not _app_password_set():
        print(
            "Add APP_DATABASE_PASSWORD=<a password you choose> to .env: the app signs in to the database with its own "
            "restricted login (see .env.example)."
        )
        return 1
    subprocess.run(["docker", "compose", "up", "-d", "--wait"], cwd=ROOT, check=True)  # noqa: S607
    for step in (["control", "migrate"], ["tenant", "migrate-all"]):  # the app login, its grants, stored addresses
        subprocess.run([str(PY), "-m", "p2p.cli", *step], cwd=BACKEND, check=True)  # noqa: S603
    procs = [
        subprocess.Popen(  # noqa: S603
            [str(PY), "-m", "uvicorn", "p2p.main:app", "--reload", "--port", "8000"], cwd=BACKEND
        ),
        subprocess.Popen([str(PY), "-m", "p2p.cli", "worker"], cwd=BACKEND),  # noqa: S603
    ]
    print(
        "\nApp      http://127.0.0.1:8000\nBackend  http://127.0.0.1:8000/api/health\nMailpit  http://127.0.0.1:8025\n"
    )
    try:
        for p in procs:
            p.wait()
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            _stop(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
