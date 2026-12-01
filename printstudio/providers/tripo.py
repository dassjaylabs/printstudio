"""Tripo3D API: image -> detailed textured 3D model.
NOTE: Tripo's "P" models (P1/P2...) are its LOW-POLY line. Never use them for figurines."""
import asyncio
import os
from pathlib import Path

MODELS = {"Tripo v3.5 (highest detail)": "v3.5-20261108", "Tripo v3.1": "v3.1-20260211"}


def available():
    return (True, "") if os.environ.get("TRIPO_API_KEY") else (False, "set TRIPO_API_KEY")


async def _run(image_path, out_dir, model_version):
    from tripo3d import TripoClient
    async with TripoClient(api_key=os.environ["TRIPO_API_KEY"]) as c:
        task_id = await c.image_to_model(image=str(image_path), model_version=model_version,
                                         texture=True, pbr=True, texture_quality="detailed",
                                         geometry_quality="detailed", enable_image_autofix=True)
        task = await c.wait_for_task(task_id, timeout=900)
        if task.status.value != "success":
            raise RuntimeError(f"Tripo task {task_id} ended with status {task.status.value}")
        files = await c.download_task_models(task, str(out_dir))
        path = next((p for p in files.values() if p), None)
        if not path:
            raise RuntimeError("Tripo returned no model file")
        return path, task_id


def image_to_3d(image_path, out_glb, model_version="v3.5-20261108"):
    if model_version.lower().startswith("p"):
        raise ValueError("Tripo P-models are low-poly; refusing.")
    out_dir = Path(out_glb).parent / "tripo"
    out_dir.mkdir(exist_ok=True)
    path, task_id = asyncio.run(_run(image_path, out_dir, model_version))
    os.replace(path, out_glb)
    return out_glb, task_id


def is_credit_error(e):
    return "2010" in str(e) or "enough credit" in str(e).lower()
