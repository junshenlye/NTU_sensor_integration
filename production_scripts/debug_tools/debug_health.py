#!/usr/bin/env python3
"""Pi power, temperature, free space and clock. Safe at any time."""

import shutil
import subprocess
from pathlib import Path

from debug_common import run_tool


def add(parser):
    parser.add_argument("--duration", type=float, default=30, help="seconds of sampling")


async def test(args, report):
    import flume_service as fs
    under, hottest = False, 0.0
    for _ in range(max(1, int(args.duration))):
        under = under or fs.under_voltage()
        hottest = max(hottest, int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000)
        if not await report.pause(1):
            break
    free = shutil.disk_usage(Path.home()).free / 1e9
    report.check("no under-voltage", not under)
    report.check("temperature below 75 C", hottest < 75, f"{hottest:.1f} C")
    report.check("space for one 90 min run", free > 16, f"{free:.1f} GB free")
    sync = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                          capture_output=True, text=True).stdout.strip()
    if sync != "yes":
        report.warn("clock not synchronised: times in the logs may be wrong")


if __name__ == "__main__":
    run_tool("debug_health", __doc__, test, add, needs_stop=False)
