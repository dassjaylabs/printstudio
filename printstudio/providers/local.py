"""Client for the local GPU worker (worker/server.py): open-source models on your own hardware.
  - Apple Silicon: run the worker natively (scripts/setup_worker_mac.sh) - Docker can't reach the Mac GPU.
  - NVIDIA/Linux:  docker compose --profile gpu up"""
import io
import zipfile
from pathlib import Path

import httpx

from ..config import LOCAL_WORKER_URL

_health_cache = {}


def health(max_age=15):
    """Cached worker health (the UI asks often; don't block it on a dead worker)."""
    import time
    if not LOCAL_WORKER_URL:
        return None
    if _health_cache and time.time() - _health_cache["t"] < max_age:
        return _health_cache["v"]
    try:
        r = httpx.get(LOCAL_WORKER_URL + "/health", timeout=2)
        v = r.json() if r.status_code == 200 else None
    except Exception:
        v = None
    _health_cache.update(t=time.time(), v=v)
    return v


def test_connection():
    _health_cache.clear()
    h = health()
    if not h:
        raise RuntimeError(f"worker not reachable at {LOCAL_WORKER_URL or '(LOCAL_WORKER_URL unset)'}")
    return f"OK · device {h['device']} · texture {'yes' if h.get('texture') else 'no'}"


def available():
    if not LOCAL_WORKER_URL:
        return False, "set LOCAL_WORKER_URL and start the GPU worker"
    h = health()
    return (True, h.get("device", "")) if h else (False, f"worker not reachable at {LOCAL_WORKER_URL}")


def text_to_image(prompt, out_path, seed=0):
    r = httpx.post(LOCAL_WORKER_URL + "/text-to-image", data={"prompt": prompt, "seed": seed}, timeout=900)
    r.raise_for_status()
    Path(out_path).write_bytes(r.content)
    return out_path


def image_to_3d(nobg_png, out_dir, quality="high", seed=0, texture=True):
    """Returns (shape_glb, textured_glb_or_None). Shape is the full-detail mesh used for printing."""
    with open(nobg_png, "rb") as f:
        r = httpx.post(LOCAL_WORKER_URL + "/image-to-3d", files={"image": ("nobg.png", f, "image/png")},
                       data={"quality": quality, "seed": seed, "texture": str(bool(texture)).lower()}, timeout=1800)
    if r.status_code != 200:
        raise RuntimeError(f"Local worker error {r.status_code}: {r.text[-500:]}")
    out = Path(out_dir)
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        z.extractall(out)
    tex = out / "textured.glb"
    return str(out / "raw.glb"), (str(tex) if tex.exists() else None)
