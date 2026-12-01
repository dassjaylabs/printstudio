"""Job/order persistence (Postgres in Docker, SQLite natively). Artifacts live on disk under
DATA_DIR/jobs/<job_id>/; the database stores metadata, status and reports."""
import datetime as dt
import json
from sqlalchemy import JSON, DateTime, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from .config import DATABASE_URL


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)        # also the folder name
    kind: Mapped[str] = mapped_column(String(32))                        # order | lithophane | part
    title: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(32), default="new")       # new|designing|building|done|failed|rejected
    order: Mapped[dict] = mapped_column(JSON, default=dict)              # customer text, providers, settings
    brief: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)     # gate + slice + colours + QA
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=lambda: dt.datetime.now(dt.timezone.utc))
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=lambda: dt.datetime.now(dt.timezone.utc),
                                                    onupdate=lambda: dt.datetime.now(dt.timezone.utc))


engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)


def init():
    Base.metadata.create_all(engine)


def _plain(v):
    return json.loads(json.dumps(v, default=str)) if v is not None else None


def create(job_id, kind, title="", order=None):
    with Session(engine) as s:
        s.add(Job(id=job_id, kind=kind, title=title[:300], order=_plain(order or {})))
        s.commit()


def update(job_id, **fields):
    with Session(engine) as s:
        j = s.get(Job, job_id)
        if j is None:
            return
        for k, v in fields.items():
            setattr(j, k, _plain(v) if k in ("order", "brief", "report") else v)
        s.commit()


def get(job_id):
    with Session(engine) as s:
        j = s.get(Job, job_id)
        return _row(j) if j else None


def recent(limit=200):
    with Session(engine) as s:
        return [_row(j) for j in s.scalars(select(Job).order_by(Job.created_at.desc()).limit(limit))]


def _row(j):
    return {c.name: getattr(j, c.name) for c in Job.__table__.columns}
