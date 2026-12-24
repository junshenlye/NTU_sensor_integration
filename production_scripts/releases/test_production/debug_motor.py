#!/usr/bin/env python3
"""Motor driver. Without --spin it only reads. WITH --spin THE MOTOR TURNS.

REC does not stop the motor here: use Ctrl+C.
"""

import csv
import sys
import time

from debug_common import run_tool


def add(parser):
    parser.add_argument("--spin", action="store_true")
    parser.add_argument("--rpm", type=float, default=5, help="gearbox output, at most 33")
    parser.add_argument("--seconds", type=float, default=20, help="at most 120")
    parser.add_argument("--ramp", type=float, default=5)
    parser.add_argument("--current", type=float, default=100)


def confirm(report, text):
    """Motion needs SPIN typed at a terminal."""
    if not sys.stdin.isatty():
        return report.check("confirmed by operator", False, "no terminal (use ssh -t)")
    return report.check("confirmed by operator", input(f"{text}\nType SPIN to go: ") == "SPIN")


def limits(rpm, seconds, ramp, current):
    if not (0 < rpm <= 33 and ramp >= 1 and ramp < seconds <= 120 and 0 < current <= 100):
        raise ValueError("outside limits: rpm up to 33, seconds up to 120, ramp 1 s to seconds, current up to 100")


async def spin(report, motor, plan, name="motor.csv", tick=lambda: None):
    import run_experiment as rx
    with open(report.folder / name, "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["monotonic_s", "target_rpm", "actual_rpm", "supply_v", "alarm"])

        def record(stage, rpm, s):
            actual = s["feedback_hz"] * 60 / rx.STEPS_PER_MOTOR_REV / rx.GEAR_RATIO
            writer.writerow([round(time.monotonic(), 2), rpm, round(actual, 2), s["supply_v"], s["alarm"]])
            report.say(f"  {actual:5.1f} rpm of {rpm:g}, {s['supply_v']:.1f} V")

        return await rx.run_schedule(motor, plan, report.stop.is_set, record, tick)


async def test(args, report):
    import run_experiment as rx
    limits(args.rpm, args.seconds, args.ramp, args.current)
    drive = rx.AZD()
    try:
        motor = rx.Motor(drive, args.current)
        state = motor.precheck()           # raises on alarm, not READY, low supply or a moving motor
        report.check("driver ready and still", True, f"supply {state['supply_v']:.1f} V")
        if args.spin and confirm(report, f"THE MOTOR WILL TURN: {args.rpm:g} rpm for {args.seconds:g} s. "
                                         "Flume clear, someone at the driver's power switch?"):
            plan = {"ramp": args.ramp, "current": args.current, "stages": [(args.rpm, args.seconds)]}
            done = await spin(report, motor, plan)
            state = motor.status()
            report.check("held speed", done)
            report.check("stopped", state["command_hz"] == 0 and abs(state["feedback_hz"]) <= 20)
    finally:
        drive.close()


if __name__ == "__main__":
    run_tool("debug_motor", __doc__, test, add, max_seconds=300)
