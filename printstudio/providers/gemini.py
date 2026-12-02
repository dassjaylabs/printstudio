"""Google Gemini image models ("Nano Banana") for design images.
Auth, first match wins:
  1. GEMINI_API_KEY                                   -> Gemini Developer API
  2. GOOGLE_APPLICATION_CREDENTIALS (service account) -> Vertex AI
  3. GOOGLE_CLOUD_PROJECT + gcloud ADC (native runs)  -> Vertex AI"""
import base64
import json
import os
from pathlib import Path

MODELS = {"gemini-pro": ("Gemini Nano Banana Pro (best detail)", "gemini-3-pro-image", 0.134),
          "gemini-fast": ("Gemini Nano Banana 2.1 (fast)", "gemini-nano-banana-2.1", 0.039)}   # (label, model, ~USD/image)


def _sa():
    p = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    return p if p and Path(p).exists() else None


def _mode():
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "api_key"
    if _sa() or os.environ.get("GOOGLE_CLOUD_PROJECT"):
        return "vertex"
    return None


def available():
    return (True, "") if _mode() else (False, "set GEMINI_API_KEY or a Vertex service account")


def _client():
    if _mode() == "vertex":
        return _vertex_client()
    from google import genai
    return genai.Client(api_key=os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))


def test_connection():
    c = _client()
    m = c.models.get(model=os.environ.get("GEMINI_IMAGE_MODEL", "gemini-3-pro-image"))
    return f"OK · {_mode()} · {m.name.split('/')[-1]}"


def _vertex_client():
    from google import genai
    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
    project = os.environ.get("GOOGLE_CLOUD_PROJECT")
    if _sa():
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_file(_sa(), scopes=scopes)
        project = project or json.loads(Path(_sa()).read_text())["project_id"]
    else:
        import google.auth
        creds, _ = google.auth.default(scopes=scopes)
        if hasattr(creds, "with_quota_project"):
            creds = creds.with_quota_project(project)   # bill usage to the configured project
    c = genai.Client(vertexai=True, credentials=creds, project=project,
                     location=os.environ.get("GOOGLE_CLOUD_LOCATION", "global"))
    if c._api_client.project != project:   # never bill a different project than configured
        raise RuntimeError(f"Vertex resolved project {c._api_client.project!r}, expected {project!r}")
    return c


def _generate(c, model, text, photo):
    from google.genai import types
    parts = [types.Part.from_text(text=text)]
    if photo:
        mt = "image/png" if photo.lower().endswith(".png") else "image/jpeg"
        parts.append(types.Part.from_bytes(data=Path(photo).read_bytes(), mime_type=mt))
    resp = c.models.generate_content(
        model=model, contents=[types.Content(role="user", parts=parts)],
        config=types.GenerateContentConfig(response_modalities=["IMAGE"],
                                           image_config=types.ImageConfig(aspect_ratio="1:1", image_size="2K")))
    for part in resp.candidates[0].content.parts:
        if part.inline_data and part.inline_data.data:
            return part.inline_data.data
    raise RuntimeError("Gemini returned no image (possibly blocked by its safety filter).")


def design_image(prompt, out_path, photo=None, variation=0, model=None):
    model = model or os.environ.get("GEMINI_IMAGE_MODEL", "gemini-3-pro-image")
    text = prompt + (f"\n(Variation {variation + 1}: vary the pose slightly.)" if variation else "")
    if _mode() == "vertex":
        Path(out_path).write_bytes(_generate(_vertex_client(), model, text, photo))
        return out_path
    from google import genai
    c = genai.Client(api_key=os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    try:
        Path(out_path).write_bytes(_generate(c, model, text, photo))
    except Exception:
        # fall back to the Interactions API image output shape
        inp = [{"type": "text", "text": text}]
        if photo:
            mt = "image/png" if photo.lower().endswith(".png") else "image/jpeg"
            inp.append({"type": "image", "data": base64.b64encode(Path(photo).read_bytes()).decode(), "mime_type": mt})
        it = c.interactions.create(model=model, input=inp,
                                   response_format={"type": "image", "aspect_ratio": "1:1", "image_size": "2K"})
        Path(out_path).write_bytes(base64.b64decode(it.output_image.data))
    return out_path
