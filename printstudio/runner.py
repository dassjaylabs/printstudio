"""Task runner service: takes queued tasks from the database and executes them one at a time.

Runs as its own container (`runner` in docker-compose) so builds survive browser closes and UI
restarts, and heavy mesh work never competes with the web app for memory.
    python -m printstudio.runner"""
import logging
import signal
import threading
import time
import traceback

from . import db
from .tasks import HANDLERS, Cancelled, Ctx, PrintCheckFailed

log = logging.getLogger("printstudio.runner")
LEASE_S = 120
MAX_ATTEMPTS = 3          # resumes after crashes; real errors are never retried
_stop = threading.Event()


def _keepalive(task_id, done: threading.Event):
    """Renew the lease while a long call (Tripo wait, GPU worker) blocks the main thread."""
    while not done.wait(30):
        db.heartbeat(task_id, LEASE_S)


HEAVY = {"build", "lithophane", "part"}     # run in a fresh process: frees all memory afterwards


def _child(t, q):
    try:
        HANDLERS[t["type"]](Ctx(t))
        q.put(("done", ""))
    except Cancelled:
        q.put(("cancelled", ""))
    except PrintCheckFailed as e:
        q.put(("check", str(e)))
    except Exception as e:
        q.put(("error", f"{type(e).__name__}: {e}\n{traceback.format_exc()[-3000:]}"))


def _run_isolated(t):
    import multiprocessing as mp
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    p = ctx.Process(target=_child, args=(t, q), daemon=True)
    p.start()
    import queue as _q
    res = None
    while res is None and p.is_alive():
        try:
            res = q.get(timeout=1)
        except _q.Empty:
            pass
    if res is None:                      # child exited; drain a result it may have just sent
        try:
            res = q.get(timeout=2)
        except _q.Empty:
            pass
    p.join()
    if res is not None:
        kind, msg = res
    else:
        kind, msg = "error", f"worker process died (exit code {p.exitcode}; out of memory? raise RUNNER_MEM_LIMIT)"
    if kind == "done":
        return
    if kind == "cancelled":
        raise Cancelled()
    if kind == "check":
        raise PrintCheckFailed(msg)
    raise RuntimeError(msg)


def run_one(t):
    log.info("task %s %s for %s (attempt %s)", t["id"], t["type"], t["job_id"], t["attempts"])
    if t["attempts"] > MAX_ATTEMPTS:
        db.finish(t["id"], "failed", "Gave up after repeated crashes; check the runner logs.")
        return
    done = threading.Event()
    threading.Thread(target=_keepalive, args=(t["id"], done), daemon=True).start()
    try:
        if t["type"] in HEAVY:
            _run_isolated(t)
        else:
            HANDLERS[t["type"]](Ctx(t))
        db.finish(t["id"], "done")
    except Cancelled:
        log.info("task %s cancelled", t["id"])
        db.finish(t["id"], "cancelled")
    except PrintCheckFailed as e:
        db.finish(t["id"], "failed", str(e))
    except Exception as e:
        log.error("task %s failed: %s", t["id"], traceback.format_exc())
        db.finish(t["id"], "failed", f"{type(e).__name__}: {e}")
        if t["type"] in ("build", "designs", "brief"):
            db.update(t["job_id"], status="failed", error=f"{t['type']}: {e}"[:2000])
    finally:
        done.set()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: _stop.set())
    db.init()
    n = db.requeue_stale()
    if n:
        log.info("re-queued %s task(s) interrupted by a restart", n)
    log.info("runner ready")
    last_sweep = time.time()
    while not _stop.is_set():
        t = db.claim(LEASE_S)
        if t:
            run_one(t)
            continue
        if time.time() - last_sweep > 60:
            db.requeue_stale()
            last_sweep = time.time()
        _stop.wait(1.0)
    log.info("runner stopped")


def start_in_thread():
    """Native single-process mode (SQLite): run the queue inside the web app process."""
    th = threading.Thread(target=lambda: (db.requeue_stale(), _loop_forever()), daemon=True, name="runner")
    th.start()
    return th


def _loop_forever():
    while True:
        t = db.claim(LEASE_S)
        if t:
            run_one(t)
        else:
            time.sleep(1.0)


if __name__ == "__main__":
    main()
