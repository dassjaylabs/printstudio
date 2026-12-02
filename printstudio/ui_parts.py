"""Shared UI pieces: progress tracker, report markdown, CSS."""


def tracker(stages, current, times=None, failed=None, note=""):
    """HTML progress tracker. current = index of running stage (len(stages) = all done)."""
    times = times or {}
    items = []
    for i, s in enumerate(stages):
        if failed == i:
            cls, icon = "fail", "✕"
        elif i < current:
            cls, icon = "done", "✓"
        elif i == current:
            cls, icon = "run", "<span class='spin'></span>"
        else:
            cls, icon = "todo", str(i + 1)
        t = f"<small>{times[i]:.0f}s</small>" if i in times else "<small>&nbsp;</small>"
        items.append(f"<div class='st {cls}'><div class='dot'>{icon}</div><div class='lbl'>{s}</div>{t}</div>")
    bar = "<div class='bar'>" + "<div class='line'></div>".join(items) + "</div>"
    return f"<div class='tracker'>{bar}<div class='note'>{note}</div></div>"


def swatches(mc):
    if not mc:
        return ""
    chips = " ".join(f"<span style='display:inline-flex;align-items:center;gap:6px;margin-right:14px'>"
                     f"<span style='width:22px;height:22px;border-radius:6px;background:{c};border:1px solid #8885;display:inline-block'></span>"
                     f"<b>Slot {i + 1}</b> {c} · {pct}%</span>" for i, (c, pct) in enumerate(zip(mc["palette"], mc["area_pct"])))
    return "\n\n**🎨 Load these filaments:**<br>" + chips


def report_md(gate, sl=None, mc=None):
    ok = gate.get("passed")
    out = [f"### {'✅ Ready to print' if ok else '❌ Not print-ready'}"]
    for k, v in gate.get("checks", {}).items():
        out.append(f"- {'✅' if v else '❌'} {k}")
    if "size_mm" in gate:
        out.append(f"- 📏 **{' × '.join(map(str, gate['size_mm']))} mm**")
    if gate.get("floating_parts_removed"):
        out.append(f"- 🧹 Removed {gate['floating_parts_removed']} floating fragments")
    if sl:
        tc = sl.get("toolchanges")
        out += ["", "| ⏱ Print time | 🧵 Filament (g per slot) | 💲 Material |" + (" 🔁 Colour swaps |" if tc else ""),
                "|---|---|---|" + ("---|" if tc else ""),
                f"| **{sl['print_time']}** | {sl['filament_g']} | ${sl['filament_cost_usd']} |" + (f" {tc} |" if tc else ""),
                "", "> ⚠️ **Estimate from a generic profile.** Open **" + ("print_color.3mf" if mc else "print.3mf") +
                "** in Anycubic SlicerNext (or OrcaSlicer/Bambu Studio), select your printer, and slice there. "
                "Don't send print.gcode to the printer."]
    return "\n".join(out) + swatches(mc)


CSS = """
.gradio-container{max-width:1280px!important;margin:auto}
#hero{padding:18px 22px;border-radius:16px;background:linear-gradient(135deg,#1e293b,#4338ca);color:#fff;margin-bottom:6px}
#hero h1{margin:0;font-size:26px;color:#fff} #hero p{margin:4px 0 0;opacity:.85;color:#fff}
.tracker{padding:14px 10px 6px;border-radius:14px;background:var(--block-background-fill);border:1px solid var(--border-color-primary)}
.bar{display:flex;align-items:flex-start;gap:0}
.st{display:flex;flex-direction:column;align-items:center;min-width:86px;text-align:center}
.st .dot{width:34px;height:34px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:700;
  background:var(--neutral-200);color:var(--neutral-600);transition:all .3s}
.st .lbl{font-size:13px;margin-top:6px;font-weight:600} .st small{opacity:.6;font-size:11px}
.st.done .dot{background:#16a34a;color:#fff} .st.run .dot{background:#4f46e5;color:#fff;box-shadow:0 0 0 6px #4f46e533}
.st.fail .dot{background:#dc2626;color:#fff} .st.todo .lbl{opacity:.5}
.line{flex:1;height:3px;background:var(--neutral-300);margin-top:16px;border-radius:2px}
.note{text-align:center;margin:10px 0 4px;font-size:14px}
.spin{width:14px;height:14px;border:2px solid #fff;border-top-color:transparent;border-radius:50%;display:inline-block;animation:sp 1s linear infinite}
@keyframes sp{to{transform:rotate(360deg)}}
.stagecard{border-radius:14px!important}
.hint{opacity:.8;font-size:14px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px;margin:6px 0 12px}
.card{padding:14px;border-radius:14px;background:var(--block-background-fill);border:1px solid var(--border-color-primary)}
.card .n{font-size:26px;font-weight:700} .card .l{opacity:.75;font-size:13px;margin-top:2px}
.queue{margin:0;padding-left:18px;font-size:14px}
"""

