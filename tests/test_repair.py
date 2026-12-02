"""The print gate must turn leaky AI meshes into SOLID bodies (regression: hollow 1mm shells)."""
import numpy as np
import trimesh

from printstudio.pipeline import repair


def _leaky_sphere(holes=40, seed=0):
    m = trimesh.creation.icosphere(subdivisions=5, radius=1.0)
    rng = np.random.default_rng(seed)
    keep = np.ones(len(m.faces), bool)
    keep[rng.choice(len(m.faces), holes, replace=False)] = False   # small gaps, like AI meshes
    return trimesh.Trimesh(m.vertices, m.faces[keep], process=False)


def test_leaky_mesh_becomes_solid(tmp_path):
    src = tmp_path / "leaky.glb"
    _leaky_sphere().export(src)
    rep = repair.prepare(src, tmp_path / "out.stl", height_mm=50, up_axis="z", base_cut_pct=0)
    m = trimesh.load(tmp_path / "out.stl")
    assert m.is_watertight and len(m.split()) == 1
    expected = 4 / 3 * np.pi * 25 ** 3                  # solid sphere, 50 mm tall
    assert m.volume > 0.85 * expected, f"hollow shell? {m.volume:.0f} vs {expected:.0f} mm3"
    assert rep["checks"]["Watertight / manifold"]


def test_watertight_input_kept(tmp_path):
    src = tmp_path / "box.stl"
    trimesh.creation.box((10, 20, 30)).export(src)
    repair.prepare(src, tmp_path / "out.stl", height_mm=60, up_axis="z", base_cut_pct=0)
    m = trimesh.load(tmp_path / "out.stl")
    assert abs(m.extents[2] - 60) < 0.01
    assert abs(m.volume - 20 * 40 * 60) / (20 * 40 * 60) < 0.01


def test_low_detail_model_is_flagged(tmp_path):
    src = tmp_path / "low.stl"
    trimesh.creation.icosphere(subdivisions=2).export(src)    # 320 faces, like a low-poly model
    rep = repair.prepare(src, tmp_path / "out.stl", height_mm=40, up_axis="z")
    assert rep["checks"]["Enough detail (≥50k triangles from the 3D model)"] is False
    assert rep["passed"] is False
