"""A resumed build must poll the existing Tripo task, never submit (= pay) again."""
import shutil

import pytest
from PIL import Image

from printstudio import db, tasks
from printstudio.config import JOBS_DIR


class Stop(Exception):
    pass


def test_resume_does_not_resubmit(job, monkeypatch):
    monkeypatch.setenv("TRIPO_API_KEY", "x")
    d = JOBS_DIR / job
    Image.new("RGB", (64, 64), "white").save(d / "design.png")
    Image.new("RGBA", (64, 64)).save(d / "nobg.png")
    calls = {"submit": 0, "resume": []}
    from printstudio.providers import tripo
    monkeypatch.setattr(tripo, "submit", lambda *a, **k: calls.__setitem__("submit", calls["submit"] + 1) or "T1")
    monkeypatch.setattr(tripo, "resume", lambda tid, out: (calls["resume"].append(tid), (_ for _ in ()).throw(Stop()))[1])
    tid = db.enqueue(job, "build", {"design": str(d / "design.png"), "mesh": "tripo-v3.5"})
    t = db.claim()
    t["checkpoint"] = {"tripo_task_id": "EXISTING"}          # paid on a previous attempt
    with pytest.raises(Stop):
        tasks.run_build(tasks.Ctx(t))
    assert calls["submit"] == 0 and calls["resume"] == ["EXISTING"]

    t["checkpoint"] = {}                                       # fresh build: submit once, checkpoint first
    with pytest.raises(Stop):
        tasks.run_build(tasks.Ctx(t))
    assert calls["submit"] == 1
    assert db.task(tid)["checkpoint"]["tripo_task_id"] == "T1"
    db.finish(tid, "failed")
