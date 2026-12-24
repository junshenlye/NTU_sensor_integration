#!/usr/bin/env python3
"""Turbidity sensor: listen and count records and gaps."""

import csv
import sys

from debug_common import HERE, Growth, run_tool, subprocess_for


def add(parser):
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--max-gap", type=float, default=15, help="seconds allowed without a record")


async def test(args, report):
    import td320_collect
    output = report.folder / "td320.csv"
    growth = Growth(output)
    log = report.folder / "td320.log"
    died = await subprocess_for(report, [sys.executable, "-u", "-B", td320_collect.__file__,
                                         "--output", str(output)], args.duration, log, growth.sample)
    report.check("logger kept running", died is None, "" if died is None else log.read_text()[-200:])
    report.check("records arrived", growth.rows > 0, growth.rows)
    report.check(f"no gap over {args.max_gap:g} s", growth.longest <= args.max_gap, f"longest {growth.longest:.0f} s")
    report.check("no malformed records", "malformed frame" not in log.read_text())
    if growth.rows:
        last = list(csv.DictReader(open(output)))[-1]
        report.say(f"  last: {last['turbidity_ftu']} FTU, {last['temperature_deg_c']} C")


if __name__ == "__main__":
    run_tool("debug_td320", __doc__, test, add, max_seconds=3600)
