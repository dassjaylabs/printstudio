"""Background task handlers, executed by the runner service (printstudio/runner.py).

Each handler receives a Ctx that writes progress to the DB (the UI polls it), stores
checkpoints and lets the operator cancel. Rules:
  * Paid external calls record their id in a checkpoint BEFORE waiting, and a resumed task only
    polls that id, so it never pays twice.
  * Work already on disk (designs, raw meshes) is reused when a task resumes.
  * Failures are not retried automatically; the operator decides."""
import json
import shutil
import time
from pathlib import Path

from . import db, providers
from .config import JOBS_DIR
from .pipeline import repair, slicer
from .providers import claude, gemini, local, tripo

STYLE = ("single {subject}, collectible figurine, full body, centered, 3/4 front view, "
         "vibrant natural colours, hand-painted vinyl toy finish, solid sturdy shapes, thick limbs, "
         "standing on a round base, plain white background, soft even studio lighting, highly detailed")

BUILD_STAGES = ["Cut-out", "3D model", "Repair & check", "Colours & slice", "AI QA"]
SIMPLE_STAGES = ["Input", "Build model", "Check", "Slice"]


def display_copy(path):
    """Print files are Z-up; web 3D viewers are Y-up. Write <name>.view.glb rotated for display."""
    import numpy as np
    import trimesh
    out = Path(str(path) + ".view.glb")
    m = trimesh.load(str(path), force="mesh")
    m.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    m.export(out)
    return out


class Cancelled(Exception):
    pass


class PrintCheckFailed(Exception):
    pass


class Ctx:
    def __init__(self, task):
        self.task = task
        self.id = task["id"]
        self.job_id = task["job_id"]
        self.dir = JOBS_DIR / task["job_id"]
        self.params = task["params"] or {}
        self.checkpoint = dict(task.get("checkpoint") or {})
        self.progress = dict(task.get("progress") or {})
        self._t = time.time()

    def step(self, stage, note, **artifacts):
        """Report progress; raises Cancelled if the operator cancelled the task."""
        times = self.progress.setdefault("times", {})
        prev = self.progress.get("stage")
        if prev is not None and prev != stage:
            times[str(prev)] = round(times.get(str(prev), 0) + time.time() - self._t, 1)
        if prev != stage:
            self._t = time.time()
        self.progress["stage"] = stage
        self.progress.update({k: str(v) for k, v in artifacts.items() if v})
        if db.heartbeat(self.id, stage=stage, note=note, progress=self.progress) == "cancelled":
            raise Cancelled()

    def note(self, note):
        if db.heartbeat(self.id, note=note) == "cancelled":
            raise Cancelled()

    def save_checkpoint(self, **kv):
        self.checkpoint.update(kv)
        db.heartbeat(self.id, checkpoint=self.checkpoint)

    def artifact(self, **artifacts):
        self.progress.update({k: str(v) for k, v in artifacts.items() if v})
        db.heartbeat(self.id, progress=self.progress)


# ---------------------------------------------------------------- brief

def run_brief(ctx: Ctx):
    p = ctx.params
    provider = p.get("provider", "none")
    providers.require("brief", provider)
    ctx.step(0, "Reading the order…")
    photo = ctx.dir / "customer_photo.png"
    photos = [str(photo)] if photo.exists() else []
    text = p.get("text", "")
    if provider == "claude":
        b = claude.order_brief(text, photos)
        db.add_cost(ctx.job_id, "brief", "claude", claude.last_cost["usd"], claude.last_cost["model"])
    else:
        b = claude.OrderBrief(
            acceptable=True, rejection_reason="", subject=(text or "customer photo")[:80],
            image_prompt=STYLE.format(subject=text or "figurine of the subject in the photo"),
            photo_edit_instruction=("Turn the main subject of this photo into a collectible figurine, keeping "
                                    "its identity, markings and colours.") if photos else "",
            suggested_height_mm=100, suggested_colors=4, printability_notes=[])
    (ctx.dir / "brief.json").write_text(b.model_dump_json(indent=2))
    db.update(ctx.job_id, brief=b.model_dump(), title=b.subject,
              status="designing" if b.acceptable else "rejected",
              error="" if b.acceptable else b.rejection_reason)
    ctx.step(1, "Brief ready." if b.acceptable else f"Rejected: {b.rejection_reason}")


# ---------------------------------------------------------------- designs

def run_designs(ctx: Ctx):
    p = ctx.params
    provider, prompt, seed = p["provider"], p["prompt"], int(p.get("seed", 0))
    providers.require("design", provider)
    job = db.get(ctx.job_id)
    b = claude.OrderBrief.model_validate(job["brief"])
    photo = ctx.dir / "customer_photo.png"
    photo = str(photo) if photo.exists() else None
    n = 1 if provider == "photo" else int(p.get("n", 3))
    start = int(p.get("start", 0))           # "more designs" appends after existing ones
    paths = list(job.get("designs") or [])
    for i in range(start, start + n):
        out = ctx.dir / f"design_{i}.png"
        ctx.step(0, f"🎨 Design {i - start + 1} of {n}…")
        if not out.exists():                  # resumed task: keep designs already paid for
            if provider == "photo":
                if not photo:
                    raise ValueError("This order has no customer photo.")
                shutil.copy(photo, out)
            elif provider.startswith("gemini"):
                opt = providers.option("design", provider)
                text = (b.photo_edit_instruction + "\n\nTarget look: " + prompt) if photo else prompt
                gemini.design_image(text, out, photo=photo, variation=i, model=opt.meta["model"])
                db.add_cost(ctx.job_id, "design", provider, opt.est_usd, "est. per image")
            elif provider == "sdxl":
                local.text_to_image(prompt, out, seed=seed + i)
            else:
                raise ValueError(f"Unknown design provider {provider!r}")
        if str(out) not in paths:
            paths.append(str(out))
        db.update(ctx.job_id, designs=paths)
        ctx.artifact(designs=json.dumps(paths))
    db.update(ctx.job_id, status="awaiting_choice")
    ctx.step(1, "👆 Pick the best design, then build.")


# ---------------------------------------------------------------- build

def run_build(ctx: Ctx):
    from .pipeline.background import remove_background
    p = ctx.params
    d, mesh_p, qa_p = ctx.dir, p["mesh"], p.get("qa", "skip")
    providers.require("mesh", mesh_p)
    design = Path(p["design"])
    if design.resolve() != (d / "design.png").resolve():
        shutil.copy(design, d / "design.png")
    db.update(ctx.job_id, status="building", chosen_design=str(design), error="")

    ctx.step(0, "Cutting the subject out of the background…")
    if not (d / "nobg.png").exists():
        remove_background(d / "design.png", d / "nobg.png")
    ctx.artifact(nobg=d / "nobg.png")

    engine = providers.option("mesh", mesh_p).label
    ctx.step(1, f"Building the 3D model with {engine}… (1–5 min)")
    if mesh_p.startswith("tripo"):
        shape = d / "textured.glb"
        if not shape.exists():
            task_id = ctx.checkpoint.get("tripo_task_id")
            if not task_id:
                try:
                    task_id = tripo.submit(d / "design.png", providers.option("mesh", mesh_p).meta["model"])
                except Exception as e:
                    if not (tripo.is_credit_error(e) and local.available()[0]):
                        raise
                    task_id, mesh_p = None, "hunyuan"
                    engine = "Local Hunyuan3D-2 (Tripo out of credits)"
                    ctx.note("Tripo has no credits left, so switching to the local GPU worker…")
                if task_id:
                    ctx.save_checkpoint(tripo_task_id=task_id)       # persisted BEFORE waiting
                    db.add_cost(ctx.job_id, "3d", "tripo", tripo.CREDITS_PER_MODEL * tripo.USD_PER_CREDIT,
                                f"task {task_id}, ~{tripo.CREDITS_PER_MODEL} credits")
            if task_id:
                ctx.note(f"Tripo is sculpting and texturing (task {task_id[:8]}…)")
                tripo.resume(task_id, shape)
    if mesh_p == "hunyuan":
        if not (d / "raw.glb").exists():
            local.image_to_3d(d / "nobg.png", d, quality=p.get("quality", "high"), seed=int(p.get("seed", 0)))
        shape = d / "raw.glb"
    tex = d / "textured.glb"
    if not tex.exists():                                   # no AI texture: projected preview
        from .pipeline.colorize import colorize
        try:
            colorize(shape, d / "nobg.png", str(d / "preview_color.glb"))
            tex = d / "preview_color.glb"
        except Exception:
            tex = shape
    db.update(ctx.job_id, providers={**(db.get(ctx.job_id)["providers"] or {}), "mesh": mesh_p})
    ctx.artifact(model=tex)

    ctx.step(2, "Repairing the model, sizing it, and checking printability…")
    gate = repair.prepare(shape, d / "model.stl", height_mm=float(p.get("height", 100)))
    ctx.artifact(final=display_copy(d / "model.stl"))
    report = {"gate": gate, "engine": engine, "tripo_task": ctx.checkpoint.get("tripo_task_id")}
    if not gate["passed"]:
        db.update(ctx.job_id, report=report, status="failed", error="The model failed a print check.")
        raise PrintCheckFailed("The model failed a print check. Try another design or 3D engine.")

    colors, profile, mc, extra, src = int(p.get("colors", 4)), p.get("profile", "kobra_x_4color"), None, [], "model.stl"
    if colors > 1:
        ctx.step(3, f"Painting {colors} filament colours, then slicing…")
        from .pipeline.multicolor import make_multicolor
        mc = make_multicolor(d / "model.stl", d / "nobg.png", d / "print_color.3mf", n_colors=colors,
                             preview_glb=str(d / "preview_print_color.glb"),
                             textured_glb=str(d / "textured.glb") if (d / "textured.glb").exists() else None)
        ctx.artifact(final=display_copy(d / "preview_print_color.glb"))
        src, profile = "print_color.3mf", "kobra_x_4color"
        extra = ["--extruder-colour=" + ";".join(mc["palette"] + ["#FFFFFF"] * (4 - len(mc["palette"])))]
    else:
        ctx.step(3, "Slicing…")
    sl = slicer.slice_stl(d / src, d / "print.gcode", profile=profile, supports=bool(p.get("supports", True)),
                          extra=extra, export_3mf=(mc is None))
    report.update(slice=sl, multicolor=mc)

    if qa_p != "claude" or not claude.available()[0]:
        ctx.save_checkpoint(qa_skipped=True)
    else:
        ctx.step(4, "Claude is inspecting the finished model…")
        from .pipeline.render import render_views
        render_views(d / ("preview_print_color.glb" if mc else "model.stl"), str(d / "qa_views.png"), up="z")
        ctx.artifact(views=d / "qa_views.png")
        report["qa"] = claude.visual_qa(d / "design.png", d / "qa_views.png", gate).model_dump()
        db.add_cost(ctx.job_id, "qa", "claude", claude.last_cost["usd"], claude.last_cost["model"])
    (d / "report.json").write_text(json.dumps(report, indent=2))
    db.update(ctx.job_id, report=report, status="ready")
    ctx.step(5, "🎉 Done. The print files are ready to download.")


# ---------------------------------------------------------------- lithophane & parts

def run_lithophane(ctx: Ctx):
    from .pipeline import lithophane
    d, p = ctx.dir, ctx.params
    ctx.step(1, "Converting brightness to thickness…")
    gate = lithophane.make_lithophane(d / "input.png", d / "model.stl", width_mm=float(p.get("width", 100)))
    ctx.artifact(final=display_copy(d / "model.stl"))
    ctx.step(3, "Slicing at 100% infill so it glows evenly…")
    sl = slicer.slice_stl(d / "model.stl", d / "print.gcode", profile=p.get("profile", "fdm_detail_pla"), supports=False,
                          extra=["--fill-density=100%", "--fill-pattern=rectilinear", "--perimeters=2"])
    db.update(ctx.job_id, report={"gate": gate, "slice": sl}, status="ready")
    ctx.step(4, "🎉 Done. Print upright in white PLA and light it from behind.")


def run_part(ctx: Ctx):
    import trimesh
    from .pipeline import cad
    d, p = ctx.dir, ctx.params
    ctx.step(1, "Building exact CAD geometry…")
    if (p.get("request") or "").strip():
        providers.require("brief", "claude")
        code = cad.llm_cadquery(p["request"])
        db.add_cost(ctx.job_id, "cad", "claude", 0.05, "est.")
    elif p.get("template") == "Name keychain":
        code = cad.template_keychain(p.get("text") or "HELLO")
    else:
        code = cad.template_phone_stand(width=float(p.get("width", 80)))
    (d / "model_cadquery.py").write_text(code)
    cad.build(code, str(d / "model.stl"))
    ctx.artifact(final=display_copy(d / "model.stl"))
    m = trimesh.load(d / "model.stl")
    gate = {"checks": {"Watertight / manifold": bool(m.is_watertight), "Single solid body": len(m.split()) == 1},
            "size_mm": [round(float(x), 1) for x in m.extents]}
    gate["passed"] = all(gate["checks"].values())
    ctx.step(2, "Checking…")
    sl = None
    if gate["passed"]:
        ctx.step(3, "Slicing…")
        sl = slicer.slice_stl(d / "model.stl", d / "print.gcode", profile=p.get("profile", "fdm_detail_pla"), supports=False)
    db.update(ctx.job_id, report={"gate": gate, "slice": sl}, status="ready" if sl else "failed")
    ctx.step(4, "🎉 Done." if sl else "Failed a print check.")


HANDLERS = {"brief": run_brief, "designs": run_designs, "build": run_build,
            "lithophane": run_lithophane, "part": run_part}


# ---------------------------------------------------------------- helpers used by UI and API

def new_job(kind, title="", order=None, **fields):
    job_id = time.strftime("%Y%m%d-%H%M%S") + f"-{kind}"
    n = 1
    while (JOBS_DIR / job_id).exists():
        job_id = time.strftime("%Y%m%d-%H%M%S") + f"-{kind}{n}"
        n += 1
    (JOBS_DIR / job_id).mkdir(parents=True)
    db.create(job_id, kind, title, order, **fields)
    return job_id


def downloads(job_id):
    d = JOBS_DIR / job_id
    return [str(d / f) for f in ("print_color.3mf", "model.stl", "print.3mf", "print.gcode") if (d / f).exists()]
