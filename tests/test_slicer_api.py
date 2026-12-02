import shutil

import pytest
import trimesh
from fastapi.testclient import TestClient

from printstudio.pipeline import slicer


@pytest.mark.skipif(not (shutil.which(slicer.PRUSA_SLICER) or __import__("os").path.exists(slicer.PRUSA_SLICER)),
                    reason="PrusaSlicer not installed")
def test_slice_cube(tmp_path):
    trimesh.creation.box((20, 20, 20)).export(tmp_path / "c.stl")
    r = slicer.slice_stl(tmp_path / "c.stl", tmp_path / "c.gcode", "fdm_detail_pla", supports=False, export_3mf=False)
    assert r["print_time"] != "?" and float(r["filament_g"]) > 1


def test_api_auth_and_order_flow():
    from printstudio.api import app
    c = TestClient(app)
    assert c.get("/healthz").json()["ok"]
    assert c.get("/api/orders").status_code == 401
    h = {"Authorization": "Bearer test-token"}
    r = c.post("/api/orders", headers=h, data={"text": "a fox", "preset": "local", "customer_name": "Bo"})
    assert r.status_code == 201, r.text
    oid = r.json()["id"]
    o = c.get(f"/api/orders/{oid}", headers=h).json()
    assert o["customer_name"] == "Bo" and o["tasks"][0]["type"] == "brief"
    assert c.patch(f"/api/orders/{oid}", headers=h, json={"status": "shipped"}).json()["status"] == "shipped"
    assert c.patch(f"/api/orders/{oid}", headers=h, json={"status": "bogus"}).status_code == 400
    assert c.post("/api/orders", headers=h, data={"text": "x", "brief": "claude"}).status_code == 409   # no key
    assert c.get(f"/api/orders/{oid}/files/..%2F..%2Fetc%2Fpasswd", headers=h).status_code == 404
