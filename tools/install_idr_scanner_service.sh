#!/usr/bin/env bash
# Install the IDR scanner as a systemd service: starts now, restarts after a crash, survives a reboot.
#
#   bash tools/install_idr_scanner_service.sh             # data in $HOME/idrscan
#   bash tools/install_idr_scanner_service.sh /data/idrscan  # or elsewhere
#
# Live log: journalctl -u idr-scanner -f        Stop: sudo systemctl stop idr-scanner
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-$HOME/idrscan}"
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
sudo tee /etc/systemd/system/idr-scanner.service >/dev/null <<UNIT
[Unit]
Description=ArbEngine IDR scanner (Indodax vs Binance spot, public REST, every 10 s)
Wants=network-online.target time-sync.target
After=network-online.target time-sync.target

[Service]
User=$USER_NAME
WorkingDirectory=$REPO
ExecStart=$PY $REPO/tools/idr_scanner.py --out $OUT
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
sudo systemctl enable --now idr-scanner
sleep 5
systemctl --no-pager status idr-scanner | head -12 || true
echo
echo "IDR scanner running. Data: $OUT"
echo "  live log:  journalctl -u idr-scanner -f        (Ctrl+C only leaves the log; recording continues)"
echo "  report:    python3 $REPO/tools/idr_scanner.py --report $OUT --last-hours 168"
echo "  stop:      sudo systemctl stop idr-scanner"
