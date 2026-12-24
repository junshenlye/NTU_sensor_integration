#!/usr/bin/env python3
"""Writes releases/test_production and releases/production from the source folders.

Edit the source in flume/ and data_collection/, run this, commit, then deploy. Never edit a release
by hand: the next build overwrites it.

    python3 build_releases.py            rebuild both
    python3 build_releases.py --check    fail if a release differs from the source
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CODE = ["flume/flume_service.py", "flume/test_flume_service.py",
        "data_collection/run_experiment.py", "data_collection/test_run_experiment.py",
        "data_collection/azd_speed_test.py", "data_collection/td320_collect.py",
        "data_collection/flowtracker_ascii_test.py",
        "data_collection/schedule_css.json", "monitor/flume_monitor.py",
        *(f"debug_tools/debug_{name}.py" for name in (
            "common", "ports", "health", "td320", "flowtracker", "camera", "lamp", "lamp_camera",
            "esp32", "motor", "noise", "all")),
        "debug_tools/test_debug_tools.py"]
RELEASES = {
    # A rehearsal of production in about 5 minutes. A missing sensor only warns.
    "test_production": {"minutes": 0.55, "options": "--bench --settle 10", "data": "flume_data"},
    # The client's run, about 90 minutes. A missing or silent sensor refuses the run.
    "production": {"minutes": 10, "options": "--settle 300", "data": "flume_data/production"},
}
UNIT = """[Unit]
Description=Flume recorder ({name}): ESP32 button, sensors, camera and motor
StartLimitIntervalSec=0

[Service]
User=locke
Environment=PYTHONUNBUFFERED=1
RuntimeDirectory=flume
RuntimeDirectoryPreserve=yes
# REAL MOTOR: latching the button turns it. Releasing it afterwards shuts the Pi down.
ExecStart=/usr/bin/python3 -B /home/locke/flume_app/flume_service.py --schedule /home/locke/flume_app/schedule.json --data /home/locke/{data} {options} --shutdown-on-release
Restart=always
RestartSec=2
# Signal only the service; it stops the loggers itself, between commands where it can.
KillMode=mixed
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
"""


MONITOR_UNIT = """[Unit]
Description=Flume monitor: sends status to the laptop dashboard (read only)

[Service]
User=locke
ExecStart=/usr/bin/python3 -B /home/locke/flume_app/flume_monitor.py
Restart=always
RestartSec=5
Nice=10

[Install]
WantedBy=multi-user.target
"""


def files(name):
    release = RELEASES[name]
    out = {Path(path).name: (ROOT / path).read_text() for path in CODE}
    schedule = json.loads((ROOT / "data_collection/schedule_css.json").read_text())
    for stage in schedule["stages"]:
        stage["minutes"] = release["minutes"]
    out["schedule.json"] = json.dumps(schedule, indent=2) + "\n"
    out["flume.service"] = UNIT.format(name=name, **release)
    out["flume-monitor.service"] = MONITOR_UNIT
    return out


def main():
    stale = []
    for name in RELEASES:
        folder = ROOT / "releases" / name
        folder.mkdir(parents=True, exist_ok=True)
        for filename, text in files(name).items():
            path = folder / filename
            if "--check" in sys.argv:
                if not path.exists() or path.read_text() != text:
                    stale.append(f"{name}/{filename}")
            else:
                path.write_text(text)
    if stale:
        print("releases differ from the source:", ", ".join(stale))
        return 1
    print("releases match the source")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
