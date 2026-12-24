#!/usr/bin/env python3
"""REC button and ESP32 link. The service is stopped, so pressing REC cannot start a run."""

import csv
import time

from debug_common import esp32_lines, esp32_port, run_tool


def add(parser):
    parser.add_argument("--presses", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--link-only", action="store_true")


async def test(args, report):
    presses, level, last, longest, restarts = 0, None, None, 0.0, 0
    wanted = 0 if args.link_only else args.presses
    if wanted:
        report.say(f"release REC, then latch and release it {wanted} times")
    done_at = None
    with esp32_port() as port, open(report.folder / "button.csv", "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["monotonic_s", "latched"])
        async for line in esp32_lines(report, port, args.timeout if wanted else 10):
            now = time.monotonic()
            if line in ("BTN 0", "BTN 1"):
                new = line == "BTN 1"
                longest = max(longest, now - last) if last else longest
                last = now
                writer.writerow([round(now, 2), int(new)])
                if new != level:
                    report.say(f"  REC {'latched' if new else 'released'}")
                    presses += level is False and new
                    level = new
                if wanted and presses >= wanted and not new and not done_at:
                    done_at = now
            elif line.startswith("EV ") and " boot reset_reason" in line and last:
                restarts += 1
            if done_at and now - done_at > 2:
                break
    report.check("button messages arriving", last is not None)
    report.check("no silence over 1.5 s", longest <= 1.5, f"longest {longest:.2f} s")
    report.check("ESP32 did not restart", not restarts, restarts)
    if wanted:
        report.check("presses seen", presses == wanted, f"{presses} of {wanted}")
    if level:
        report.warn("REC is still latched: release it")


if __name__ == "__main__":
    run_tool("debug_esp32", __doc__, test, add)
