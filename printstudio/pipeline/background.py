"""Background removal (CPU, rembg/U^2-Net). Used for palettes and as 3D-model input."""
from PIL import Image

_sess = {}


def remove_background(in_path, out_path):
    from rembg import new_session, remove
    if "s" not in _sess:
        _sess["s"] = new_session("isnet-general-use")
    remove(Image.open(in_path).convert("RGB"), session=_sess["s"]).save(out_path)
    return out_path
