import datetime as dt

from printstudio import db


def test_enqueue_claim_finish(job):
    tid = db.enqueue(job, "brief", {"text": "x"})
    t = db.claim()
    assert t["id"] == tid and t["status"] == "running" and t["attempts"] == 1
    assert db.claim() is None                       # nothing else queued
    assert db.heartbeat(tid, note="working") == "running"
    db.finish(tid, "done")
    assert db.task(tid)["status"] == "done"


def test_cancel_is_seen_by_heartbeat(job):
    tid = db.enqueue(job, "build", {})
    db.claim()
    db.cancel(tid)
    assert db.heartbeat(tid, note="x") == "cancelled"
    db.finish(tid, "done")                          # a late finish must not un-cancel
    assert db.task(tid)["status"] == "cancelled"


def test_stale_running_task_is_requeued(job):
    tid = db.enqueue(job, "build", {})
    db.claim()
    with db.session() as s:
        t = s.get(db.Task, tid)
        t.lease_until = db.now() - dt.timedelta(minutes=5)
        s.commit()
    assert db.requeue_stale() >= 1
    assert db.task(tid)["status"] == "queued"
    db.cancel(tid)


def test_order_fields_and_costs(job):
    db.update(job, customer_name="Ana", channel="Etsy", price=45.0, status="printing")
    db.add_cost(job, "3d", "tripo", 1.2, "task x")
    j = db.get(job)
    assert j["customer_name"] == "Ana" and j["status"] == "printing" and j["costs"][0]["usd"] == 1.2
    assert any(r["id"] == job for r in db.recent(query="Ana"))
