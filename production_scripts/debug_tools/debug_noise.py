#!/usr/bin/env python3
"""Does the motor disturb the sensors? Still, turning, still. THE MOTOR TURNS."""

import time

from debug_common import Growth, run_tool
from debug_motor import confirm, limits, spin

SENSORS = ("td320", "flowtracker")


def add(parser):
    parser.add_argument("--phase", type=float, default=90, help="seconds each, at most 120")
    parser.add_argument("--rpm", type=float, default=5)


async def test(args, report):
    import run_experiment as rx
    limits(args.rpm, args.phase, 5, 100)
    if not confirm(report, f"THE MOTOR WILL TURN: {args.rpm:g} rpm for {args.phase:g} s. Flume clear?"):
        return
    recorders = rx.Recorders(report.folder, {"camera": False}, 0)
    drive = rx.AZD()
    rates = {}
    try:
        motor = rx.Motor(drive, 100)
        motor.precheck()
        recorders.start()
        for phase in ("before", "turning", "after"):
            report.say(f"motor {phase}")
            watch = {name: Growth(report.folder / f"{name}.csv") for name in SENSORS}
            for growth in watch.values():
                growth.sample()
            first = {name: g.rows for name, g in watch.items()}

            def tick():
                for growth in watch.values():
                    growth.sample()

            began = time.monotonic()
            if phase == "turning":
                await spin(report, motor, {"ramp": 5, "current": 100, "stages": [(args.rpm, args.phase)]},
                           tick=tick)
            else:
                while time.monotonic() - began < args.phase and await report.pause(1):
                    tick()
            if report.stop.is_set():
                break
            seconds = time.monotonic() - began
            for name, growth in watch.items():
                rate = rates[phase, name] = (growth.rows - first[name]) / seconds
                report.check(f"{name} {phase}: gap", growth.longest <= 15, f"longest {growth.longest:.0f} s")
                if phase == "turning":
                    report.check(f"{name} rate while turning", rate >= 0.8 * rates["before", name],
                                 f"{rate:.2f} vs {rates['before', name]:.2f} rows/s")
    finally:
        recorders.stop()
        drive.close()


if __name__ == "__main__":
    run_tool("debug_noise", __doc__, test, add)
