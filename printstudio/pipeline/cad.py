"""Functional lane: exact-dimension parts via CadQuery.
- Built-in parametric templates work offline.
- Free-form requests ("bracket with two M3 holes 40mm apart") use Claude to write CadQuery
  code when ANTHROPIC_API_KEY is set. The code runs in a separate process with a timeout."""
import os
import re
import subprocess
import sys
import tempfile

RUNNER = """
import cadquery as cq
{code}
cq.exporters.export(result, {out!r})
"""


def template_keychain(text="HELLO", height=6.0):
    return f"""
txt = {text!r}
w = max(40, 9*len(txt)+16)
plate = cq.Workplane("XY").rect(w, 22).extrude(3).edges("|Z").fillet(5)
hole = cq.Workplane("XY").center(-w/2+6, 0).circle(2.5).extrude(3)
letters = cq.Workplane("XY").workplane(offset=3).center(3,0).text(txt, 11, 2.0, kind="bold", halign="center", valign="center")
result = plate.cut(hole).union(letters)
"""


def template_phone_stand(width=80.0, angle=65.0, thickness=4.0):
    return f"""
import math
W={width}; T={thickness}; A=math.radians({angle}); G=T+12  # 12mm slot for phone+case
base = cq.Workplane("XY").box(G+T+90*math.cos(A)+6, W, T, centered=(False, True, False))
# phone rests on the base in front of the lip (x~0) and leans back on a support leaning toward +x
back = (cq.Workplane("XZ").polyline([(G,0),(G+T,0),(G+T+90*math.cos(A),90*math.sin(A)),(G+90*math.cos(A),90*math.sin(A))]).close()
        .extrude(W/2, both=True))
lip = cq.Workplane("XY").box(T, W, 14, centered=(False, True, False)).translate((0, 0, 0))
cable = cq.Workplane("XY").box(40, 14, 40, centered=(True, True, False)).translate((G+T+15, 0, -1))
result = base.union(back).union(lip).cut(cable)
"""


TEMPLATES = {"Name keychain": template_keychain, "Phone stand": template_phone_stand}


def llm_cadquery(request: str) -> str:
    from ..providers.claude import client, MODEL
    msg = client().messages.create(
        model=MODEL, max_tokens=8000,
        system=("You write CadQuery (Python) for FDM 3D printing. Units are millimetres. "
                "Rules: assign the final solid to a variable named `result`; single solid body; "
                "minimum wall 1.6mm; flat bottom on Z=0; add 0.2mm clearance to holes for fits; "
                "fillet sharp external edges where cheap; no imports except cadquery as cq and math. "
                "Return ONLY one ```python code block."),
        messages=[{"role": "user", "content": request}])
    text = next(b.text for b in msg.content if b.type == "text")
    m = re.search(r"```(?:python)?\n(.*?)```", text, re.S)
    return (m.group(1) if m else text).replace("import cadquery as cq", "")


def build(code: str, out_stl: str, timeout=120):
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(RUNNER.format(code=code, out=out_stl))
    r = subprocess.run([sys.executable, "-I", f.name], capture_output=True, text=True, timeout=timeout)
    os.unlink(f.name)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-2000:])
    return out_stl
