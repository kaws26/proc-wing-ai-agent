"""Set up the Follow-Up Agent backend and frontend from the repository root."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"


def run(command: list[str], cwd: Path) -> None:
    print(f"+ {' '.join(command)}")
    subprocess.run(command, cwd=cwd, check=True)


def find_node() -> str:
    for name in ("npm.cmd", "npm") if sys.platform == "win32" else ("npm",):
        if shutil.which(name):
            return name
    raise RuntimeError("Node.js/npm is required but was not found on PATH.")


def find_python() -> str:
    python = shutil.which("python")
    if python:
        return python
    python = shutil.which("python3")
    if python:
        return python
    raise RuntimeError("Python is required but was not found on PATH.")


def main() -> int:
    if not (BACKEND / "requirements.txt").is_file():
        raise RuntimeError("Missing backend/requirements.txt")
    if not (FRONTEND / "package.json").is_file():
        raise RuntimeError("Missing frontend/package.json")

    python = find_python()
    npm = find_node()
    venv_dir = BACKEND / ".venv"

    if sys.platform == "win32":
        venv_python = venv_dir / "Scripts" / "python.exe"
    else:
        venv_python = venv_dir / "bin" / "python"

    if not venv_python.is_file():
        print("+ Creating backend virtual environment")
        run([python, "-m", "venv", str(venv_dir)], ROOT)

    print("+ Installing backend dependencies")
    run([str(venv_python), "-m", "pip", "install", "--upgrade", "pip"], ROOT)
    run([str(venv_python), "-m", "pip", "install", "-r", "requirements.txt"], BACKEND)

    env_example = BACKEND / ".env.example"
    env_file = BACKEND / ".env"
    if not env_file.exists() and env_example.exists():
        shutil.copyfile(env_example, env_file)
        print("+ Created backend/.env from backend/.env.example")
    elif env_file.exists():
        print("+ Keeping existing backend/.env")

    print("+ Installing frontend dependencies")
    if (FRONTEND / "package-lock.json").is_file():
        run([npm, "ci"], FRONTEND)
    else:
        run([npm, "install"], FRONTEND)

    print("\nSetup complete.")
    print("Edit backend/.env if you need Groq or real SMTP/IMAP credentials.")
    print("Run: python start.py")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
