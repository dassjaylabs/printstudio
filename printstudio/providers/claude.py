"""Claude (Anthropic): order brief + IP screening, visual QA, free-form CAD code."""
import base64
import json
import os
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

from ..config import APP_NAME

MODEL = os.environ.get("CLAUDE_MODEL", "claude-fable-5-2")
FALLBACK = os.environ.get("CLAUDE_FALLBACK_MODEL", "claude-opus-5-5")


def available():
    return (True, "") if os.environ.get("ANTHROPIC_API_KEY") else (False, "set ANTHROPIC_API_KEY")


def client():
    """Org-level keys need a workspace: set ANTHROPIC_WORKSPACE_ID (optional)."""
    import anthropic
    ws = os.environ.get("ANTHROPIC_WORKSPACE_ID")
    return anthropic.Anthropic(default_headers={"anthropic-workspace-id": ws} if ws else None)


def parse(schema, system, content):
    import anthropic
    c, last = client(), None
    for model in dict.fromkeys((MODEL, FALLBACK)):
        try:
            resp = c.messages.parse(model=model, max_tokens=16000, system=system,
                                    output_config={"effort": "high"},
                                    messages=[{"role": "user", "content": content}], output_format=schema)
        except (anthropic.NotFoundError, anthropic.PermissionDeniedError, anthropic.BadRequestError) as e:
            last = e
            continue
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            last = RuntimeError(f"{model} declined")
            continue
        _record_usage(model, resp.usage)
        return resp.parsed_output
    raise RuntimeError(f"Claude call failed: {last}")


# USD per million tokens (input, output). Override with CLAUDE_PRICES='{"model": [in, out]}'.
PRICES = {"claude-fable-5-2": (8.0, 40.0), "claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (3.0, 15.0)}
PRICES.update({k: tuple(v) for k, v in json.loads(os.environ.get("CLAUDE_PRICES", "{}")).items()})
last_cost = {"usd": 0.0, "model": ""}


def _record_usage(model, usage):
    pin, pout = PRICES.get(model, (8.0, 40.0))
    tin = (usage.input_tokens or 0) + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * 1.25 \
        + (getattr(usage, "cache_read_input_tokens", 0) or 0) * 0.1
    last_cost.update(usd=(tin * pin + (usage.output_tokens or 0) * pout) / 1e6, model=model)


def test_connection():
    m = client().models.retrieve(MODEL)
    return f"OK · {m.id}"


def img_block(path):
    data = Path(path).read_bytes()
    mt = "image/png" if str(path).lower().endswith(".png") else "image/jpeg"
    return {"type": "image", "source": {"type": "base64", "media_type": mt,
                                        "data": base64.standard_b64encode(data).decode()}}


class OrderBrief(BaseModel):
    acceptable: bool = Field(description="False if the order infringes IP (copyrighted/trademarked characters, logos, celebrities) or is not printable/allowed")
    rejection_reason: str = Field(description="Why it was rejected, empty if acceptable")
    subject: str = Field(description="Short name of the object, e.g. 'corgi puppy figurine'")
    image_prompt: str = Field(description="Detailed prompt for the image model describing ONE printable figurine: pose, proportions, colours, materials, plain white background, full body, 3/4 front view, soft even lighting")
    photo_edit_instruction: str = Field(description="If a customer photo is attached: instruction to turn the photo subject into that figurine keeping its identity (markings, colours, features). Empty if no photo.")
    suggested_height_mm: int = Field(description="Sensible print height in mm (40-200)")
    suggested_colors: int = Field(description="1-4 filament colours that best suit it")
    printability_notes: List[str] = Field(description="Risks for FDM printing (thin parts, overhangs) and how the prompt avoids them")


BRIEF_SYSTEM = f"""You are the order-intake specialist for {APP_NAME}, a shop that sells custom FDM 3D-printed figurines
(multi-colour printer, up to 4 filaments, ~250mm build volume).
Turn the customer's order (text and/or photos) into a production brief.
- Screen for IP: reject recognisable copyrighted/trademarked characters, logos and real celebrities. A customer's own pet or a generic style ("Pixar style", "anime style") is fine.
- Design for printing: sturdy compact pose on a base, no thin wires/whiskers/hair strands/floating props, limbs and ears thicker than ~2mm at 80mm height, 3-4 clear colour regions.
- The image prompt must describe one centered figurine, full body, 3/4 front view, plain white background, soft even lighting so a 3D model can be built from it."""


def order_brief(text: str, photos: Optional[List[str]] = None) -> OrderBrief:
    content = [img_block(p) for p in (photos or [])]
    content.append({"type": "text", "text": f"Customer order:\n{text or '(no text, photos only)'}"})
    return parse(OrderBrief, BRIEF_SYSTEM, content)


class QAReport(BaseModel):
    score: int = Field(description="1-10 overall: likeness to the design and print readiness")
    matches_design: bool
    issues: List[str] = Field(description="Concrete defects: missing/merged limbs, melted faces, blobs, holes, thin parts, wrong colours")
    recommendation: str = Field(description="One of: 'print', 'regenerate', 'regenerate with different design'")


def visual_qa(design_png, views_png, gate: dict) -> QAReport:
    content = [
        {"type": "text", "text": "Design the customer approved:"}, img_block(design_png),
        {"type": "text", "text": "Renders of the 3D model as it will be PRINTED (each colour = one solid filament, so flat colours are expected), four sides 90° apart:"},
        img_block(views_png),
        {"type": "text", "text": "Automated print checks: " + json.dumps(gate.get("checks", {}))
         + f"\nSize: {gate.get('size_mm')} mm. Judge whether this is good enough to print and sell."},
    ]
    return parse(QAReport, "You are the quality inspector for a 3D-printed figurine shop. Be strict: customers pay for these.", content)
