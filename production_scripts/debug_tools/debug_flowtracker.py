#!/usr/bin/env python3
"""FlowTracker: ask for batches of status samples. It does not measure water velocity."""

import csv
import sys

from debug_common import Growth, run_tool, subprocess_for


def add(parser):
    parser.add_argument("--duration", type=float, default=45)
    parser.add_argument("--interval", type=float, default=3, help="pause between batches")
    parser.add_argument("--samples", type=int, default=3, help="per batch")


async def test(args, report):
    import flowtracker_ascii_test
    output, log = report.folder / "flowtracker.csv", report.folder / "flowtracker.log"
    growth = Growth(output)
    died = await subprocess_for(report, [sys.executable, "-u", "-B", flowtracker_ascii_test.__file__,
                                         "--repeat", str(args.interval), "--samples", str(args.samples),
                                         "--output", str(output)], args.duration, log, growth.sample)
    text = log.read_text(errors="replace")
    report.check("logger kept running", died is None, "" if died is None else text[-200:])
    report.check("at least 3 batches", growth.rows >= 3 * args.samples, f"{growth.rows} rows")
    report.check("no reboot screens", "YBOOT" not in text, text.count("YBOOT"))
    if growth.rows:
        report.say(f"  last: {list(csv.DictReader(open(output)))[-1]}")


if __name__ == "__main__":
    run_tool("debug_flowtracker", __doc__, test, add, max_seconds=3600)
