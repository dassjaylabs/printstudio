"""Web service: REST API + the Gradio UI, in one FastAPI app.

  UI      /            login with ADMIN_USER / ADMIN_PASSWORD (if ADMIN_PASSWORD is set)
  API     /api/...     Bearer API_TOKEN (if API_TOKEN is set; otherwise the API is disabled)
  Health  /healthz     no auth (used by Docker)

Run: python -m printstudio   (uvicorn)"""
import hmac
import logging
import os
import shutil
from pathlib import Path
from typing import Optional

import gradio as gr
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import __version__, db, providers, tasks
from .config import APP_NAME, HOST, JOBS_DIR, PORT
from .ui_parts import CSS

log = logging.getLogger("printstudio")
API_TOKEN = os.environ.get("API_TOKEN", "")
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

app = FastAPI(title=f"{APP_NAME} API", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")


def require_token(authorization: str = Header(default="")):
    if not API_TOKEN:
        raise HTTPException(503, "REST API disabled: set API_TOKEN in .env")
    if not hmac.compare_digest(authorization.removeprefix("Bearer ").strip(), API_TOKEN):
        raise HTTPException(401, "bad token")


@app.get("/healthz")
def healthz():
    db.ping()
    return {"ok": True, "version": __version__}




@app.get("/api/providers", dependencies=[Depends(require_token)])
def api_providers():
    return {"defaults": providers.defaults(),
            "steps": {s: [{"id": o.id, "label": o.label, "where": o.where, "available": o.check()[0],
                           "reason": o.check()[1], "est_usd": o.est_usd} for o in opts]
                      for s, opts in providers.STEPS.items()},
            "presets": {k: {"label": v[0], "providers": v[1], "ready": providers.preset_ready(k)[0]}
                        for k, v in providers.PRESETS.items()}}


def _job_out(j):
    if not j:
        raise HTTPException(404, "order not found")
    j = dict(j)
    j["files"] = sorted(p.name for p in (JOBS_DIR / j["id"]).glob("*") if p.is_file())
    j["tasks"] = [{k: t[k] for k in ("id", "type", "status", "stage", "note", "error", "created_at", "finished_at")}
                  for t in db.tasks_for(j["id"])]
    return j


@app.get("/api/orders", dependencies=[Depends(require_token)])
def api_orders(status: Optional[str] = None, q: Optional[str] = None, limit: int = 100):
    return [{k: j[k] for k in ("id", "kind", "title", "status", "customer_name", "channel", "external_id",
                               "price", "created_at", "updated_at")} for j in db.recent(limit, status, q)]


@app.post("/api/orders", dependencies=[Depends(require_token)], status_code=201)
def api_create_order(text: str = Form(""), photo: Optional[UploadFile] = File(None),
                     customer_name: str = Form(""), customer_email: str = Form(""), channel: str = Form(""),
                     external_id: str = Form(""), price: Optional[float] = Form(None),
                     preset: Optional[str] = Form(None), brief: Optional[str] = Form(None),
                     design: Optional[str] = Form(None), mesh: Optional[str] = Form(None), qa: Optional[str] = Form(None)):
    """Create an order and start reading it. Pick providers with `preset` or per step."""
    if not text.strip() and not photo:
        raise HTTPException(400, "text or photo required")
    ch = dict(providers.defaults())
    if preset:
        if preset not in providers.PRESETS:
            raise HTTPException(400, f"unknown preset; use one of {list(providers.PRESETS)}")
        ch.update(providers.PRESETS[preset][1])
    ch.update({k: v for k, v in {"brief": brief, "design": design, "mesh": mesh, "qa": qa}.items() if v})
    for step, oid in ch.items():
        try:
            providers.option(step, oid)
        except KeyError as e:
            raise HTTPException(400, str(e))
    try:
        providers.require("brief", ch["brief"])
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    job_id = tasks.new_job("order", (text or "Photo order")[:80], {"text": text, "has_photo": bool(photo)},
                           customer_name=customer_name, customer_email=customer_email, channel=channel,
                           external_id=external_id, price=price, status="designing", providers=ch)
    if photo:
        with open(JOBS_DIR / job_id / "customer_photo.png", "wb") as f:
            shutil.copyfileobj(photo.file, f)
    tid = db.enqueue(job_id, "brief", {"text": text, "provider": ch["brief"]})
    return {"id": job_id, "task_id": tid, "providers": ch}


@app.get("/api/orders/{job_id}", dependencies=[Depends(require_token)])
def api_order(job_id: str):
    return _job_out(db.get(job_id))


class DesignReq(BaseModel):
    prompt: Optional[str] = None
    n: int = 3
    provider: Optional[str] = None
    seed: int = 0


@app.post("/api/orders/{job_id}/designs", dependencies=[Depends(require_token)], status_code=202)
def api_designs(job_id: str, r: DesignReq):
    j = _job_out(db.get(job_id))
    if not j["brief"]:
        raise HTTPException(409, "brief not ready yet")
    prov = r.provider or (j["providers"] or {}).get("design") or providers.defaults()["design"]
    try:
        providers.require("design", prov)
    except (RuntimeError, KeyError) as e:
        raise HTTPException(409, str(e))
    prompt = r.prompt or j["brief"]["image_prompt"]
    return {"task_id": db.enqueue(job_id, "designs", {"provider": prov, "prompt": prompt, "n": r.n,
                                                      "seed": r.seed, "start": len(j["designs"] or [])})}


class BuildReq(BaseModel):
    design: int = 0                 # index into the order's designs
    height_mm: float = 100
    colors: int = 4
    mesh: Optional[str] = None
    qa: Optional[str] = None
    profile: str = "kobra_x_4color"
    supports: bool = True
    quality: str = "high"
    seed: int = 0


@app.post("/api/orders/{job_id}/build", dependencies=[Depends(require_token)], status_code=202)
def api_build(job_id: str, r: BuildReq):
    j = _job_out(db.get(job_id))
    designs = j["designs"] or []
    if not (0 <= r.design < len(designs)):
        raise HTTPException(409, "no such design")
    prov = j["providers"] or {}
    mesh, qa = r.mesh or prov.get("mesh") or providers.defaults()["mesh"], r.qa or prov.get("qa") or "skip"
    try:
        providers.require("mesh", mesh)
    except (RuntimeError, KeyError) as e:
        raise HTTPException(409, str(e))
    return {"task_id": db.enqueue(job_id, "build", {"design": designs[r.design], "height": r.height_mm,
                                                    "colors": r.colors, "mesh": mesh, "qa": qa, "profile": r.profile,
                                                    "supports": r.supports, "quality": r.quality, "seed": r.seed})}


class OrderPatch(BaseModel):
    status: Optional[str] = None
    customer_name: Optional[str] = None
    customer_email: Optional[str] = None
    channel: Optional[str] = None
    external_id: Optional[str] = None
    price: Optional[float] = None
    notes: Optional[str] = None


@app.patch("/api/orders/{job_id}", dependencies=[Depends(require_token)])
def api_patch(job_id: str, p: OrderPatch):
    _job_out(db.get(job_id))
    fields = p.model_dump(exclude_none=True)
    if "status" in fields and fields["status"] not in db.STATUSES:
        raise HTTPException(400, f"status must be one of {db.STATUSES}")
    db.update(job_id, **fields)
    return _job_out(db.get(job_id))


@app.get("/api/orders/{job_id}/files/{name}", dependencies=[Depends(require_token)])
def api_file(job_id: str, name: str):
    p = (JOBS_DIR / job_id / name).resolve()
    if p.parent != (JOBS_DIR / job_id).resolve() or not p.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(p)


@app.get("/api/tasks/{task_id}", dependencies=[Depends(require_token)])
def api_task(task_id: int):
    t = db.task(task_id)
    if not t:
        raise HTTPException(404, "task not found")
    return t


@app.post("/api/tasks/{task_id}/cancel", dependencies=[Depends(require_token)])
def api_cancel(task_id: int):
    db.cancel(task_id)
    return db.task(task_id)


def create_app():
    from .ui import build_ui
    auth = (ADMIN_USER, ADMIN_PASSWORD) if ADMIN_PASSWORD else None
    return gr.mount_gradio_app(app, build_ui().queue(default_concurrency_limit=8), path="/", auth=auth,
                               auth_message=f"{APP_NAME}: sign in", allowed_paths=[str(JOBS_DIR)],
                               theme=gr.themes.Soft(primary_hue="violet"), css=CSS, footer_links=[])


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    db.init()
    if db.IS_SQLITE or os.environ.get("RUN_EMBEDDED_RUNNER") == "1":
        from .runner import start_in_thread
        start_in_thread()          # native single-process mode
        log.info("embedded task runner started")
    if not ADMIN_PASSWORD and HOST not in ("127.0.0.1", "localhost"):
        log.warning("ADMIN_PASSWORD is not set; the UI has no login. Set it before exposing the app.")
    uvicorn.run(create_app(), host=HOST, port=PORT, log_level="info")
