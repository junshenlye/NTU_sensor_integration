#!/usr/bin/env python3
"""Every check that needs no motion and no button press. Carries on after a failure."""

import asyncio
import os
import sys

from debug_common import HERE, NESTED, run_tool

TOOLS = {"ports": [], "health": ["--duration", "10"], "motor": [], "td320": ["--duration", "45"],
         "flowtracker": ["--duration", "45"], "camera": [], "lamp_camera": [], "esp32": ["--link-only"]}


def add(parser):
    parser.add_argument("--skip", action="append", default=[], choices=TOOLS)


async def test(args, report):
    for name, extra in TOOLS.items():
        if report.stop.is_set():
            break
        if name in args.skip:
            report.warn(f"{name} SKIPPED")
            continue
        report.say(f"--- {name}")
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-B", str(HERE / f"debug_{name}.py"), "--out", str(report.folder), *extra,
            env={**os.environ, NESTED: "1"})
        report.check(name, await process.wait() == 0)


if __name__ == "__main__":
    run_tool("debug_all", __doc__, test, add, max_seconds=900)
