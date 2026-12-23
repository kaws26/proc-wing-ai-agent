"""Start the FastAPI backend and Vite frontend together."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"


def backend_python() -> Path:
    if sys.platform == "win32":
        path = BACKEND / ".venv" / "Scripts" / "python.exe"
    else:
        path = BACKEND / ".venv" / "bin" / "python"
    if not path.is_file():
        raise RuntimeError("Backend is not set up. Run: python setup.py")
    return path


def npm_command() -> str:
    if sys.platform == "win32":
        return shutil.which("npm.cmd") or shutil.which("npm") or ""
    return shutil.which("npm") or ""


def terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main() -> int:
    python = backend_python()
    npm = npm_command()
    if not npm:
        raise RuntimeError("Node.js/npm is required but was not found on PATH.")
    if not (FRONTEND / "node_modules").is_dir():
        raise RuntimeError("Frontend is not set up. Run: python setup.py")

    print("Starting backend: http://127.0.0.1:8000")
    print("Starting frontend: http://localhost:5173")
    print("Press Ctrl+C to stop both services.")

    backend = subprocess.Popen(
        [
            str(python),
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
        ],
        cwd=BACKEND,
    )
    time.sleep(1)

    frontend = subprocess.Popen(
        [npm, "run", "dev", "--", "--host", "127.0.0.1"],
        cwd=FRONTEND,
    )

    try:
        while True:
            backend_code = backend.poll()
            frontend_code = frontend.poll()
            if backend_code is not None:
                raise RuntimeError(f"Backend exited unexpectedly with code {backend_code}.")
            if frontend_code is not None:
                raise RuntimeError(f"Frontend exited unexpectedly with code {frontend_code}.")
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping services...")
    finally:
        terminate(frontend)
        terminate(backend)

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(f"Start failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
