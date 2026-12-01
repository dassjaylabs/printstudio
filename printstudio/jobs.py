"""Order pipeline: brief -> designs -> 3D -> repair gate -> colours -> slice -> QA.
Every step picks its provider (cloud API or local model) by name; see providers/__init__.py."""
import json
import shutil
import time
from pathlib import Path

from . import db
from .config import JOBS_DIR
from .pipeline import repair, slicer
from .providers import claude, gemini, local, tripo

STYLE = ("single {subject}, collectible figurine, full body, centered, 3/4 front view, "
         "vibrant natural colours, hand-painted vinyl toy finish, solid sturdy shapes, thick limbs, "
         "standing on a round base, plain white background, soft even studio lighting, highly detailed")


def new_job(kind, title="", order=None):
    job_id = time.strftime("%Y%m%d-%H%M%S") + f"-{kind}"
    d = JOBS_DIR / job_id
    d.mkdir(parents=True)
    db.create(job_id, kind, title, order)
    return d


def job_dir(job_id):
    return JOBS_DIR / job_id


# ---------------------------------------------------------------- step 1: brief

def make_brief(d: Path, text, photo, provider):
    photos = []
    if photo:
        shutil.copy(photo, d / "customer_photo.png")
        photos = [str(d / "customer_photo.png")]
    if provider.startswith("Claude"):
        b = claude.order_brief(text, photos)
    else:
        b = claude.OrderBrief(
            acceptable=True, rejection_reason="", subject=(text or "customer photo")[:80],
            image_prompt=STYLE.format(subject=text or "figurine of the subject in the photo"),
            photo_edit_instruction=("Turn the main subject of this photo into a collectible figurine, keeping "
                                    "its identity, markings and colours.") if photos else "",
            suggested_height_mm=100, suggested_colors=4, printability_notes=[])
    (d / "brief.json").write_text(b.model_dump_json(indent=2))
    db.update(d.name, brief=b.model_dump(), title=b.subject,
              status="designing" if b.acceptable else "rejected")
    return b


# ---------------------------------------------------------------- step 2: designs

def make_design(d: Path, prompt, i, provider, seed=0):
    """Create design option i. Returns its path."""
    out = d / f"design_{i}.png"
    b = claude.OrderBrief.model_validate_json((d / "brief.json").read_text())
    photo = str(d / "customer_photo.png") if (d / "customer_photo.png").exists() else None
    if provider == "Use customer photo as-is":
        if not photo:
            raise ValueError("No customer photo on this order.")
        shutil.copy(photo, out)
    elif provider.startswith("Gemini"):
        model = gemini.MODELS[provider.split(" · ", 1)[1]]
        text = (b.photo_edit_instruction + "\n\nTarget look: " + prompt) if photo else prompt
        gemini.design_image(text, out, photo=photo, variation=i, model=model)
    elif provider.startswith("Local SDXL"):
        local.text_to_image(prompt, out, seed=int(seed) + i)
    else:
        raise ValueError(f"Unknown design provider {provider!r}")
    return str(out)


# ---------------------------------------------------------------- step 3: build

STAGES = ["Cut-out", "3D model", "Repair & check", "Colours & slice", "AI QA"]


def build(d: Path, design_png, height, colors, mesh_provider, qa_provider, profile, supports,
          quality="high", seed=0):
    """Generator of (stage_index, note, artifacts_dict). Raises on failure."""
    from .pipeline.background import remove_background
    shutil.copy(design_png, d / "design.png")
    db.update(d.name, status="building")
    art = {}
    yield 0, "Cutting the subject out of the background…", art
    remove_background(d / "design.png", d / "nobg.png")
    art["nobg"] = str(d / "nobg.png")

    engine, task_id = mesh_provider, None
    yield 1, f"Building the 3D model with {mesh_provider}… (1–5 min)", art
    if mesh_provider in tripo.MODELS:
        try:
            tripo.image_to_3d(d / "design.png", d / "textured.glb", tripo.MODELS[mesh_provider])
            shape = d / "textured.glb"
        except Exception as e:
            if not (tripo.is_credit_error(e) and local.available()[0]):
                raise
            engine = "Local Hunyuan3D-2 (Tripo out of credits)"
            yield 1, "Tripo has no credits left, so switching to the local GPU worker…", art
            shape, _ = local.image_to_3d(d / "nobg.png", d, quality=quality, seed=seed)
    else:
        shape, _ = local.image_to_3d(d / "nobg.png", d, quality=quality, seed=seed)
    shape = Path(shape)
    tex = d / "textured.glb"
    if not tex.exists():   # no AI texture: project the design's colours for a preview
        from .pipeline.colorize import colorize
        try:
            colorize(shape, d / "nobg.png", str(d / "preview_color.glb"))
            tex = d / "preview_color.glb"
        except Exception:
            tex = shape
    art["model"] = str(tex)

    yield 2, "Repairing the model, sizing it, and checking printability…", art
    gate = repair.prepare(shape, d / "model.stl", height_mm=height)
    art["final"] = str(d / "model.stl")
    if not gate["passed"]:
        report = {"gate": gate, "engine": engine}
        db.update(d.name, report=report, status="failed", error="print check failed")
        art["report"] = report
        raise PrintCheckFailed(report)

    mc, extra, src = None, [], "model.stl"
    if int(colors) > 1:
        yield 3, f"Painting {int(colors)} filament colours, then slicing…", art
        from .pipeline.multicolor import make_multicolor
        mc = make_multicolor(d / "model.stl", d / "nobg.png", d / "print_color.3mf", n_colors=int(colors),
                             preview_glb=str(d / "preview_print_color.glb"),
                             textured_glb=str(d / "textured.glb") if (d / "textured.glb").exists() else None)
        art["final"], src, profile = str(d / "preview_print_color.glb"), "print_color.3mf", "kobra_x_4color"
        extra = ["--extruder-colour=" + ";".join(mc["palette"] + ["#FFFFFF"] * (4 - len(mc["palette"])))]
    else:
        yield 3, "Slicing…", art
    sl = slicer.slice_stl(d / src, d / "print.gcode", profile=profile, supports=supports,
                          extra=extra, export_3mf=(mc is None))
    report = {"gate": gate, "slice": sl, "multicolor": mc, "engine": engine, "tripo_task": task_id}
    art["report"] = report

    if qa_provider.startswith("Claude") and claude.available()[0]:
        yield 4, "Claude is inspecting the finished model…", art
        from .pipeline.render import render_views
        if mc:
            render_views(d / "preview_print_color.glb", str(d / "qa_views.png"), up="z")
        else:
            render_views(d / "model.stl", str(d / "qa_views.png"), up="z")
        art["views"] = str(d / "qa_views.png")
        report["qa"] = claude.visual_qa(d / "design.png", d / "qa_views.png", gate).model_dump()
    (d / "report.json").write_text(json.dumps(report, indent=2))
    db.update(d.name, report=report, status="done")
    yield 5, f"🎉 Done. Saved as order <code>{d.name}</code>", art


class PrintCheckFailed(Exception):
    def __init__(self, report):
        super().__init__("The model failed a print check.")
        self.report = report


def downloads(d: Path):
    return [str(d / f) for f in ("print_color.3mf", "model.stl", "print.3mf", "print.gcode") if (d / f).exists()]
