"""Headless 4-view turntable renders (for QA and previews)."""


def _face_colors(m):
    import numpy as np
    try:
        if m.visual.kind == "face":
            return m.visual.face_colors[:, :3] / 255
        vis = m.visual if m.visual.kind == "vertex" else m.visual.to_color()
        return (np.asarray(vis.vertex_colors)[:, :3] / 255)[m.faces].mean(1)
    except Exception:
        return np.full((len(m.faces), 3), 0.75)


def render_views(mesh_path, out_png, color_source=None, up="y"):
    """4-view turntable render (matplotlib, headless). up='y' for AI/GLB frames, 'z' for print frames."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import trimesh
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    m = trimesh.load(str(color_source or mesh_path), force="mesh")
    col = _face_colors(m)
    if len(m.faces) > 80000:   # decimate for speed, carrying colours over by nearest face centre
        from scipy.spatial import cKDTree
        m2 = m.simplify_quadric_decimation(face_count=80000)
        _, idx = cKDTree(m.triangles_center).query(m2.triangles_center)
        col, m = col[idx], m2
    L = np.array([0.3, 0.5, 0.8]); L /= np.linalg.norm(L)
    v = m.vertices[:, [0, 2, 1]] if up == "y" else m.vertices
    fn = m.face_normals[:, [0, 2, 1]] if up == "y" else m.face_normals
    sh = np.clip(np.abs(fn @ L), 0.45, 1)[:, None]
    fig = plt.figure(figsize=(16, 4.5))
    for i, az in enumerate([-90, 0, 90, 180]):
        a = fig.add_subplot(1, 4, i + 1, projection="3d")
        a.add_collection3d(Poly3DCollection(v[m.faces], facecolors=np.clip(col * sh * 1.15, 0, 1), linewidths=0))
        a.auto_scale_xyz(*[(v[:, k].min(), v[:, k].min() + np.ptp(v, axis=0).max()) for k in range(3)])
        a.view_init(8, az); a.axis("off")
        a.set_title(f"{[0, 90, 180, 270][i]}°")
    plt.tight_layout(); plt.savefig(out_png, dpi=110); plt.close(fig)
    return out_png
