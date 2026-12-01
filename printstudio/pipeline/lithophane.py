"""Photo -> lithophane (backlit photo panel). Deterministic, no AI, very high quality.
Dark pixels = thick plastic, light pixels = thin. Print in white PLA, vertical, 0.12mm layers."""
import numpy as np
import trimesh
from PIL import Image, ImageOps


def make_lithophane(img_path, out_stl, width_mm=100.0, min_t=0.8, max_t=3.2,
                    px_per_mm=5, border_mm=3.0, border_t=4.0):
    img = ImageOps.exif_transpose(Image.open(img_path)).convert("L")
    img = ImageOps.autocontrast(img, cutoff=1)
    w = int(width_mm * px_per_mm)
    h = int(img.height * w / img.width)
    g = np.asarray(img.resize((w, h), Image.LANCZOS), dtype=np.float32) / 255.0
    t = max_t - g * (max_t - min_t)                    # thickness map
    b = int(border_mm * px_per_mm)
    t = np.pad(t, b, constant_values=border_t)        # stiff frame
    t = np.flipud(t)
    H, W = t.shape
    s = 1.0 / px_per_mm
    xs, ys = np.meshgrid(np.arange(W) * s, np.arange(H) * s)
    top = np.column_stack([xs.ravel(), ys.ravel(), t.ravel()])
    bot = np.column_stack([xs.ravel(), ys.ravel(), np.zeros(W * H)])
    verts = np.vstack([top, bot])
    idx = np.arange(W * H).reshape(H, W)
    a, b_, c, d = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel(), idx[1:, :-1].ravel(), idx[1:, 1:].ravel()
    n = W * H
    faces = [np.column_stack([a, b_, d]), np.column_stack([a, d, c]),               # top
             np.column_stack([a + n, d + n, b_ + n]), np.column_stack([a + n, c + n, d + n])]  # bottom
    def side(edge):  # wall strip between top and bottom along an edge path
        e0, e1 = edge[:-1], edge[1:]
        return [np.column_stack([e0, e0 + n, e1]), np.column_stack([e1, e0 + n, e1 + n])]
    faces += side(idx[0, ::-1]) + side(idx[-1, :]) + side(idx[:, 0]) + side(idx[::-1, -1])
    m = trimesh.Trimesh(verts, np.vstack(faces), process=True)
    trimesh.repair.fix_normals(m)
    # stand it upright so layers run across the image (best quality)
    m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
    m.apply_translation(-m.bounds[0])
    m.export(out_stl)
    return {"watertight": bool(m.is_watertight), "size_mm": [round(float(x), 1) for x in m.extents],
            "passed": bool(m.is_watertight), "checks": {"Watertight / manifold": bool(m.is_watertight)}}
