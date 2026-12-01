#!/bin/zsh
# Run the local GPU worker on this Mac (port 8765). The Docker app reaches it at
# http://host.docker.internal:8765 (LOCAL_WORKER_URL in .env).
cd "$(dirname "$0")/.."
source ${WORKER_VENV:-worker/.venv}/bin/activate
export PYTORCH_ENABLE_MPS_FALLBACK=1
exec uvicorn worker.server:app --host ${WORKER_HOST:-127.0.0.1} --port ${WORKER_PORT:-8765}
