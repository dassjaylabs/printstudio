"""4-colour printing (Anycubic Kobra X / ACE Gen2, Bambu AMS, Prusa MMU…).
Takes the print-ready STL, projects the photo colours onto it, reduces them to N filament
colours, cleans speckles, and writes a 3MF with per-triangle colour painting that
OrcaSlicer-family slicers (Anycubic SlicerNext, Bambu Studio, OrcaSlicer) and PrusaSlicer read."""
import os
import zipfile
import numpy as np
import trimesh
from scipy.cluster.vq import kmeans2

from .colorize import colorize


def _paint_code(state: int) -> str:
    """TriangleSelector serialisation for a whole (unsplit) triangle painted with extruder `state` (1-based)."""
    if state < 3:
        return format(state << 2, "X")          # 1 -> "4", 2 -> "8"
    return format(state - 3, "X") + "C"          # 3 -> "0C", 4 -> "1C", 5 -> "2C"…


def _smooth_labels(m, labels, iters=3):
    adj = m.face_adjacency
    k = labels.max() + 1
    for _ in range(iters):
        votes = np.zeros((len(labels), k))
        np.add.at(votes, (np.arange(len(labels)), labels), 2)          # self weight
        np.add.at(votes, (adj[:, 0], labels[adj[:, 1]]), 1)
        np.add.at(votes, (adj[:, 1], labels[adj[:, 0]]), 1)
        labels = votes.argmax(1)
    return labels


def _lab(rgb):
    """sRGB (0-255) -> CIE Lab, vectorised."""
    c = np.asarray(rgb, float) / 255.0
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    xyz = c @ np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]]).T
    xyz /= np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[:, 1] - 16, 500 * (f[:, 0] - f[:, 1]), 200 * (f[:, 1] - f[:, 2])], 1)


W_L = 0.45   # weight of lightness vs hue/chroma: shading shouldn't count as a new filament


def _wlab(lab):
    return lab * np.array([W_L, 1.0, 1.0])


def _design_pixels(nobg_path, erode=6):
    """Foreground pixels of the design cut-out, with the edge (background-removal halo) eroded away."""
    from PIL import Image
    from scipy.ndimage import binary_erosion
    im = np.asarray(Image.open(nobg_path).convert("RGBA").resize((384, 384)))
    if (im[..., 3] > 200).mean() > 0.97:
        raise ValueError(f"{nobg_path} has no transparent background; pass the background-removed cut-out")
    mask = binary_erosion(im[..., 3] > 200, iterations=erode)
    return im[..., :3][mask].reshape(-1, 3).astype(float)


def _design_palette(nobg_path, n, seed=0, merge_dist=22.0):
    """Crisp filament palette from the approved design image: over-cluster, merge shading
    variants (lightness down-weighted), keep the n biggest distinct colours."""
    px = _design_pixels(nobg_path)
    wl = _wlab(_lab(px))
    cen, lbl = kmeans2(wl, 10, minit="++", seed=seed)
    cnt = np.bincount(lbl, minlength=len(cen)).astype(float)
    cen, cnt = cen[cnt > 0], cnt[cnt > 0]
    while len(cen) > n:
        d = np.linalg.norm(cen[:, None] - cen[None], axis=-1) + np.eye(len(cen)) * 1e9
        i, j = np.unravel_index(d.argmin(), d.shape)
        if d[i, j] > merge_dist and len(cen) <= n:
            break
        if d[i, j] > merge_dist:   # all distinct: drop the smallest instead
            k = cnt.argmin(); cen, cnt = np.delete(cen, k, 0), np.delete(cnt, k); continue
        cen[i] = (cen[i] * cnt[i] + cen[j] * cnt[j]) / (cnt[i] + cnt[j]); cnt[i] += cnt[j]
        cen, cnt = np.delete(cen, j, 0), np.delete(cnt, j)
    lab_all = _wlab(_lab(px))
    pl = np.argmin(((lab_all[:, None] - cen[None]) ** 2).sum(-1), 1)
    # filament colour = median design pixel of that class (true colour, not a shading average)
    rgb = np.array([np.median(px[pl == k], 0) if (pl == k).any() else px.mean(0) for k in range(len(cen))])
    return rgb, cen


def _front_projection(v_yup, nobg_path):
    """Orthographic alignment of the design image with the mesh (silhouette IoU) and a
    z-buffer visibility test. Returns pixel coords, visible mask, and image RGBA."""
    from PIL import Image
    from .colorize import _sil
    img = np.asarray(Image.open(nobg_path).convert("RGBA"))
    a = img[..., 3] > 128
    ys, xs = np.where(a)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    H, W = y1 - y0 + 1, x1 - x0 + 1
    msmall = np.asarray(Image.fromarray(a[y0:y1 + 1, x0:x1 + 1]).resize((128, 128))) > 0
    v = v_yup
    best = None
    for ax in (0, 2):
        for flip in (1, -1):
            h = v[:, 2 - ax] * flip
            u = (h - h.min()) / np.ptp(h)
            w = 1 - (v[:, 1] - v[:, 1].min()) / np.ptp(v[:, 1])
            iou = (_sil(np.column_stack([u, w])) & msmall).sum() / max(1, (_sil(np.column_stack([u, w])) | msmall).sum())
            sc = iou - abs(np.log((np.ptp(h) / np.ptp(v[:, 1])) / (W / H)))
            if best is None or sc > best[0]:
                best = (sc, u, w, ax)
    _, u, w, ax = best
    px = (x0 + u * (W - 1)).astype(int); py = (y0 + w * (H - 1)).astype(int)
    G = 160
    gi = np.clip((u * (G - 1)).astype(int), 0, G - 1); gj = np.clip((w * (G - 1)).astype(int), 0, G - 1)
    cell = gj * G + gi
    vis = {}
    for side in (1, -1):
        depth = v[:, ax] * side
        zmax = np.full(G * G, -np.inf)
        np.maximum.at(zmax, cell, depth)
        vis[side] = (depth >= zmax[cell] - 0.015 * np.ptp(depth)) & a[py, px]
    return px, py, vis, img


def _remove_islands(m, labels, min_area):
    """Merge small same-colour patches into their surroundings: each costs filament swaps."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    adj = m.face_adjacency
    for _ in range(3):
        same = labels[adj[:, 0]] == labels[adj[:, 1]]
        a = adj[same]
        g = coo_matrix((np.ones(len(a)), (a[:, 0], a[:, 1])), shape=(len(labels),) * 2)
        ncomp, comp = connected_components(g, directed=False)
        carea = np.bincount(comp, weights=m.area_faces, minlength=ncomp)
        small = carea[comp] < min_area
        if not small.any():
            break
        # borrow the label of the neighbour across each boundary edge (majority by repetition)
        cross = adj[~same]
        newl = labels.copy()
        for f0, f1 in ((cross[:, 0], cross[:, 1]), (cross[:, 1], cross[:, 0])):
            pick = small[f0] & ~small[f1]
            newl[f0[pick]] = labels[f1[pick]]
        # propagate across each small component
        for c in np.unique(comp[small]):
            idx = np.where(comp == c)[0]
            vals = newl[idx][newl[idx] != labels[idx[0]]]
            if len(vals):
                labels[idx] = np.bincount(vals).argmax()
    return labels


def make_multicolor(stl_path, nobg_path, out_3mf, n_colors=4, preview_glb=None, seed=0,
                    min_color_dist=60.0, smooth=12, textured_glb=None, palette_from_design=True,
                    min_island_mm2=8.0, color_transfer="direct"):
    m = trimesh.load(stl_path, force="mesh")
    # colorize() works in the AI's Y-up frame: rotate a copy back to Y-up to sample colours
    yup = m.copy()
    yup.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    if textured_glb and os.path.exists(textured_glb):
        # sample the AI texture: align both meshes by bounding box (same AI frame, different scale)
        from scipy.spatial import cKDTree
        tex = trimesh.load(str(textured_glb), force="mesh")
        tcol = tex.visual.to_color().vertex_colors[:, :3].astype(float)
        norm = lambda v: (v - v.min(0)) / np.ptp(v[:, 1])
        _, idx = cKDTree(norm(tex.vertices)).query(norm(yup.vertices))
        vc = tcol[idx]
    else:
        tmp = str(out_3mf) + ".tmp.glb"
        colorize(yup, nobg_path, tmp)
        vc = trimesh.load(tmp, force="mesh").visual.vertex_colors[:, :3].astype(float)
        os.unlink(tmp)
    fc = vc[m.faces].mean(1)

    if palette_from_design and nobg_path and os.path.exists(str(nobg_path)):
        # 1) crisp palette from the design; 2) design pixels label the faces the camera saw;
        # 3) learn what each filament colour looks like in the (muddy) AI texture from those
        #    faces; 4) label hidden faces by that texture-domain model; 5) smooth + de-speckle.
        drgb, dcen = _design_palette(nobg_path, n_colors, seed)
        k = len(dcen)
        # Colour transfer: quantile-match each Lab channel of the (muddy) texture to the
        # crisp design's distribution, then snap every vertex to the nearest filament colour.
        dpx = _lab(_design_pixels(nobg_path))
        tl = _lab(vc)
        q = np.linspace(0, 1, 201)
        matched = np.empty_like(tl)
        for c in range(3):
            tq = np.quantile(tl[:, c], q); dq = np.quantile(dpx[:, c], q)
            matched[:, c] = np.interp(tl[:, c], tq, dq)
        lab_q = np.argmin(((_wlab(matched)[:, None] - dcen[None]) ** 2).sum(-1), 1)   # muddy textures
        lab_d = np.argmin(((_wlab(tl)[:, None] - dcen[None]) ** 2).sum(-1), 1)        # clean textures
        if color_transfer == "auto":
            # pick the mapping whose colour shares best match the design's own shares
            dshare = np.bincount(np.argmin(((_wlab(dpx)[:, None] - dcen[None]) ** 2).sum(-1), 1), minlength=k) / len(dpx)
            share = lambda l: np.bincount(l, minlength=k) / len(l)
            vlabel = lab_d if np.abs(share(lab_d) - dshare).sum() <= np.abs(share(lab_q) - dshare).sum() else lab_q
        else:
            vlabel = lab_q if color_transfer == "quantile" else lab_d
        labels = np.array([np.bincount(r, minlength=k).argmax() for r in vlabel[m.faces]])
        labels = _smooth_labels(m, labels, iters=smooth)
        labels = _remove_islands(m, labels, min_island_mm2)
        used = np.unique(labels)
        remap0 = np.full(k, -1); remap0[used] = np.arange(len(used))
        labels, centers, n_colors = remap0[labels], drgb[used], len(used)
        area = np.bincount(labels, weights=m.area_faces, minlength=n_colors)
        order = np.argsort(-area)
        remap = np.empty_like(order); remap[order] = np.arange(n_colors)
        labels, centers = remap[labels], centers[order]
        palette = ["#%02X%02X%02X" % tuple(np.clip(c, 0, 255).astype(int)) for c in centers]
        share = (area[order] / area.sum() * 100).round(1).tolist()
        _write_3mf(m, labels + 1, out_3mf, palette)
        if preview_glb:
            p = m.copy()
            p.visual = trimesh.visual.ColorVisuals(p, face_colors=np.column_stack(
                [np.clip(centers[labels], 0, 255), np.full(len(labels), 255)]).astype(np.uint8))
            p.export(preview_glb)
        return {"palette": palette, "area_pct": share}

    rng = np.random.default_rng(seed)
    sample = fc[rng.choice(len(fc), min(40000, len(fc)), replace=False)]
    centers, _ = kmeans2(sample, n_colors, minit="++", seed=seed)
    labels = np.argmin(((fc[:, None, :] - centers[None]) ** 2).sum(-1), 1)
    # merge clusters that are too similar to be worth a filament swap (RGB distance)
    merged = True
    while merged and len(centers) > 1:
        merged = False
        d = np.linalg.norm(centers[:, None] - centers[None], axis=-1) + np.eye(len(centers)) * 1e9
        i, j = np.unravel_index(d.argmin(), d.shape)
        if d[i, j] < min_color_dist:
            wi, wj = (labels == i).sum(), (labels == j).sum()
            centers[i] = (centers[i] * wi + centers[j] * wj) / max(1, wi + wj)
            labels[labels == j] = i
            labels[labels > j] -= 1
            centers = np.delete(centers, j, 0)
            merged = True
    n_colors = len(centers)
    labels = _smooth_labels(m, labels, iters=smooth)
    # order slots by area (slot 1 = dominant colour = base filament)
    area = np.bincount(labels, weights=m.area_faces, minlength=n_colors)
    order = np.argsort(-area)
    remap = np.empty_like(order); remap[order] = np.arange(n_colors)
    labels = remap[labels]
    centers = centers[order]
    palette = ["#%02X%02X%02X" % tuple(np.clip(c, 0, 255).astype(int)) for c in centers]
    share = (area[order] / area.sum() * 100).round(1).tolist()

    _write_3mf(m, labels + 1, out_3mf, palette)
    if preview_glb:
        p = m.copy()
        p.visual = trimesh.visual.ColorVisuals(p, face_colors=np.column_stack(
            [np.clip(centers[labels], 0, 255), np.full(len(labels), 255)]).astype(np.uint8))
        p.export(preview_glb)
    return {"palette": palette, "area_pct": share}


def _write_3mf(m, states, path, palette):
    v = "".join(f'<vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}"/>' for x, y, z in m.vertices)
    codes = [_paint_code(int(s)) for s in states]
    t = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}" paint_color="{p}" slic3rpe:mmu_segmentation="{p}"/>'
                for (a, b, c), p in zip(m.faces, codes))
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n'
             '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
             'xmlns:slic3rpe="http://schemas.slic3r.org/3mf/2017/06">'
             '<metadata name="Application">PrintStudio</metadata>'
             '<metadata name="slic3rpe:Version3mf">1</metadata>'
             f'<metadata name="Description">Filament slots: {", ".join(palette)}</metadata>'
             f'<resources><object id="1" type="model"><mesh><vertices>{v}</vertices><triangles>{t}</triangles></mesh></object></resources>'
             '<build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 130 130 0"/></build></model>')
    ct = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", model)
