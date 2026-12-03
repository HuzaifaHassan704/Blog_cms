"""One command to run the blog:  python start.py

First run: creates .venv, installs packages, writes .env (random SECRET_KEY), creates the database and the
first administrator, then starts the server and opens the browser.

    python start.py                 start the site
    python start.py --demo          also add sample posts (only on an empty blog)
    python start.py test            run the test suite
    options: --port 8001  --reload  --no-browser
"""

import argparse
import hashlib
import os
import secrets
import subprocess
import sys
import threading
import time
import venv
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
STAMP = VENV / ".requirements.sha256"


def run(*args: str, check: bool = True, env: dict | None = None) -> int:
    result = subprocess.run([str(PY), *args], cwd=ROOT, env={**os.environ, **(env or {})})
    if check and result.returncode:
        sys.exit(result.returncode)
    return result.returncode


def ensure_environment(dev: bool) -> None:
    if not PY.exists():
        print("Creating virtual environment (.venv) ...")
        venv.EnvBuilder(with_pip=True).create(VENV)
    requirements = ROOT / ("requirements-dev.txt" if dev else "requirements.txt")
    digest = hashlib.sha256(requirements.read_bytes() + (ROOT / "requirements.txt").read_bytes()).hexdigest()
    if not STAMP.exists() or STAMP.read_text() != digest:
        print("Installing packages (first run takes a minute) ...")
        run("-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", str(requirements))
        STAMP.write_text(digest)


def ensure_env_file() -> None:
    env_file = ROOT / ".env"
    if env_file.exists():
        return
    lines = (ROOT / ".env.example").read_text().splitlines()
    out = [f"SECRET_KEY={secrets.token_hex(32)}" if line.startswith("SECRET_KEY=") else line for line in lines]
    env_file.write_text("\n".join(out) + "\n")
    print("Wrote .env with a random SECRET_KEY.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", choices=["run", "test"], default="run")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--demo", action="store_true", help="add sample content to an empty blog")
    args = parser.parse_args()

    ensure_environment(dev=args.command == "test")
    if args.command == "test":
        sys.exit(run("-m", "pytest", check=False))

    ensure_env_file()
    run("-m", "alembic", "upgrade", "head")  # creates / updates the database tables
    email = os.environ.get("ADMIN_EMAIL", "admin@example.com")
    password = os.environ.get("ADMIN_PASSWORD", "StrongPass123")
    marker = ROOT / ".admin_created"
    if not marker.exists():
        run("-m", "scripts.create_admin", email, "Site Admin", password, "admin")
        marker.write_text("done")
        print(f"\nFirst administrator: {email} / {password}  (username: admin)  <- change this password!\n")
    if args.demo:
        run("-m", "scripts.seed_demo")

    url = f"http://127.0.0.1:{args.port}/"
    if not args.no_browser:
        threading.Thread(target=lambda: (time.sleep(1.5), webbrowser.open(url)), daemon=True).start()
    print(f"Blog:  {url}\nAdmin: {url}admin   (Ctrl+C to stop)")
    command = ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(args.port)]
    if args.reload:
        command.append("--reload")
    sys.exit(run(*command, check=False))


if __name__ == "__main__":
    main()
