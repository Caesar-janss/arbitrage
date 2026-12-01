#!/usr/bin/env bash
# Install the funding scanner as a systemd service: starts now, restarts after a crash, survives a reboot.
#
#   bash tools/install_funding_scanner_service.sh             # data in $HOME/fscan
#   bash tools/install_funding_scanner_service.sh /data/fscan  # or elsewhere
#
# Live log: journalctl -u funding-scanner -f        Stop: sudo systemctl stop funding-scanner
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-$HOME/fscan}"
USER_NAME="$(id -un)"
PY="$(command -v python3 || true)"

if [ -z "$PY" ] || ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'; then
    echo "python3 >= 3.8 is needed" >&2
    exit 1
fi
case "$REPO$OUT" in
    *" "*) echo "paths with spaces are not supported: $REPO / $OUT" >&2; exit 1 ;;
esac
mkdir -p "$OUT"

# 2 = bad arguments, 3 = disk full: restarting would not help, so systemd must not retry those.
sudo tee /etc/systemd/system/funding-scanner.service >/dev/null <<UNIT
[Unit]
Description=ArbEngine funding scanner (USDT perpetuals, public REST, every 60 s)
Wants=network-online.target time-sync.target
After=network-online.target time-sync.target

[Service]
User=$USER_NAME
WorkingDirectory=$REPO
ExecStart=$PY $REPO/tools/funding_scanner.py --out $OUT
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=30
RestartPreventExitStatus=2 3
KillSignal=SIGTERM
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable --now funding-scanner
sleep 5
systemctl --no-pager status funding-scanner | head -12 || true
echo
echo "Funding scanner running. Data: $OUT"
echo "  live log:  journalctl -u funding-scanner -f        (Ctrl+C only leaves the log; recording continues)"
echo "  report:    python3 $REPO/tools/funding_scanner.py --report $OUT --last-hours 336"
echo "  stop:      sudo systemctl stop funding-scanner"
