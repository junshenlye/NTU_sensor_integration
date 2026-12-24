#!/bin/sh
# Runs ON THE PI, from a copy of the repo:   sh install.sh test_production|production
set -eu
here=$(cd "$(dirname "$0")" && pwd)
name=${1:?usage: sh install.sh test_production|production}
[ -f "$here/$name/flume.service" ] || { echo "no release called $name"; exit 1; }

check_idle() {
    for log in "$HOME/flume_data/system_events.jsonl" "$HOME/flume_data/production/system_events.jsonl"; do
        [ -f "$log" ] || continue
        # -a: a power cut can leave NUL bytes, which would otherwise hide the line.
        last=$(grep -aE '"event": "(start_requested|end|service_start)"' "$log" | tail -1)
        case "$last" in *'"start_requested"'*) echo "a run is in progress: not installing"; exit 1;; esac
    done
}
check_idle

rm -rf "$HOME/flume_app.new"
cp -r "$here/$name" "$HOME/flume_app.new"
(cd "$HOME/flume_app.new" && python3 -B test_flume_service.py && python3 -B test_run_experiment.py && python3 -B test_debug_tools.py)
git -C "$here" rev-parse --short HEAD > "$HOME/flume_app.new/VERSION" 2>/dev/null || true
echo "$name" >> "$HOME/flume_app.new/VERSION"
sync
check_idle   # again: the button may have been latched while the tests ran
rm -rf "$HOME/flume_app.old"
[ -d "$HOME/flume_app" ] && mv "$HOME/flume_app" "$HOME/flume_app.old"
mv "$HOME/flume_app.new" "$HOME/flume_app"
mkdir -p "$HOME/flume_data/production"
sudo -n cp "$HOME/flume_app/flume.service" "$HOME/flume_app/flume-monitor.service" /etc/systemd/system/
sudo -n systemctl daemon-reload
# The old link service would hold the ESP32 port.
sudo -n systemctl disable --now esp32-link >/dev/null 2>&1 || true
sudo -n systemctl enable flume flume-monitor >/dev/null 2>&1
# An install is not a power-on: a latched button must not start the motor on this restart.
sudo -n mkdir -p /run/flume && sudo -n touch /run/flume/booted
sudo -n systemctl restart flume flume-monitor
sync
sleep 5
systemctl is-active flume flume-monitor
echo "installed: $(tr '\n' ' ' < "$HOME/flume_app/VERSION")"
