"""All settings come from environment variables (see .env.example)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data")).resolve()
JOBS_DIR = DATA_DIR / "jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
PROFILES_DIR = Path(os.environ.get("PROFILES_DIR", ROOT / "profiles"))

APP_NAME = os.environ.get("APP_NAME", "PrintStudio")
# SQLite when no DATABASE_URL (native run); docker-compose sets Postgres.
DATABASE_URL = os.environ.get("DATABASE_URL") or f"sqlite:///{DATA_DIR / 'printstudio.db'}"
# Local AI models run in a separate GPU worker (native on Mac/Apple Silicon, or the CUDA container).
LOCAL_WORKER_URL = os.environ.get("LOCAL_WORKER_URL", "").rstrip("/")
PRUSA_SLICER = os.environ.get("PRUSA_SLICER") or next(
    (p for p in ("/Applications/PrusaSlicer.app/Contents/MacOS/PrusaSlicer", "/usr/bin/prusa-slicer")
     if Path(p).exists()), "prusa-slicer")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "7860"))
