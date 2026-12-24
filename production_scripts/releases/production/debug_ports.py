#!/usr/bin/env python3
"""Are all five USB devices there? Opens nothing, so it is safe at any time."""

from pathlib import Path

from debug_common import run_tool


async def test(args, report):
    from flume_monitor import PORTS
    for name, path in PORTS.items():
        report.check(name, Path(path).exists(), "present" if Path(path).exists() else "MISSING")
    known = {str(Path(p).resolve()) for p in PORTS.values() if Path(p).exists()}
    for path in Path("/dev/serial/by-id").glob("*"):
        if str(path.resolve()) not in known:
            report.warn(f"unknown serial device {path.name}")


if __name__ == "__main__":
    run_tool("debug_ports", __doc__, test, needs_stop=False)
