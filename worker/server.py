"""Local GPU worker: open-source models behind a small HTTP API, used by the PrintStudio app.
  - text -> image ........ SDXL (or FLUX.1-schnell via mflux on Mac if you have HF access)
  - image -> 3D shape .... Hunyuan3D-2 (Tencent Hunyuan 3D 2.0 Community License)
  - 3D texture ........... Hunyuan3D paint: MLX port on Apple Silicon; on CUDA, the upstream painter
Runs natively on Apple Silicon (MPS/MLX) or in the CUDA container (docker compose --profile gpu).
Start: uvicorn worker.server:app --host 0.0.0.0 --port 8765"""
import io
import os
import tempfile
import threading
import zipfile
from pathlib import Path

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
import torch  # noqa: E402  (torch + hy3dgen before pymeshlab, or macOS segfaults)
import hy3dgen.shapegen  # noqa: E402,F401
from fastapi import FastAPI, File, Form, HTTPException, UploadFile  # noqa: E402
from fastapi.responses import Response  # noqa: E402

from . import local_models as lm  # noqa: E402

app = FastAPI(title="PrintStudio local GPU worker")
_gpu = threading.Lock()   # one GPU job at a time (memory)


def _cuda_texture_available():
    try:
        import hy3dgen.texgen  # noqa: F401
        return torch.cuda.is_available()
    except Exception:
        return False


@app.get("/health")
def health():
    return {"device": lm.DEVICE, "texture": lm.texture_available() or _cuda_texture_available()}


@app.post("/text-to-image")
def text_to_image(prompt: str = Form(...), seed: int = Form(0)):
    with _gpu, tempfile.TemporaryDirectory() as t:
        out = os.path.join(t, "img.png")
        lm.text_to_images(prompt, [out], seed=seed)
        return Response(Path(out).read_bytes(), media_type="image/png")


@app.post("/image-to-3d")
def image_to_3d(image: UploadFile = File(...), quality: str = Form("high"), seed: int = Form(0),
                texture: bool = Form(True)):
    if quality not in ("draft", "high", "ultra"):
        raise HTTPException(400, "quality must be draft|high|ultra")
    with _gpu, tempfile.TemporaryDirectory() as t:
        t = Path(t)
        (t / "nobg.png").write_bytes(image.file.read())
        lm.image_to_mesh(str(t / "nobg.png"), str(t / "raw.glb"), seed=seed, quality=quality)
        if texture:
            try:
                if lm.texture_available():          # Apple Silicon (MLX)
                    lm.texture_mesh(t / "raw.glb", t / "nobg.png", str(t / "textured.glb"))
                elif _cuda_texture_available():     # NVIDIA (upstream painter)
                    lm.texture_mesh_cuda(t / "raw.glb", t / "nobg.png", str(t / "textured.glb"))
            except Exception as e:  # untextured shape still prints; colours fall back to projection
                print("texture failed:", e)
            finally:
                lm.unload()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            for f in ("raw.glb", "textured.glb"):
                if (t / f).exists():
                    z.write(t / f, f)
        return Response(buf.getvalue(), media_type="application/zip")
