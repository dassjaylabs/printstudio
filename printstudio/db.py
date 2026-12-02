"""Persistence. Postgres in Docker (supported), SQLite for quick native runs.

Tables
  jobs      one row per customer order / lithophane / part (metadata, status, reports, costs)
  tasks     durable work queue processed by the runner service (survives browser closes/restarts)
  settings  app settings, e.g. default provider per pipeline step and presets

Schema changes go through Alembic migrations (printstudio/migrations); never edit tables by hand."""
import datetime as dt
import json
from contextlib import contextmanager

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text, create_engine, select, text, update as sa_update
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from .config import DATABASE_URL

now = lambda: dt.datetime.now(dt.timezone.utc)

# Order lifecycle (shown in the UI, editable by the operator for the last stages)
STATUSES = ["new", "designing", "awaiting_choice", "building", "ready", "printing", "shipped",
            "delivered", "failed", "rejected", "cancelled"]


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)        # also the folder name
    kind: Mapped[str] = mapped_column(String(32))                        # order | lithophane | part
    title: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(32), default="new")
    order: Mapped[dict] = mapped_column(JSON, default=dict)              # customer text, settings
    brief: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)     # gate + slice + colours + QA
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
    # --- v2: order management
    customer_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    customer_email: Mapped[str] = mapped_column(String(200), default="", server_default="")
    channel: Mapped[str] = mapped_column(String(40), default="", server_default="")        # etsy, website, walk-in…
    external_id: Mapped[str] = mapped_column(String(100), default="", server_default="")   # e.g. Etsy order number
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    providers: Mapped[dict] = mapped_column(JSON, default=dict)          # resolved provider per step
    costs: Mapped[list] = mapped_column(JSON, default=list)              # [{step, provider, usd, detail}]
    designs: Mapped[list] = mapped_column(JSON, default=list)            # design file paths
    chosen_design: Mapped[str] = mapped_column(String(300), default="", server_default="")


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(64), ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(32))                        # brief | designs | build | lithophane | part
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued|running|done|failed|cancelled
    stage: Mapped[int] = mapped_column(Integer, default=-1)
    note: Mapped[str] = mapped_column(Text, default="")
    progress: Mapped[dict] = mapped_column(JSON, default=dict)           # artifacts shown live, stage timings
    checkpoint: Mapped[dict] = mapped_column(JSON, default=dict)         # paid external task ids (never resubmit)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    lease_until: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)


engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)
IS_SQLITE = DATABASE_URL.startswith("sqlite")


def init():
    """Bring the schema up to date with Alembic (safe to run on every start)."""
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    cfg.set_main_option("sqlalchemy.url", DATABASE_URL.replace("%", "%%"))
    with engine.connect() as c:
        has_jobs = engine.dialect.has_table(c, "jobs")
        has_ver = engine.dialect.has_table(c, "alembic_version")
    if has_jobs and not has_ver:          # install from before migrations existed: mark baseline
        command.stamp(cfg, "0001")
    command.upgrade(cfg, "head")


@contextmanager
def session():
    with Session(engine, expire_on_commit=False) as s:
        yield s


def _plain(v):
    return json.loads(json.dumps(v, default=str)) if v is not None else None


JSON_FIELDS = {"order", "brief", "report", "providers", "costs", "designs", "params", "progress", "checkpoint", "value"}


def row(obj):
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns} if obj is not None else None


# ---------------------------------------------------------------- jobs

def create(job_id, kind, title="", order=None, **fields):
    with session() as s:
        s.add(Job(id=job_id, kind=kind, title=(title or "")[:300], order=_plain(order or {}),
                  **{k: (_plain(v) if k in JSON_FIELDS else v) for k, v in fields.items()}))
        s.commit()


def update(job_id, **fields):
    with session() as s:
        j = s.get(Job, job_id)
        if j is None:
            return
        for k, v in fields.items():
            setattr(j, k, _plain(v) if k in JSON_FIELDS else v)
        s.commit()


def add_cost(job_id, step, provider, usd, detail=""):
    with session() as s:
        j = s.get(Job, job_id)
        if j is not None:
            j.costs = list(j.costs or []) + [{"step": step, "provider": provider, "usd": round(float(usd), 4),
                                              "detail": detail, "at": now().isoformat()}]
            s.commit()


def get(job_id):
    with session() as s:
        return row(s.get(Job, job_id))


def recent(limit=300, status=None, query=None, kind=None):
    with session() as s:
        q = select(Job).order_by(Job.created_at.desc()).limit(limit)
        if status:
            q = q.where(Job.status == status)
        if kind:
            q = q.where(Job.kind == kind)
        if query:
            like = f"%{query}%"
            q = q.where(Job.title.ilike(like) | Job.customer_name.ilike(like)
                        | Job.external_id.ilike(like) | Job.id.ilike(like))
        return [row(j) for j in s.scalars(q)]


def delete(job_id):
    with session() as s:
        j = s.get(Job, job_id)
        if j:
            for t in s.scalars(select(Task).where(Task.job_id == job_id)):
                s.delete(t)
            s.delete(j)
            s.commit()


# ---------------------------------------------------------------- tasks (queue)

def enqueue(job_id, type_, params=None):
    with session() as s:
        t = Task(job_id=job_id, type=type_, params=_plain(params or {}), status="queued")
        s.add(t)
        s.commit()
        return t.id


def task(task_id):
    with session() as s:
        return row(s.get(Task, task_id))


def tasks_for(job_id):
    with session() as s:
        return [row(t) for t in s.scalars(select(Task).where(Task.job_id == job_id).order_by(Task.id))]


def latest_task(job_id, type_=None):
    with session() as s:
        q = select(Task).where(Task.job_id == job_id)
        if type_:
            q = q.where(Task.type == type_)
        return row(s.scalars(q.order_by(Task.id.desc()).limit(1)).first())


def active_tasks():
    with session() as s:
        return [row(t) for t in s.scalars(select(Task).where(Task.status.in_(["queued", "running"])).order_by(Task.id))]


def claim(lease_s=120):
    """Atomically take the oldest queued task (Postgres: FOR UPDATE SKIP LOCKED)."""
    with session() as s:
        q = select(Task).where(Task.status == "queued").order_by(Task.id).limit(1)
        if not IS_SQLITE:
            q = q.with_for_update(skip_locked=True)
        t = s.scalars(q).first()
        if t is None:
            return None
        t.status, t.attempts = "running", t.attempts + 1
        t.started_at = t.started_at or now()
        t.lease_until = now() + dt.timedelta(seconds=lease_s)
        s.commit()
        return row(t)


def heartbeat(task_id, lease_s=120, **fields):
    """Extend the lease and save progress. Returns the task status so the runner sees cancels."""
    with session() as s:
        t = s.get(Task, task_id)
        if t is None:
            return None
        if t.status == "running":
            t.lease_until = now() + dt.timedelta(seconds=lease_s)
        for k, v in fields.items():
            setattr(t, k, _plain(v) if k in JSON_FIELDS else v)
        s.commit()
        return t.status


def finish(task_id, status, error=""):
    with session() as s:
        t = s.get(Task, task_id)
        if t and t.status != "cancelled":
            t.status, t.error = status, (error or "")[-4000:]
        if t:
            t.finished_at, t.lease_until = now(), None
            s.commit()


def cancel(task_id):
    with session() as s:
        t = s.get(Task, task_id)
        if t and t.status in ("queued", "running"):
            t.status, t.finished_at = "cancelled", now()
            s.commit()


def requeue_stale():
    """Running tasks whose runner died (lease expired) go back to the queue. Resuming is safe:
    paid external jobs are recorded in task.checkpoint and polled, never resubmitted."""
    with session() as s:
        r = s.execute(sa_update(Task).where(Task.status == "running", Task.lease_until < now())
                      .values(status="queued", note="Resuming after a restart…"))
        s.commit()
        return r.rowcount


# ---------------------------------------------------------------- settings

def get_setting(key, default=None):
    with session() as s:
        st = s.get(Setting, key)
        return st.value if st else default


def set_setting(key, value):
    with session() as s:
        st = s.get(Setting, key)
        if st:
            st.value = _plain(value)
        else:
            s.add(Setting(key=key, value=_plain(value)))
        s.commit()


def ping():
    with engine.connect() as c:
        c.execute(text("select 1"))
    return True
