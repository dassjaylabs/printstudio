#!/bin/zsh
# Keep the Mac GPU worker running (starts at login, restarts if it crashes) via launchd.
#   ./scripts/install_worker_service_mac.sh            # install + start
#   ./scripts/install_worker_service_mac.sh --remove   # uninstall
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
LABEL=com.printstudio.worker
PLIST=~/Library/LaunchAgents/$LABEL.plist
launchctl bootout gui/$(id -u)/$LABEL 2>/dev/null || true
if [[ "${1:-}" == "--remove" ]]; then rm -f $PLIST; echo "Removed."; exit 0; fi
mkdir -p ~/Library/LaunchAgents ~/Library/Logs
cat > $PLIST <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$ROOT/scripts/start_worker_mac.sh</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>WORKER_VENV</key><string>${WORKER_VENV:-$ROOT/worker/.venv}</string>
    <key>HY3D_MLX_DIR</key><string>${HY3D_MLX_DIR:-$ROOT/worker/vendor/Hunyuan3D-MLX}</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/printstudio-worker.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/printstudio-worker.log</string>
</dict></plist>
PL
launchctl bootstrap gui/$(id -u) $PLIST
echo "✅ Worker service installed. Logs: ~/Library/Logs/printstudio-worker.log"
