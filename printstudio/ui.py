"""PrintStudio web UI (Gradio, mounted inside the FastAPI app; see api.py).

All work runs in the background runner. The UI only creates orders, enqueues tasks and
polls the database, so closing the browser never interrupts a build."""
import json
import os
import shutil
from pathlib import Path

import gradio as gr

from . import db, providers, tasks
from .config import APP_NAME, JOBS_DIR
from .pipeline import cad, slicer
from .providers import claude
from .ui_parts import CSS, report_md, tracker

SKIP = gr.skip()
PROFILES = slicer.list_profiles()
CHANNELS = ["Etsy", "Website", "Walk-in", "Instagram", "Other"]
STATUS_BADGE = {"new": "⚪ New", "designing": "🎨 Designing", "awaiting_choice": "👆 Pick a design",
                "building": "⚙️ Building", "ready": "✅ Ready to print", "printing": "🖨️ Printing",
                "shipped": "📦 Shipped", "delivered": "🏁 Delivered", "failed": "❌ Failed",
                "rejected": "⛔ Rejected", "cancelled": "🚫 Cancelled"}


def _f(job_id, *names):
    d = JOBS_DIR / job_id
    return next((str(d / n) for n in names if (d / n).exists()), None)


def _times(progress):
    return {int(k): v for k, v in (progress or {}).get("times", {}).items()}


# ---------------------------------------------------------------- rendering helpers

def qa_md(qa):
    if not qa:
        return ""
    v = {"print": "🟢 Print it", "regenerate": "🟡 Regenerate"}.get(qa["recommendation"], "🔴 " + qa["recommendation"])
    return f"### 🔍 AI QA: {qa['score']}/10 · {v}\n" + ("\n".join(f"- {i}" for i in qa["issues"]) or "- No issues") + "\n\n"


def full_report(r):
    if not r:
        return ""
    md = qa_md(r.get("qa"))
    if r.get("engine"):
        md += f"_3D engine: {r['engine']}_\n\n"
    return md + report_md(r["gate"], r.get("slice"), r.get("multicolor"))


def brief_md(b, status):
    if not b:
        return "_No brief yet._"
    if not b.get("acceptable", True):
        return f"### ⛔ Order rejected\n{b.get('rejection_reason', '')}"
    notes = "\n".join(f"- {n}" for n in b.get("printability_notes", []))
    return f"### {b['subject']}\n**Suggested:** {b['suggested_height_mm']} mm · {b['suggested_colors']} colour(s)\n\n{notes}"


def header_md(j):
    if not j:
        return "### No order open\nCreate one in **＋ New order**, or pick one from **🗂️ Orders**."
    who = " · ".join(x for x in [j["customer_name"], j["channel"], f"#{j['external_id']}" if j["external_id"] else "",
                                 f"${j['price']:.2f}" if j["price"] is not None else ""] if x)
    cost = sum(c.get("usd", 0) for c in j["costs"] or [])
    return (f"## {j['title'] or j['id']}\n**{STATUS_BADGE.get(j['status'], j['status'])}**"
            + (f" · {who}" if who else "") + f" · API cost so far **${cost:.2f}** · <code>{j['id']}</code>"
            + (f"\n\n> ⚠️ {j['error'][:400]}" if j["error"] and j["status"] in ("failed", "rejected") else ""))


def costs_md(j):
    rows = j["costs"] if j else []
    if not rows:
        return "_No API costs recorded._"
    out = ["| Step | Provider | USD | Detail |", "|---|---|---:|---|"]
    out += [f"| {c['step']} | {c['provider']} | {c['usd']:.3f} | {c.get('detail', '')} |" for c in rows]
    out.append(f"| **Total** | | **{sum(c['usd'] for c in rows):.2f}** | estimates |")
    return "\n".join(out)


def activity(t):
    if not t:
        return ""
    icon = {"queued": "⏳ Queued", "running": "⚙️ Working", "done": "✅ Done", "failed": "❌ Failed",
            "cancelled": "🚫 Cancelled"}[t["status"]]
    msg = t["error"] if t["status"] == "failed" else t["note"]
    return f"**{icon}: {t['type']}** · {msg or ''}"


# ---------------------------------------------------------------- the order workspace view

VIEW_KEYS = ["header", "activity", "brief", "prompt", "gal", "trk", "cut", "tex", "fin", "views", "report",
             "files", "costs", "busy", "status"]


def compute_view(job_id):
    j = db.get(job_id) if job_id else None
    if not j:
        return {k: None for k in VIEW_KEYS} | {"header": header_md(None), "busy": False}
    last = db.latest_task(job_id)
    build = next((t for t in reversed(db.tasks_for(job_id)) if t["type"] in ("build", "lithophane", "part")), None)
    busy = bool(last and last["status"] in ("queued", "running"))
    stages = tasks.BUILD_STAGES if (build and build["type"] == "build") else tasks.SIMPLE_STAGES
    if build:
        failed = max(build["stage"], 0) if build["status"] == "failed" else None
        cur = len(stages) if build["status"] == "done" else max(build["stage"], 0)
        labels = list(stages)
        if (build.get("checkpoint") or {}).get("qa_skipped"):
            labels[-1] = "AI QA (skipped)"
        trk = tracker(labels, cur, _times(build["progress"]), failed=failed,
                      note=(build["error"] if build["status"] == "failed" else build["note"]) or "")
    else:
        trk = tracker(stages, -1, note="Build progress appears here.")
    pr = (build or {}).get("progress") or {}
    return {
        "header": header_md(j),
        "activity": activity(last),
        "brief": brief_md(j["brief"], j["status"]),
        "prompt": (j["brief"] or {}).get("image_prompt"),
        "gal": [p for p in (j["designs"] or []) if os.path.exists(p)] or None,
        "trk": trk,
        "cut": _f(job_id, "nobg.png") or pr.get("nobg"),
        "tex": _f(job_id, "textured.glb", "preview_color.glb", "raw.glb"),
        "fin": _f(job_id, "preview_print_color.glb.view.glb", "model.stl.view.glb", "preview_print_color.glb", "model.stl"),
        "views": _f(job_id, "qa_views.png"),
        "report": full_report(j["report"]),
        "files": tasks.downloads(job_id) or None,
        "costs": costs_md(j),
        "busy": busy,
        "status": j["status"],
    }


def _outputs(view, last, force=False):
    """Only send what changed (re-sending a 3D model reloads the viewer)."""
    out = []
    for k in VIEW_KEYS:
        v = view[k]
        if k == "busy":
            continue
        if not force and last.get(k) == v:
            out.append(SKIP)
        elif k == "prompt" and not force and last.get(k) is not None:
            out.append(SKIP)          # never overwrite the operator's prompt edits while polling
        elif k == "views":
            out.append(gr.update(value=v, visible=v is not None))
        else:
            out.append(v)
    busy = view["busy"]
    btn = gr.update(interactive=not busy) if force or last.get("busy") != busy else SKIP
    return out + [btn, btn, btn, gr.update(visible=busy) if force or last.get("busy") != busy else SKIP]


def poll(job_id, last):
    if not job_id:
        return [SKIP] * (len(VIEW_KEYS) - 1 + 4) + [last]
    view = compute_view(job_id)
    out = _outputs(view, last or {})
    return out + [view]


def load(job_id):
    if job_id:   # older orders: create the Y-up display copy once
        for src in ("preview_print_color.glb", "model.stl"):
            f = JOBS_DIR / job_id / src
            if f.exists() and not Path(str(f) + ".view.glb").exists():
                try:
                    tasks.display_copy(f)
                except Exception:
                    pass
                break
    view = compute_view(job_id)
    j = db.get(job_id) if job_id else None
    manage = [(j or {}).get("customer_name", ""), (j or {}).get("customer_email", ""),
              (j or {}).get("channel") or None, (j or {}).get("external_id", ""),
              (j or {}).get("price"), (j or {}).get("notes", "")]
    if j and j["brief"]:
        b = j["brief"]
        sizes = [gr.update(value=b.get("suggested_height_mm", 100)), gr.update(value=min(4, max(1, b.get("suggested_colors", 4))))]
    else:
        sizes = [SKIP, SKIP]
    chosen = j["chosen_design"] if j and j["chosen_design"] and os.path.exists(j["chosen_design"]) else \
        ((view["gal"] or [None])[0])
    prov = (j or {}).get("providers") or {}
    defaults = providers.defaults()
    pick = [gr.update(value=prov.get(s, defaults[s])) for s in ("design", "mesh", "qa")]
    return _outputs(view, {}, force=True) + [view, chosen] + manage + sizes + pick


# ---------------------------------------------------------------- actions

def create_order(text, photo, cust, email, channel, ext, price, brief_p, design_p, mesh_p, qa_p):
    if not (text or "").strip() and not photo:
        raise gr.Error("Describe the order or add a customer photo.")
    try:
        providers.require("brief", brief_p)
    except RuntimeError as e:
        raise gr.Error(str(e))
    job_id = tasks.new_job("order", (text or "Photo order")[:80], {"text": text, "has_photo": bool(photo)},
                           customer_name=cust or "", customer_email=email or "", channel=channel or "",
                           external_id=ext or "", price=price, status="designing",
                           providers={"brief": brief_p, "design": design_p, "mesh": mesh_p, "qa": qa_p})
    if photo:
        shutil.copy(photo, JOBS_DIR / job_id / "customer_photo.png")
    db.enqueue(job_id, "brief", {"text": text, "provider": brief_p})
    gr.Info("Order created. Reading it now…")
    return job_id, gr.Tabs(selected="ws")


def gen_designs(job_id, prompt, n, design_p, seed, more=False):
    j = db.get(job_id) if job_id else None
    if not j or not j["brief"]:
        raise gr.Error("Wait for the brief first.")
    if not j["brief"].get("acceptable", True):
        raise gr.Error("This order was rejected by the brief.")
    try:
        providers.require("design", design_p)
    except RuntimeError as e:
        raise gr.Error(str(e))
    b = dict(j["brief"]); b["image_prompt"] = prompt
    db.update(job_id, brief=b, status="designing", providers={**(j["providers"] or {}), "design": design_p})
    start = len(j["designs"] or []) if more else 0
    if not more:
        db.update(job_id, designs=[])
        for p in (JOBS_DIR / job_id).glob("design_*.png"):
            p.unlink()
    db.enqueue(job_id, "designs", {"provider": design_p, "prompt": prompt, "n": int(n), "seed": int(seed), "start": start})


def pick(imgs, evt: gr.SelectData):
    it = imgs[evt.index]
    return it[0] if isinstance(it, (list, tuple)) else (it.get("image", {}).get("path") if isinstance(it, dict) else it)


def start_build(job_id, chosen, height, colors, mesh_p, qa_p, profile, supports, quality, seed):
    j = db.get(job_id) if job_id else None
    if not j or not chosen:
        raise gr.Error("Pick a design first.")
    try:
        providers.require("mesh", mesh_p)
    except RuntimeError as e:
        raise gr.Error(str(e))
    d = JOBS_DIR / job_id
    for f in ("nobg.png", "raw.glb", "textured.glb", "preview_color.glb", "model.stl", "print_color.3mf",
              "preview_print_color.glb", "print.gcode", "print.3mf", "qa_views.png", "report.json",
              "model.stl.view.glb", "preview_print_color.glb.view.glb"):
        (d / f).unlink(missing_ok=True)       # a new build starts clean
    # the picked image may be a UI temp file: copy it to the order folder (shared with the runner)
    src = Path(chosen)
    match = next((Path(p) for p in (j["designs"] or []) if Path(p).name == src.name and Path(p).exists()), None)
    chosen = str(match or d / "chosen.png")
    if not match:
        shutil.copy(src, chosen)
    db.update(job_id, report=None, providers={**(j["providers"] or {}), "mesh": mesh_p, "qa": qa_p})
    db.enqueue(job_id, "build", {"design": chosen, "height": height, "colors": int(colors), "mesh": mesh_p,
                                 "qa": qa_p, "profile": profile, "supports": bool(supports),
                                 "quality": quality, "seed": int(seed)})
    gr.Info("Build queued. You can close this page; it keeps going.")


def cancel_task(job_id):
    t = db.latest_task(job_id) if job_id else None
    if t and t["status"] in ("queued", "running"):
        db.cancel(t["id"])
        gr.Info("Cancelling… (it stops at the next step)")


def save_manage(job_id, status, cust, email, channel, ext, price, notes):
    if not job_id:
        raise gr.Error("No order open.")
    db.update(job_id, status=status, customer_name=cust or "", customer_email=email or "", channel=channel or "",
              external_id=ext or "", price=price, notes=notes or "")
    gr.Info("Saved.")


def delete_order(job_id, confirm):
    if not job_id:
        raise gr.Error("No order open.")
    if not confirm:
        raise gr.Error("Tick “Yes, delete this order and its files” first.")
    db.delete(job_id)
    shutil.rmtree(JOBS_DIR / job_id, ignore_errors=True)
    gr.Info("Order deleted.")
    return None, False


def new_litho(photo, width, profile):
    if not photo:
        raise gr.Error("Upload a photo first.")
    job_id = tasks.new_job("lithophane", "Lithophane", {"width_mm": width}, status="building")
    shutil.copy(photo, JOBS_DIR / job_id / "input.png")
    db.enqueue(job_id, "lithophane", {"width": width, "profile": profile})
    return job_id, gr.Tabs(selected="ws")


def new_part(template, text, width, request, profile):
    if (request or "").strip() and not claude.available()[0]:
        raise gr.Error("Free-form parts need Claude (ANTHROPIC_API_KEY). The templates work without it.")
    job_id = tasks.new_job("part", (request or template)[:80], {"template": template, "request": request}, status="building")
    db.enqueue(job_id, "part", {"template": template, "text": text, "width": width, "request": request, "profile": profile})
    return job_id, gr.Tabs(selected="ws")


# ---------------------------------------------------------------- orders list & dashboard

def orders_table(query="", status=""):
    rows = db.recent(query=query or None, status=status or None)
    return [[j["id"], j["created_at"].strftime("%Y-%m-%d %H:%M"), STATUS_BADGE.get(j["status"], j["status"]),
             j["title"][:60], j["customer_name"], j["channel"], j["external_id"],
             f"{j['price']:.2f}" if j["price"] is not None else "", f"{sum(c['usd'] for c in j['costs'] or []):.2f}"]
            for j in rows]


ORDER_COLS = ["Order", "Created", "Status", "Title", "Customer", "Channel", "Ext #", "Price $", "API $"]


def open_from_table(table, evt: gr.SelectData):
    row = evt.row_value if hasattr(evt, "row_value") and evt.row_value else table.iloc[evt.index[0]].tolist()
    return row[0], gr.Tabs(selected="ws")


def dashboard_md():
    jobs = db.recent(limit=2000)
    by = {}
    for j in jobs:
        by[j["status"]] = by.get(j["status"], 0) + 1
    revenue = sum(j["price"] or 0 for j in jobs if j["status"] in ("ready", "printing", "shipped", "delivered"))
    spend = sum(c["usd"] for j in jobs for c in j["costs"] or [])
    active = db.active_tasks()
    cards = "".join(f"<div class='card'><div class='n'>{by.get(s, 0)}</div><div class='l'>{STATUS_BADGE[s]}</div></div>"
                    for s in ("designing", "awaiting_choice", "building", "ready", "printing", "shipped"))
    cards += f"<div class='card'><div class='n'>${revenue:,.0f}</div><div class='l'>💰 Order value</div></div>"
    cards += f"<div class='card'><div class='n'>${spend:,.2f}</div><div class='l'>☁️ API spend</div></div>"
    q = "".join(f"<li><b>{t['type']}</b> · {t['job_id']} · {t['status']} · {t['note'] or ''}</li>" for t in active) \
        or "<li>Idle</li>"
    return f"<div class='cards'>{cards}</div><h4>Work queue</h4><ul class='queue'>{q}</ul>"


# ---------------------------------------------------------------- settings

def providers_md():
    rows = ["| Step | Option | Where | Status |", "|---|---|---|---|"]
    for step, opts in providers.STEPS.items():
        for o in opts:
            ok, why = o.check()
            rows.append(f"| {providers.STEP_LABELS[step]} | {o.label} | {o.where} | {'🟢 ready' if ok else '⚪ ' + why} |")
    ok = shutil.which(slicer.PRUSA_SLICER) or os.path.exists(slicer.PRUSA_SLICER)
    rows.append(f"| Slicer | PrusaSlicer | local | {'🟢 ready' if ok else '🔴 not found'} |")
    return "\n".join(rows)


def presets_md():
    out = []
    for k, (label, ch) in providers.PRESETS.items():
        ready, missing = providers.preset_ready(k)
        out.append(f"- **{label}**: " + ("🟢 ready" if ready else "⚪ needs " + "; ".join(missing)))
    return "\n".join(out)


def apply_preset(name):
    _, ch = providers.PRESETS[name]
    return [gr.update(value=ch[s]) for s in ("brief", "design", "mesh", "qa")]


def save_defaults(b, d, m, q):
    providers.save_defaults({"brief": b, "design": d, "mesh": m, "qa": q})
    gr.Info("Defaults saved. New orders use them.")


def run_tests():
    lines = []
    seen = set()
    for step, opts in providers.STEPS.items():
        for o in opts:
            if o.where == "none" or (o.test, o.where) in seen:
                continue
            seen.add((o.test, o.where))
            ok, msg = providers.test(step, o.id)
            lines.append(f"- {'🟢' if ok else '🔴'} **{o.label.split(':')[0].split('(')[0].strip()}**: {msg}")
    return "\n".join(lines) + "\n\n_Connection tests use free endpoints only (no images or models are generated)._"


# ---------------------------------------------------------------- layout

def build_ui():
    dd = lambda step, label, **kw: gr.Dropdown(providers.choices(step), value=providers.defaults()[step], label=label, **kw)
    with gr.Blocks(title=APP_NAME) as ui:
        gr.HTML(f"<div id='hero'><h1>{APP_NAME}</h1><p>Customer photo or idea → design → 3D model → "
                "print-ready multi-colour file. Choose cloud or local for each step.</p></div>")
        job = gr.State(None)
        last = gr.State({})
        with gr.Tabs() as tabs:
            # ------------------------------------------------ dashboard
            with gr.Tab("📊 Dashboard", id="dash"):
                dash = gr.HTML()
                gr.Button("↻ Refresh", size="sm").click(dashboard_md, None, dash)

            # ------------------------------------------------ new order
            with gr.Tab("＋ New order", id="new"):
                with gr.Row():
                    with gr.Column(scale=3):
                        otext = gr.Textbox(lines=3, label="What did the customer ask for?",
                                           placeholder="Pixar-style figurine of my golden retriever Max, about 10 cm, red bandana")
                        ophoto = gr.Image(type="filepath", sources=["upload", "webcam", "clipboard"],
                                          label="Customer photo (optional)", height=240)
                    with gr.Column(scale=2):
                        with gr.Group():
                            ocust = gr.Textbox(label="Customer name")
                            oemail = gr.Textbox(label="Customer email")
                            with gr.Row():
                                ochan = gr.Dropdown(CHANNELS, label="Channel", allow_custom_value=True)
                                oext = gr.Textbox(label="Order # (Etsy etc.)")
                            oprice = gr.Number(label="Price charged ($)", precision=2)
                with gr.Accordion("⚙️ How should this order be made? (cloud or local per step)", open=True):
                    with gr.Row():
                        preset = gr.Radio([(v[0], k) for k, v in providers.PRESETS.items()], label="Quick presets", value=None)
                    with gr.Row():
                        p_brief = dd("brief", "① Order brief")
                        p_design = dd("design", "② Design images")
                        p_mesh = dd("mesh", "③ 3D model")
                        p_qa = dd("qa", "④ Quality check")
                    preset.change(apply_preset, preset, [p_brief, p_design, p_mesh, p_qa])
                cbtn = gr.Button("🧠 Create order & read it", variant="primary", size="lg")

            # ------------------------------------------------ workspace
            with gr.Tab("🛠️ Order workspace", id="ws"):
                header = gr.Markdown(header_md(None))
                with gr.Row():
                    act = gr.Markdown()
                    cancel = gr.Button("⏹ Cancel current step", size="sm", variant="stop", visible=False, scale=0)
                gr.Markdown("### ① Brief")
                with gr.Row():
                    brief = gr.Markdown()
                    prompt = gr.Textbox(lines=5, label="Design prompt (edit freely, then generate)")
                gr.Markdown("### ② Designs")
                with gr.Row():
                    with gr.Column(scale=3):
                        with gr.Row():
                            w_design = dd("design", "Design images")
                            n = gr.Slider(1, 4, 3, step=1, label="How many")
                        with gr.Row():
                            gbtn = gr.Button("🎨 Generate designs", variant="primary")
                            mbtn = gr.Button("➕ More designs")
                        gal = gr.Gallery(columns=4, height=260, allow_preview=False, object_fit="contain", label="Designs (click one)")
                    with gr.Column(scale=2):
                        chosen = gr.Image(type="filepath", label="Selected design", height=260, interactive=False)
                gr.Markdown("### ③ Build")
                with gr.Row():
                    w_mesh = dd("mesh", "3D model")
                    w_qa = dd("qa", "Quality check")
                    height = gr.Slider(30, 250, 100, step=5, label="Height (mm)")
                    colors = gr.Radio([1, 2, 3, 4], value=4, label="Filament colours")
                with gr.Accordion("Advanced", open=False):
                    with gr.Row():
                        profile = gr.Dropdown(PROFILES, value="kobra_x_4color" if "kobra_x_4color" in PROFILES else PROFILES[0],
                                              label="Printer profile (single colour)")
                        supports = gr.Checkbox(True, label="Auto supports")
                        quality = gr.Radio([("Draft", "draft"), ("High", "high"), ("Ultra", "ultra")], value="high",
                                           label="Local 3D detail")
                        seed = gr.Number(0, precision=0, label="Variation #")
                bbtn = gr.Button("🚀 Build print files", variant="primary", size="lg")
                trk = gr.HTML(tracker(tasks.BUILD_STAGES, -1, note="Build progress appears here."))
                with gr.Row(equal_height=True):
                    cut = gr.Image(label="Cut-out", height=300, interactive=False)
                    tex = gr.Model3D(label="AI 3D model", height=300, clear_color=[0.96, 0.96, 0.97, 1])
                    fin = gr.Model3D(label="Print-ready · filament colours", height=300, clear_color=[0.93, 0.95, 1, 1])
                views = gr.Image(label="QA turntable", height=220)
                with gr.Row():
                    report = gr.Markdown()
                    files = gr.File(file_count="multiple", label="Downloads: colour 3MF · STL · G-code")
                with gr.Accordion("📦 Order details, status & costs", open=False):
                    with gr.Row():
                        m_status = gr.Dropdown([(STATUS_BADGE[s], s) for s in db.STATUSES], label="Status")
                        m_cust = gr.Textbox(label="Customer")
                        m_email = gr.Textbox(label="Email")
                        m_chan = gr.Dropdown(CHANNELS, label="Channel", allow_custom_value=True)
                        m_ext = gr.Textbox(label="Order #")
                        m_price = gr.Number(label="Price $", precision=2)
                    m_notes = gr.Textbox(lines=2, label="Internal notes")
                    m_save = gr.Button("💾 Save details")
                    costs = gr.Markdown()
                    with gr.Row():
                        m_confirm = gr.Checkbox(label="Yes, delete this order and its files")
                        m_del = gr.Button("🗑 Delete order", variant="stop")
                timer = gr.Timer(2.0)

            # ------------------------------------------------ orders list
            with gr.Tab("🗂️ Orders", id="orders"):
                with gr.Row():
                    q = gr.Textbox(label="Search", placeholder="title, customer, order #", scale=3)
                    qs = gr.Dropdown([("All", "")] + [(STATUS_BADGE[s], s) for s in db.STATUSES], value="", label="Status", scale=1)
                    qr = gr.Button("↻ Refresh", scale=0)
                table = gr.Dataframe(headers=ORDER_COLS, interactive=False, wrap=True)
                gr.Markdown("_Click a row to open the order._")

            # ------------------------------------------------ lithophane / parts
            with gr.Tab("🖼️ Lithophane", id="litho"):
                gr.Markdown("A thin photo panel that shows the picture when lit from behind. No AI, so the result is exact.")
                with gr.Row():
                    lphoto = gr.Image(type="filepath", sources=["upload", "webcam", "clipboard"], label="Photo", height=300)
                    with gr.Column():
                        lwidth = gr.Slider(50, 200, 100, step=5, label="Width (mm)")
                        lprof = gr.Dropdown(PROFILES, value="fdm_detail_pla" if "fdm_detail_pla" in PROFILES else PROFILES[0], label="Profile")
                        lbtn = gr.Button("✨ Create lithophane", variant="primary")
            with gr.Tab("📐 Exact-size part", id="part"):
                with gr.Row():
                    with gr.Column():
                        tmpl = gr.Radio(list(cad.TEMPLATES), value="Phone stand", label="Template")
                        ktext = gr.Textbox("HELLO", label="Keychain text", visible=False)
                        swidth = gr.Slider(50, 120, 80, step=1, label="Stand width (mm)")
                    with gr.Column():
                        req = gr.Textbox(lines=3, label="…or describe a custom part (Claude writes the CAD)",
                                         placeholder="wall bracket 60mm wide with two M3 holes 40mm apart")
                        cprof = gr.Dropdown(PROFILES, value="fdm_detail_pla" if "fdm_detail_pla" in PROFILES else PROFILES[0], label="Profile")
                        pbtn = gr.Button("✨ Build part", variant="primary")
                tmpl.change(lambda t: (gr.update(visible=t == "Name keychain"), gr.update(visible=t == "Phone stand")),
                            tmpl, [ktext, swidth])

            # ------------------------------------------------ settings
            with gr.Tab("⚙️ Settings", id="settings"):
                gr.Markdown("### Default pipeline\nUsed for every new order (you can still change it per order).")
                s_preset = gr.Radio([(v[0], k) for k, v in providers.PRESETS.items()], label="Presets", value=None)
                with gr.Row():
                    s_brief = dd("brief", "① Order brief")
                    s_design = dd("design", "② Design images")
                    s_mesh = dd("mesh", "③ 3D model")
                    s_qa = dd("qa", "④ Quality check")
                s_preset.change(apply_preset, s_preset, [s_brief, s_design, s_mesh, s_qa])
                gr.Button("💾 Save as default", variant="primary").click(save_defaults, [s_brief, s_design, s_mesh, s_qa])
                pres = gr.Markdown()
                gr.Markdown("### Providers")
                pmd = gr.Markdown()
                with gr.Row():
                    tbtn = gr.Button("🔌 Test connections")
                    rbtn = gr.Button("↻ Re-check")
                tmd = gr.Markdown()
                gr.Markdown("API keys live in `.env` (restart after editing: `docker compose up -d`). Local models need the "
                            "GPU worker: see the README section **Local models**.")
                tbtn.click(run_tests, None, tmd)
                rbtn.click(lambda: (providers_md(), presets_md()), None, [pmd, pres])

        # ------------------------------------------------ wiring
        view_out = [header, act, brief, prompt, gal, trk, cut, tex, fin, views, report, files, costs, m_status,
                    gbtn, mbtn, bbtn, cancel]
        manage = [m_status, m_cust, m_email, m_chan, m_ext, m_price, m_notes]
        load_out = view_out + [last, chosen] + manage[1:] + [height, colors, w_design, w_mesh, w_qa]

        timer.tick(poll, [job, last], view_out + [last], show_progress="hidden")
        job.change(load, job, load_out, show_progress="hidden")

        cbtn.click(create_order, [otext, ophoto, ocust, oemail, ochan, oext, oprice, p_brief, p_design, p_mesh, p_qa],
                   [job, tabs])
        gbtn.click(gen_designs, [job, prompt, n, w_design, seed])
        mbtn.click(lambda *a: gen_designs(*a, more=True), [job, prompt, n, w_design, seed])
        gal.select(pick, [gal], [chosen])
        bbtn.click(start_build, [job, chosen, height, colors, w_mesh, w_qa, profile, supports, quality, seed])
        cancel.click(cancel_task, job)
        m_save.click(save_manage, [job] + manage)
        m_del.click(delete_order, [job, m_confirm], [job, m_confirm])

        qr.click(orders_table, [q, qs], table)
        q.submit(orders_table, [q, qs], table)
        qs.change(orders_table, [q, qs], table)
        table.select(open_from_table, table, [job, tabs])

        lbtn.click(new_litho, [lphoto, lwidth, lprof], [job, tabs])
        pbtn.click(new_part, [tmpl, ktext, swidth, req, cprof], [job, tabs])

        tabs.select(lambda: (orders_table(), dashboard_md()), None, [table, dash])
        ui.load(lambda: (dashboard_md(), orders_table(), providers_md(), presets_md()), None, [dash, table, pmd, pres])
    return ui
