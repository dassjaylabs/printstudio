import os
import tempfile

# isolated data dir + SQLite before anything imports printstudio
_tmp = tempfile.mkdtemp(prefix="printstudio-test-")
os.environ["DATA_DIR"] = _tmp
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
for k in ("ANTHROPIC_API_KEY", "TRIPO_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
          "GOOGLE_CLOUD_PROJECT", "LOCAL_WORKER_URL"):
    os.environ.pop(k, None)
os.environ["API_TOKEN"] = "test-token"

import pytest  # noqa: E402

from printstudio import db  # noqa: E402

db.init()


@pytest.fixture
def job():
    from printstudio import tasks
    return tasks.new_job("order", "test order", {"text": "a dragon"})
