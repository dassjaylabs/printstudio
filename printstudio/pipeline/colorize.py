"""Colour PREVIEW: project the cut-out photo onto the mesh (front-accurate, back approximated).
Real texture generation (Hunyuan Paint) needs CUDA; this is a Mac-friendly stand-in for previews
and a starting point for multi-colour printing later."""
import numpy as np
import trimesh
from PIL import Image


def _sil(uv, size=128):
    g = np.zeros((size, size), bool)
    ij = np.clip((uv * (size - 1)).astype(int), 0, size - 1)
    g[ij[:, 1], ij[:, 0]] = True
    return g


def colorize(mesh_path, nobg_path, out_glb):
    m = mesh_path.copy() if isinstance(mesh_path, trimesh.Trimesh) else trimesh.load(mesh_path, force="mesh")
    img = np.asarray(Image.open(nobg_path).convert("RGBA"))
    a = img[..., 3] > 128
    ys, xs = np.where(a)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    mask = a[y0:y1 + 1, x0:x1 + 1]
    H, W = mask.shape
    from PIL import Image as I
    msmall = np.asarray(I.fromarray(mask).resize((128, 128))) > 0

    v = m.vertices
    best = None
    for ax in (0, 2):                     # view along X or Z (Y is up)
        for flip in (1, -1):
            h = v[:, 2 - ax] * flip       # horizontal axis
            u = (h - h.min()) / np.ptp(h)
            w = 1 - (v[:, 1] - v[:, 1].min()) / np.ptp(v[:, 1])
            s = _sil(np.column_stack([u, w]))
            iou = (s & msmall).sum() / max(1, (s | msmall).sum())
            aspect_pen = abs(np.log((np.ptp(h) / np.ptp(v[:, 1])) / (W / H)))
            score = iou - aspect_pen
            if best is None or score > best[0]:
                best = (score, u, w, ax, flip)
    _, u, w, ax, flip = best
    px = (x0 + u * (W - 1)).astype(int)
    py = (y0 + w * (H - 1)).astype(int)
    cols = img[py, px].copy()
    # only surfaces facing the camera take photo colour; the rest borrow from nearest front vertex
    n = m.vertex_normals[:, ax] * flip
    depth = v[:, ax] * flip
    front_axis_sign = 1 if np.mean(n[depth > np.median(depth)] > 0) > 0.5 else -1
    facing = n * front_axis_sign > -0.1
    bad = ~a[py, px] | ~facing
    if bad.any():
        from scipy.spatial import cKDTree
        good = ~bad
        _, idx = cKDTree(v[good]).query(v[bad])
        cols[bad] = cols[good][idx]
    cols[:, 3] = 255
    m.visual = trimesh.visual.ColorVisuals(m, vertex_colors=cols)
    m.export(out_glb)
    return out_glb, float(best[0]), int(ax), int(flip)
