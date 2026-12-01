"""PrusaSlicer CLI (headless). Profiles live in profiles/*.ini."""
import re
import subprocess
from pathlib import Path

from ..config import PROFILES_DIR, PRUSA_SLICER


def list_profiles():
    return sorted(p.stem for p in PROFILES_DIR.glob("*.ini") if not p.stem.startswith("_"))


def slice_stl(stl, out_gcode, profile="fdm_detail_pla", supports=True, center=(128, 128), extra=(), export_3mf=True):
    ini = str(PROFILES_DIR / f"{profile}.ini")
    cmd = [PRUSA_SLICER, *extra, "--export-gcode", "--load", ini,
           "--center", f"{center[0]},{center[1]}", "-o", str(out_gcode), str(stl)]
    if not supports:
        cmd.insert(1, "--support-material=0")
    # Multi-material output is occasionally corrupt (overflowing time estimate) and the CLI can
    # segfault on exit after writing a good file: judge the OUTPUT, retry until sane.
    r = None
    for _ in range(5):
        Path(out_gcode).unlink(missing_ok=True)
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if not Path(out_gcode).exists():
            continue
        tail = Path(out_gcode).read_text(errors="ignore")[-40000:]
        if "_config = end" not in tail:
            continue
        m = re.search(r"^; estimated printing time \(normal mode\) = (.+)$", tail, re.M)
        days = re.match(r"\s*(\d+)d", m.group(1)) if m else None
        if m and not (days and int(days.group(1)) > 30) and "nan" not in tail.lower():
            break
    else:
        raise RuntimeError("Slicer produced no valid result in 5 tries; open the 3MF in your printer's slicer instead.\n"
                           + ((r.stderr or r.stdout)[-800:] if r else ""))
    if export_3mf:
        subprocess.run([PRUSA_SLICER, "--export-3mf", *extra, "--load", ini,
                        "-o", str(Path(out_gcode).with_suffix(".3mf")), str(stl)], capture_output=True, timeout=600)
    tail = Path(out_gcode).read_text(errors="ignore")[-40000:]

    def grab(k):
        m = re.search(rf"^; {re.escape(k)} = (.+)$", tail, re.M)
        return m.group(1).strip() if m else "?"
    return {"toolchanges": grab("total toolchanges") if "total toolchanges" in tail else None,
            "print_time": grab("estimated printing time (normal mode)"),
            "filament_g": grab("filament used [g]"), "filament_cost_usd": grab("filament cost"),
            "layer_height": grab("layer_height")}
