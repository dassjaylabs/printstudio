"""Print-readiness gate: turn a raw AI mesh into a watertight, scaled, flat-based STL
and produce a pass/fail report. Nothing goes to the slicer unless this passes."""
import json
import numpy as np
import trimesh
import pymeshlab
from scipy import ndimage


def _largest_components(m: trimesh.Trimesh, keep_ratio=0.02):
    parts = m.split(only_watertight=False)
    if len(parts) <= 1:
        return m, 0
    vols = np.array([abs(p.volume) if p.is_watertight else p.area for p in parts])
    keep = [p for p, v in zip(parts, vols) if v >= keep_ratio * vols.max()]
    return trimesh.util.concatenate(keep), len(parts) - len(keep)


def _meshlab_clean(m: trimesh.Trimesh, target_faces: int):
    ms = pymeshlab.MeshSet()
    ms.add_mesh(pymeshlab.Mesh(m.vertices, m.faces))
    ms.meshing_remove_duplicate_vertices()
    ms.meshing_remove_duplicate_faces()
    ms.meshing_remove_null_faces()
    ms.meshing_repair_non_manifold_edges()
    ms.meshing_repair_non_manifold_vertices()
    ms.meshing_close_holes(maxholesize=2000)
    if ms.current_mesh().face_number() > target_faces:
        ms.meshing_decimation_quadric_edge_collapse(
            targetfacenum=target_faces, preservenormal=True, preservetopology=True, qualitythr=0.5)
    for _ in range(3):   # decimation can re-introduce non-manifold bits
        ms.meshing_repair_non_manifold_edges()
        ms.meshing_repair_non_manifold_vertices()
        try:
            ms.meshing_re_orient_faces_coherently()
            break
        except pymeshlab.PyMeshLabException:
            continue
    cm = ms.current_mesh()
    return trimesh.Trimesh(cm.vertex_matrix(), cm.face_matrix(), process=True)


def _make_watertight(m: trimesh.Trimesh):
    """Leaky AI meshes are rebuilt as a true solid. (Boolean "repair" tools such as manifold3d
    can close a leaky mesh into a thin double-walled SHELL that passes watertight checks but
    prints hollow and fragile, so they are not used here.)"""
    if m.is_watertight and m.volume > 0:
        return m
    return _solidify(m)


def _surface_voxels(m: trimesh.Trimesh, pitch, pad, max_points=1_500_000):
    """Mark every voxel the surface passes through, in memory-bounded batches.
    Batches are formed by triangle AREA (not count): flat caps can be single huge triangles
    that subdivide into millions of points (trimesh's voxelized() needs >8GB on big models)."""
    origin = m.bounds[0] - pad * pitch
    shape = np.ceil(m.extents / pitch).astype(int) + 2 * pad + 1
    grid = np.zeros(shape, dtype=bool)
    edge = pitch / 2
    # subdivide_to_size splits every edge in half each pass, so a face becomes ~4^passes pieces,
    # where passes depends on its LONGEST edge (slivers explode even with tiny area)
    longest = np.linalg.norm(m.vertices[m.faces] - m.vertices[np.roll(m.faces, 1, axis=1)], axis=2).max(1)
    pts_per_face = 4.0 ** np.ceil(np.log2(np.maximum(longest / edge, 1.0)))
    order = np.argsort(pts_per_face)
    csum = np.cumsum(pts_per_face[order])
    cuts = np.searchsorted(csum, np.arange(max_points, csum[-1] + max_points, max_points))
    start = 0
    for end in list(cuts) + [len(order)]:
        end = max(end, start + 1)
        if start >= len(order):
            break
        idx_f = order[start:end]
        start = end
        f = m.faces[idx_f]
        used, inv = np.unique(f, return_inverse=True)          # only this batch's vertices
        v, _ = trimesh.remesh.subdivide_to_size(m.vertices[used], inv.reshape(-1, 3), max_edge=edge, max_iter=40)
        idx = np.clip(np.floor((v - origin) / pitch).astype(int), 0, shape - 1)
        grid[idx[:, 0], idx[:, 1], idx[:, 2]] = True
    return grid, origin


def _solidify(m: trimesh.Trimesh, res=450, seal_voxels=2):
    """Turn a leaky AI surface into a SOLID: voxelize the surface, seal gaps, flood-fill the
    outside, and treat everything not reachable from outside as material.
    If the flood leaks inside (almost no interior found), retry with stronger sealing.
    (A plain voxel .fill() leaks through gaps and yields a hollow ~1mm skin.)"""
    pitch = m.extents.max() / res
    pad = 12
    surf, origin = _surface_voxels(m, pitch, pad=pad)
    solid = None
    for seal in (seal_voxels, 4, 8):
        # thicken the shell so gaps narrower than ~2*seal voxels close, find the outside,
        # then grow the outside back by the same amount (keeps the true surface position)
        thick = ndimage.binary_dilation(surf, iterations=seal)
        outside, _ = ndimage.label(~thick)
        del thick
        border = np.unique(np.concatenate([outside[0].ravel(), outside[-1].ravel(), outside[:, 0].ravel(),
                                           outside[:, -1].ravel(), outside[:, :, 0].ravel(), outside[:, :, -1].ravel()]))
        exterior = np.isin(outside, border[border > 0])
        del outside
        solid = ~ndimage.binary_dilation(exterior, iterations=seal) | surf
        del exterior
        if int(solid.sum()) > 2 * int(surf.sum()):     # found a real inside: done
            break
    del surf
    r = trimesh.voxel.ops.matrix_to_marching_cubes(solid, pitch=pitch)
    r.apply_translation(origin)   # marching cubes is in voxel-index space: map back to the mesh frame
    trimesh.smoothing.filter_taubin(r, iterations=8)
    r.fix_normals()
    return r


def _thin_fraction(m: trimesh.Trimesh, min_wall_mm: float):
    """Fraction of volume belonging to features thinner than min_wall (morphological opening)."""
    pitch = max(min_wall_mm / 4, m.extents.max() / 300)
    surf, _ = _surface_voxels(m, pitch, pad=2)
    outside, _ = ndimage.label(~surf)
    vox = outside != outside[0, 0, 0]   # everything not connected to the corner is material
    del outside, surf
    k = max(1, int(round(min_wall_mm / 2 / pitch)))
    opened = ndimage.binary_dilation(ndimage.binary_erosion(vox, iterations=k), iterations=k)
    thin = vox & ~opened
    return float(thin.sum()) / max(1, vox.sum())


def prepare(raw_path, out_stl, height_mm=100.0, base_cut_pct=1.5, nozzle_mm=0.4,
            target_faces=600_000, up_axis="y"):
    m = trimesh.load(raw_path, force="mesh")
    report = {"input_faces": int(len(m.faces))}

    # Leaky AI meshes are made SOLID first, at full detail: simplifying a leaky mesh tears
    # extra gaps that make the inside impossible to find (-> hollow shell).
    if not m.is_watertight:
        m = _solidify(m)
    m, dropped = _largest_components(m)
    report["floating_parts_removed"] = int(dropped)
    m = _meshlab_clean(m, target_faces)
    m = _make_watertight(m)
    if len(m.faces) > target_faces * 1.2:
        m = _meshlab_clean(m, target_faces)
        if not m.is_watertight:
            m = _make_watertight(m)

    # AI models output Y-up; printers are Z-up.
    if up_axis == "y":
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))

    # scale to requested height (mm)
    m.apply_scale(height_mm / m.extents[2])
    m.apply_translation([-m.bounds[0][0] - m.extents[0] / 2,
                         -m.bounds[0][1] - m.extents[1] / 2, -m.bounds[0][2]])

    # flat base: slice off the bottom few % and cap, so it sits on the bed
    if base_cut_pct > 0:
        z = m.extents[2] * base_cut_pct / 100
        cut = m.slice_plane([0, 0, z], [0, 0, 1], cap=True)
        if cut is not None and cut.is_watertight:
            m = cut
        m.apply_translation([0, 0, -m.bounds[0][2]])
        m.apply_scale(height_mm / m.extents[2])  # hit exact ordered height after cut

    trimesh.repair.fix_normals(m)
    thin = _thin_fraction(m, 2 * nozzle_mm)

    report.update({
        "watertight": bool(m.is_watertight),
        "winding_consistent": bool(m.is_winding_consistent),
        "volume_positive": bool(m.volume > 0),
        "bodies": int(len(m.split(only_watertight=False))),
        "faces": int(len(m.faces)),
        "size_mm": [round(float(x), 1) for x in m.extents],
        "volume_cm3": round(float(m.volume) / 1000, 1),
        "thin_feature_pct": round(100 * thin, 2),
        "min_wall_mm": 2 * nozzle_mm,
    })
    checks = {
        "Enough detail (≥50k triangles from the 3D model)": report["input_faces"] >= 50_000,
        "Watertight / manifold": report["watertight"] and report["winding_consistent"],
        "Positive volume": report["volume_positive"],
        "Single solid body": report["bodies"] == 1,
        f"Thin features < {2*nozzle_mm}mm under 3%": report["thin_feature_pct"] < 3.0,
        "Fits 250x250x250 bed": all(s <= 250 for s in report["size_mm"]),
    }
    report["checks"] = {k: bool(v) for k, v in checks.items()}
    report["passed"] = bool(all(checks.values()))
    m.export(out_stl)
    return report


if __name__ == "__main__":
    import sys
    print(json.dumps(prepare(sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 100), indent=2))
