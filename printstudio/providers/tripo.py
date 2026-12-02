"""Tripo3D API: image -> detailed textured 3D model.
NOTE: Tripo's "P" models (P1/P2...) are its LOW-POLY line. Never use them for figurines.

Paid-step safety: submit() returns a task id that the caller persists BEFORE waiting, and
resume() only polls/downloads an existing task. A retry or restart never pays twice."""
import asyncio
import os
from pathlib import Path

MODELS = {"tripo-v3.5": ("Tripo v3.5 (highest detail)", "v3.5-20261108"),
          "tripo-v3.1": ("Tripo v3.1", "v3.1-20260211")}
CREDITS_PER_MODEL = 120       # textured + detailed geometry, approx.
USD_PER_CREDIT = 0.01


def available():
    return (True, "") if os.environ.get("TRIPO_API_KEY") else (False, "set TRIPO_API_KEY")


def _client():
    from tripo3d import TripoClient
    return TripoClient(api_key=os.environ["TRIPO_API_KEY"])


def test_connection():
    async def go():
        async with _client() as c:
            b = await c.get_balance()
            return f"balance: {getattr(b, 'balance', b)} credits"
    return asyncio.run(go())


def submit(image_path, model_version):
    if model_version.lower().startswith("p"):
        raise ValueError("Tripo P-models are low-poly; refusing.")

    async def go():
        async with _client() as c:
            return await c.image_to_model(image=str(image_path), model_version=model_version,
                                          texture=True, pbr=True, texture_quality="detailed",
                                          geometry_quality="detailed", enable_image_autofix=True)
    return asyncio.run(go())


def resume(task_id, out_glb, timeout=1200):
    """Wait for an existing task and download its model (no new charge)."""
    async def go():
        async with _client() as c:
            task = await c.wait_for_task(task_id, timeout=timeout)
            if task.status.value != "success":
                raise RuntimeError(f"Tripo task {task_id} ended with status {task.status.value}")
            out_dir = Path(out_glb).parent / "tripo"
            out_dir.mkdir(exist_ok=True)
            files = await c.download_task_models(task, str(out_dir))
            path = next((p for p in files.values() if p), None)
            if not path:
                raise RuntimeError("Tripo returned no model file")
            os.replace(path, out_glb)
            return out_glb
    return asyncio.run(go())


def is_credit_error(e):
    return "2010" in str(e) or "enough credit" in str(e).lower()
