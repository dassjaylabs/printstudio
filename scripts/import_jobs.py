"""Import job folders from an older install (e.g. ~/3D/jobs) into PrintStudio.
Usage (Docker): put the folders in ./data/import/, then
    docker compose exec app python scripts/import_jobs.py /data/import"""
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

from printstudio import db
from printstudio.config import JOBS_DIR


def main(src):
    db.init()
    n = 0
    for d in sorted(Path(src).iterdir()):
        if not d.is_dir() or db.get(d.name):
            continue
        rd = lambda f: json.loads((d / f).read_text()) if (d / f).exists() else None
        order, brief, report = rd("order.json") or {}, rd("brief.json"), rd("report.json")
        kind = {"pro": "order", "photo": "order", "text": "order", "functional": "part"}.get(order.get("kind", d.name.split("-")[-1]), order.get("kind", "order"))
        title = (brief or {}).get("subject") or order.get("order_text") or order.get("prompt") or order.get("note") or d.name
        shutil.copytree(d, JOBS_DIR / d.name, dirs_exist_ok=True)
        db.create(d.name, kind, str(title), order)
        try:
            created = dt.datetime.strptime(d.name[:15], "%Y%m%d-%H%M%S").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            created = None
        db.update(d.name, brief=brief, report=report,
                  status="done" if report and report.get("slice") else ("failed" if report else "new"),
                  **({"created_at": created} if created else {}))
        n += 1
    print(f"Imported {n} jobs")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/data/import")
