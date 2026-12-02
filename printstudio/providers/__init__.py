"""Provider registry: one entry per option for each pipeline step.

Every option has a stable id (stored on orders and in settings), a label, whether it is cloud or
local, an availability check, a free connection test and a rough cost. Switching between cloud and
local is just choosing ids, individually or through a preset."""
from dataclasses import dataclass, field
from typing import Callable

from . import claude, gemini, local, tripo


def _always():
    return True, ""


def _none_test():
    return "OK · no service needed"


@dataclass(frozen=True)
class Option:
    id: str
    label: str
    where: str                      # "cloud" | "local" | "none"
    check: Callable = _always
    test: Callable = _none_test
    est_usd: float = 0.0            # rough cost per use (per image for designs)
    meta: dict = field(default_factory=dict)


STEPS = {
    "brief": [
        Option("claude", "Claude: IP check + design brief", "cloud", claude.available, claude.test_connection, 0.05),
        Option("none", "No AI: use the order text as the prompt", "none"),
    ],
    "design": [
        *[Option(k, v[0], "cloud", gemini.available, gemini.test_connection, v[2], {"model": v[1]})
          for k, v in gemini.MODELS.items()],
        Option("sdxl", "Local SDXL (GPU worker)", "local", local.available, local.test_connection),
        Option("photo", "Use the customer photo as-is", "none"),
    ],
    "mesh": [
        *[Option(k, v[0], "cloud", tripo.available, tripo.test_connection,
                 tripo.CREDITS_PER_MODEL * tripo.USD_PER_CREDIT, {"model": v[1]}) for k, v in tripo.MODELS.items()],
        Option("hunyuan", "Local Hunyuan3D-2 + texture (GPU worker)", "local", local.available, local.test_connection),
    ],
    "qa": [
        Option("claude", "Claude visual QA", "cloud", claude.available, claude.test_connection, 0.05),
        Option("skip", "Skip QA", "none"),
    ],
}
STEP_LABELS = {"brief": "① Order brief", "design": "② Design images", "mesh": "③ 3D model", "qa": "④ Quality check"}

PRESETS = {
    "cloud": ("☁️ Best quality (all cloud)", {"brief": "claude", "design": "gemini-pro", "mesh": "tripo-v3.5", "qa": "claude"}),
    "hybrid": ("⚖️ Hybrid (cloud AI, local 3D)", {"brief": "claude", "design": "gemini-pro", "mesh": "hunyuan", "qa": "claude"}),
    "local": ("🖥️ Fully local (free, private)", {"brief": "none", "design": "sdxl", "mesh": "hunyuan", "qa": "skip"}),
    "photo": ("📷 Photo → local 3D (free)", {"brief": "none", "design": "photo", "mesh": "hunyuan", "qa": "skip"}),
}


def option(step, opt_id) -> Option:
    for o in STEPS[step]:
        if o.id == opt_id:
            return o
    raise KeyError(f"Unknown {step} provider {opt_id!r}")


def status(step):
    return {o.id: o.check() for o in STEPS[step]}


def first_available(step):
    return next((o.id for o in STEPS[step] if o.check()[0]), STEPS[step][-1].id)


def defaults():
    """Saved defaults (settings table), falling back to the best available option per step."""
    from .. import db
    saved = db.get_setting("pipeline_defaults", {}) or {}
    out = {}
    for step in STEPS:
        oid = saved.get(step)
        out[step] = oid if oid and any(o.id == oid for o in STEPS[step]) else first_available(step)
    return out


def save_defaults(choice):
    from .. import db
    db.set_setting("pipeline_defaults", {s: choice[s] for s in STEPS if s in choice})


def preset_ready(name):
    """(ready, missing reasons) for a preset."""
    _, ch = PRESETS[name]
    missing = [f"{STEP_LABELS[s]}: {why}" for s, oid in ch.items() for ok, why in [option(s, oid).check()] if not ok]
    return not missing, missing


def require(step, opt_id):
    ok, why = option(step, opt_id).check()
    if not ok:
        raise RuntimeError(f"{option(step, opt_id).label} isn't available: {why}")


def choices(step):
    """Dropdown choices with an availability marker."""
    out = []
    for o in STEPS[step]:
        ok, why = o.check()
        tag = {"cloud": "☁️", "local": "🖥️", "none": "·"}[o.where]
        out.append((f"{tag} {o.label}" + ("" if ok else f"  (unavailable: {why})"), o.id))
    return out


def test(step, opt_id):
    try:
        return True, option(step, opt_id).test()
    except Exception as e:
        return False, str(e)[:300]
