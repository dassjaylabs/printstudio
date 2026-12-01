"""PrintStudio web UI (Gradio). Run: python -m printstudio"""
import json
import os
import shutil
import time

import gradio as gr

from . import db, jobs, providers
from .config import APP_NAME, HOST, JOBS_DIR, PORT
from .pipeline import cad, lithophane, slicer
from .providers import claude
from .ui_parts import CSS, report_md, tracker

SKIP = gr.skip()
PROFILES = slicer.list_profiles()
SIMPLE = ["Input", "Build model", "Check", "Slice"]


# ---------------------------------------------------------------- helpers

def qa_md(qa):
    if not qa:
        return ""
    v = {"print": "🟢 Print it", "regenerate": "🟡 Regenerate"}.get(qa["recommendation"], "🔴 " + qa["recommendation"])
    return f"### 🔍 AI QA: {qa['score']}/10 · {v}\n" + ("\n".join(f"- {i}" for i in qa["issues"]) or "- No issues") + "\n\n"


def full_report(r):
    if not r:
        return "_Not built yet._"
    md = qa_md(r.get("qa"))
    if r.get("engine"):
        md += f"_3D engine: {r['engine']}_\n\n"
    return md + report_md(r["gate"], r.get("slice"), r.get("multicolor"))


def status_md():
    rows = ["| Step | Option | Status |", "|---|---|---|"]
    for step, opts in (("Brief", providers.BRIEF), ("Design", providers.DESIGN),
                       ("3D model", providers.MESH), ("QA", providers.QA)):
        for k, (ok, why) in providers.status(opts).items():
            rows.append(f"| {step} | {k} | {'🟢 ready' if ok else '⚪ ' + why} {'· ' + why if ok and why else ''} |")
    rows.append(f"| Slicer | PrusaSlicer | {'🟢 ready' if shutil.which(slicer.PRUSA_SLICER) or os.path.exists(slicer.PRUSA_SLICER) else '🔴 not found'} |")
    return "\n".join(rows)


def need(options, choice):
    ok, why = providers.status(options).get(choice, (False, "unknown option"))
    if not ok:
        raise gr.Error(f"{choice} isn't available: {why}. Pick another option in ⚙️ Pipeline settings, or set it up (see the Setup tab).")


# ---------------------------------------------------------------- order flow

def analyze(text, photo, brief_p):
    if not (text or "").strip() and not photo:
        raise gr.Error("Describe the order or add a customer photo.")
    need(providers.BRIEF, brief_p)
    d = jobs.new_job("order", (text or "photo order")[:80], {"text": text, "has_photo": bool(photo), "brief_provider": brief_p})
    b = jobs.make_brief(d, text, photo, brief_p)
    if not b.acceptable:
        md = f"### ❌ Order rejected\n{b.rejection_reason}"
    else:
        notes = "\n".join(f"- {n}" for n in b.printability_notes)
        md = f"### ✅ {b.subject}\n**Suggested:** {b.suggested_height_mm} mm · {b.suggested_colors} colour(s)\n\n{notes}"
    ok = b.acceptable
    return (d.name, md, gr.update(value=b.image_prompt, visible=ok),
            gr.update(value=b.suggested_height_mm), gr.update(value=min(4, max(1, b.suggested_colors))),
            gr.update(interactive=ok))


def designs(job_id, prompt, n, design_p, seed):
    if not job_id:
        raise gr.Error("Analyze the order first.")
    need(providers.DESIGN, design_p)
    d = jobs.job_dir(job_id)
    n = 1 if design_p == "Use customer photo as-is" else int(n)
    paths = []
    for i in range(n):
        try:
            paths.append(jobs.make_design(d, prompt, i, design_p, seed))
        except Exception as e:
            raise gr.Error(f"Design failed: {e}")
        yield paths, None, gr.update(interactive=False), f"🎨 Design {i + 1} of {n} ready…"
    yield paths, paths[0], gr.update(interactive=True), "👆 Click the best design, then **Build print**."


def pick(imgs, evt: gr.SelectData):
    it = imgs[evt.index]
    return it[0] if isinstance(it, (list, tuple)) else it


def build(job_id, chosen, height, colors, mesh_p, qa_p, profile, supports, quality, seed):
    if not job_id or not chosen:
        raise gr.Error("Generate designs and pick one first.")
    need(providers.MESH, mesh_p)
    d = jobs.job_dir(job_id)
    T, t0, stage = {}, time.time(), 0
    out = lambda st, note, art, failed=None, rep=SKIP, files=SKIP: (
        tracker(jobs.STAGES, st, T, failed=failed, note=note), art.get("nobg", SKIP), art.get("model", SKIP),
        art.get("final", SKIP), art.get("views", SKIP), rep, files)
    yield (tracker(jobs.STAGES, 0, note="Starting…"), None, None, None, None, "", None)
    try:
        for stage, note, art in jobs.build(d, chosen, height, colors, mesh_p, qa_p, profile, supports, quality, int(seed)):
            if stage:
                T[stage - 1] = time.time() - t0
            t0 = time.time()
            r = art.get("report")
            yield out(stage, note, art, rep=full_report(r) if r else SKIP,
                      files=jobs.downloads(d) if stage == len(jobs.STAGES) else SKIP)
    except jobs.PrintCheckFailed as e:
        yield out(2, "Failed a print check. Try another design or 3D engine.", {"final": str(d / "model.stl")},
                  failed=2, rep=report_md(e.report["gate"]), files=jobs.downloads(d))
    except Exception as e:
        db.update(job_id, status="failed", error=str(e)[:2000])
        yield out(stage, f"Error: {e}", {}, failed=stage)


# ---------------------------------------------------------------- lithophane & parts

def run_litho(photo, width, profile):
    if not photo:
        raise gr.Error("Upload a photo first.")
    d = jobs.new_job("lithophane", "Lithophane", {"width_mm": width})
    shutil.copy(photo, d / "input.png")
    yield tracker(SIMPLE, 1, note="Converting brightness to thickness…"), None, "", None
    gate = lithophane.make_lithophane(d / "input.png", d / "model.stl", width_mm=width)
    yield tracker(SIMPLE, 3, note="Slicing at 100% infill…"), str(d / "model.stl"), report_md(gate), None
    sl = slicer.slice_stl(d / "model.stl", d / "print.gcode", profile=profile, supports=False,
                          extra=["--fill-density=100%", "--fill-pattern=rectilinear", "--perimeters=2"])
    db.update(d.name, report={"gate": gate, "slice": sl}, status="done")
    yield (tracker(SIMPLE, 4, note="🎉 Done. Print upright in white PLA; light it from behind."),
           SKIP, report_md(gate, sl), jobs.downloads(d))


def run_cad(template, text, width, request, profile):
    d = jobs.new_job("part", request or template, {"template": template, "request": request})
    yield tracker(SIMPLE, 1, note="Building exact CAD geometry…"), None, "", None
    try:
        if (request or "").strip():
            if not claude.available()[0]:
                raise gr.Error("Free-form parts need ANTHROPIC_API_KEY. The templates work without it.")
            code = cad.llm_cadquery(request)
        elif template == "Name keychain":
            code = cad.template_keychain(text or "HELLO")
        else:
            code = cad.template_phone_stand(width=width)
        (d / "model_cadquery.py").write_text(code)
        cad.build(code, str(d / "model.stl"))
    except gr.Error:
        raise
    except Exception as e:
        db.update(d.name, status="failed", error=str(e)[-2000:])
        yield tracker(SIMPLE, 1, failed=1, note=f"CAD error: {str(e)[-300:]}"), SKIP, SKIP, SKIP
        return
    import trimesh
    m = trimesh.load(d / "model.stl")
    gate = {"checks": {"Watertight / manifold": bool(m.is_watertight), "Single solid body": len(m.split()) == 1},
            "size_mm": [round(float(x), 1) for x in m.extents]}
    gate["passed"] = all(gate["checks"].values())
    yield tracker(SIMPLE, 3, note="Slicing…"), str(d / "model.stl"), report_md(gate), None
    sl = slicer.slice_stl(d / "model.stl", d / "print.gcode", profile=profile, supports=False) if gate["passed"] else None
    db.update(d.name, report={"gate": gate, "slice": sl}, status="done" if sl else "failed")
    yield tracker(SIMPLE, 4, note="🎉 Done."), SKIP, report_md(gate, sl), jobs.downloads(d)


# ---------------------------------------------------------------- history

def history_choices():
    return [(f"{j['created_at']:%b %d %H:%M} · {j['kind']} · {j['title'][:50]} · {j['status']}", j["id"]) for j in db.recent()]


def open_job(job_id):
    if not job_id:
        return [None] * 7
    j = db.get(job_id)
    d = jobs.job_dir(job_id)
    f = lambda *names: next((str(d / n) for n in names if (d / n).exists()), None)
    gal = [str(p) for p in sorted(d.glob("design_*.png"))] or None
    md = f"## {j['title'] or job_id}\n_Status: **{j['status']}**_" + (f" · {j['error'][:300]}" if j["error"] else "") + "\n\n"
    md += full_report(j["report"]) if j["report"] else ""
    return (gal, f("design.png", "input.png"), f("textured.glb", "preview_color.glb", "raw.glb"),
            f("preview_print_color.glb", "model.stl"), f("qa_views.png"), md, jobs.downloads(d) or None)


# ---------------------------------------------------------------- layout

def build_ui():
    sel = lambda opts, label: gr.Dropdown(providers.choices(opts), value=providers.default(opts), label=label)
    with gr.Blocks(title=APP_NAME) as ui:
        gr.HTML(f"<div id='hero'><h1>{APP_NAME}</h1><p>Customer photo or idea → designed → 3D model → "
                "print-ready multi-colour file. Use cloud APIs, local models, or both.</p></div>")
        with gr.Tabs():
            with gr.Tab("🧾 New order"):
                with gr.Accordion("⚙️ Pipeline settings: pick cloud or local for each step", open=False):
                    with gr.Row():
                        brief_p = sel(providers.BRIEF, "① Order brief")
                        design_p = sel(providers.DESIGN, "② Design images")
                        mesh_p = sel(providers.MESH, "③ 3D model")
                        qa_p = sel(providers.QA, "④ Quality check")
                    with gr.Row():
                        profile = gr.Dropdown(PROFILES, value="kobra_x_4color" if "kobra_x_4color" in PROFILES else PROFILES[0],
                                              label="Printer profile (single colour)")
                        supports = gr.Checkbox(True, label="Auto supports")
                        quality = gr.Radio([("Draft", "draft"), ("High", "high"), ("Ultra", "ultra")], value="ultra",
                                           label="Local 3D detail")
                        seed = gr.Number(0, precision=0, label="Variation #")
                job = gr.State()
                gr.Markdown("### ① The order")
                with gr.Row():
                    with gr.Column(scale=2):
                        otext = gr.Textbox(lines=3, label="What did the customer ask for?",
                                           placeholder="Pixar-style figurine of my golden retriever Max, about 10 cm, red bandana")
                        ophoto = gr.Image(type="filepath", sources=["upload", "webcam", "clipboard"],
                                          label="Customer photo (optional)", height=220)
                        abtn = gr.Button("🧠 Analyze order", variant="primary", size="lg")
                    with gr.Column(scale=2):
                        brief = gr.Markdown("_The brief checks the order (including copyright) and plans a printable design._")
                        prompt = gr.Textbox(lines=5, label="Design prompt (edit freely)", visible=False)
                        with gr.Row():
                            height = gr.Slider(30, 250, 100, step=5, label="Height (mm)")
                            colors = gr.Radio([1, 2, 3, 4], value=4, label="Filament colours")
                gr.Markdown("### ② Pick a design")
                with gr.Row():
                    with gr.Column(scale=3):
                        with gr.Row():
                            n = gr.Slider(1, 4, 3, step=1, label="Design options")
                            dbtn = gr.Button("🎨 Generate designs", variant="primary", interactive=False)
                        gal = gr.Gallery(columns=4, height=260, allow_preview=False, label="Designs (click one)")
                        dmsg = gr.Markdown()
                    with gr.Column(scale=1):
                        chosen = gr.Image(type="filepath", label="Selected design", height=260, interactive=False)
                        bbtn = gr.Button("🚀 Build print", variant="primary", size="lg", interactive=False)
                gr.Markdown("### ③ Build & inspect")
                trk = gr.HTML(tracker(jobs.STAGES, -1, note="Progress appears here."))
                with gr.Row(equal_height=True):
                    cut = gr.Image(label="Cut-out", height=320, interactive=False)
                    tex = gr.Model3D(label="AI 3D model (textured)", height=320, clear_color=[0.96, 0.96, 0.97, 1])
                    fin = gr.Model3D(label="Print-ready · filament colours", height=320, clear_color=[0.93, 0.95, 1, 1])
                views = gr.Image(label="QA turntable", height=230)
                with gr.Row():
                    rep = gr.Markdown()
                    files = gr.File(file_count="multiple", label="Downloads: colour 3MF · STL · G-code")
                abtn.click(analyze, [otext, ophoto, brief_p], [job, brief, prompt, height, colors, dbtn])
                dbtn.click(designs, [job, prompt, n, design_p, seed], [gal, chosen, bbtn, dmsg])
                gal.select(pick, [gal], [chosen])
                bbtn.click(build, [job, chosen, height, colors, mesh_p, qa_p, profile, supports, quality, seed],
                           [trk, cut, tex, fin, views, rep, files])

            with gr.Tab("🖼️ Lithophane"):
                gr.Markdown("A thin photo panel that shows the picture when lit from behind. No AI, so the result is exact.")
                with gr.Row():
                    lphoto = gr.Image(type="filepath", sources=["upload", "webcam", "clipboard"], label="Photo", height=320)
                    with gr.Column():
                        lwidth = gr.Slider(50, 200, 100, step=5, label="Width (mm)")
                        lprof = gr.Dropdown(PROFILES, value="fdm_detail_pla" if "fdm_detail_pla" in PROFILES else PROFILES[0], label="Profile")
                        lbtn = gr.Button("✨ Create lithophane", variant="primary", size="lg")
                        ltrk = gr.HTML()
                with gr.Row():
                    lview = gr.Model3D(label="Preview", height=360)
                    with gr.Column():
                        lrep = gr.Markdown()
                        lfiles = gr.File(file_count="multiple", label="Downloads")
                lbtn.click(run_litho, [lphoto, lwidth, lprof], [ltrk, lview, lrep, lfiles])

            with gr.Tab("📐 Exact-size part"):
                gr.Markdown("Stands, keychains and brackets that must hit exact millimetres (CadQuery).")
                with gr.Row():
                    with gr.Column():
                        tmpl = gr.Radio(list(cad.TEMPLATES), value="Phone stand", label="Template")
                        ktext = gr.Textbox("HELLO", label="Keychain text", visible=False)
                        swidth = gr.Slider(50, 120, 80, step=1, label="Stand width (mm)")
                        req = gr.Textbox(lines=2, label="…or describe a custom part (needs Claude)",
                                         placeholder="wall bracket 60mm wide with two M3 holes 40mm apart")
                        cprof = gr.Dropdown(PROFILES, value="fdm_detail_pla" if "fdm_detail_pla" in PROFILES else PROFILES[0], label="Profile")
                        cbtn = gr.Button("✨ Build part", variant="primary", size="lg")
                        ctrk = gr.HTML()
                    with gr.Column():
                        cview = gr.Model3D(label="Preview", height=360)
                        crep = gr.Markdown()
                        cfiles = gr.File(file_count="multiple", label="Downloads")
                tmpl.change(lambda t: (gr.update(visible=t == "Name keychain"), gr.update(visible=t == "Phone stand")),
                            tmpl, [ktext, swidth])
                cbtn.click(run_cad, [tmpl, ktext, swidth, req, cprof], [ctrk, cview, crep, cfiles])

            with gr.Tab("🗂️ Orders"):
                with gr.Row():
                    hsel = gr.Dropdown([], label="Open an order", scale=4)
                    href = gr.Button("↻ Refresh", scale=1)
                with gr.Row(equal_height=True):
                    h_gal = gr.Gallery(label="Design options", columns=3, height=240)
                    h_design = gr.Image(label="Chosen design / input", height=240)
                with gr.Row(equal_height=True):
                    h_tex = gr.Model3D(label="AI 3D model", height=360, clear_color=[0.96, 0.96, 0.97, 1])
                    h_fin = gr.Model3D(label="Print-ready (drag to rotate)", height=360, clear_color=[0.93, 0.95, 1, 1])
                h_views = gr.Image(label="QA turntable", height=230)
                with gr.Row():
                    h_rep = gr.Markdown()
                    h_files = gr.File(file_count="multiple", label="Downloads")
                h_out = [h_gal, h_design, h_tex, h_fin, h_views, h_rep, h_files]

                def refresh():
                    c = history_choices()
                    return gr.update(choices=c, value=c[0][1] if c else None)
                href.click(refresh, None, hsel)
                hsel.change(open_job, hsel, h_out)
                ui.load(refresh, None, hsel)

            with gr.Tab("🔌 Setup"):
                st = gr.Markdown(status_md())
                gr.Button("↻ Re-check").click(status_md, None, st)
                gr.Markdown("Set API keys in `.env`, then restart (`docker compose up -d`). Local models need the GPU "
                            "worker; see the README section **Local models**.")
    return ui


def main():
    db.init()
    build_ui().queue(default_concurrency_limit=1).launch(
        theme=gr.themes.Soft(primary_hue="violet"), css=CSS,
        server_name=HOST, server_port=PORT, allowed_paths=[str(JOBS_DIR)])
