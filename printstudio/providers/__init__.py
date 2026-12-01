"""Pick a provider per pipeline step. Each option reports (available, reason) so the UI can
grey out what isn't configured instead of failing mid-order."""
from . import claude, gemini, local, tripo


def _always():
    return True, ""


BRIEF = {"Claude (IP check + design brief)": claude.available, "None (use my text as the prompt)": _always}
DESIGN = {**{f"Gemini · {k}": gemini.available for k in gemini.MODELS},
          "Local SDXL (GPU worker)": local.available,
          "Use customer photo as-is": _always}
MESH = {**{k: tripo.available for k in tripo.MODELS},
        "Local Hunyuan3D-2 (GPU worker)": local.available}
QA = {"Claude visual QA": claude.available, "Skip QA": _always}


def status(options):
    return {k: f() for k, f in options.items()}


def default(options):
    """First configured option."""
    st = status(options)
    return next((k for k, (ok, _) in st.items() if ok), next(iter(options)))


def choices(options):
    """Dropdown choices with an availability marker."""
    return [(k if ok else f"{k}  (unavailable: {why})", k) for k, (ok, why) in status(options).items()]
