#!/usr/bin/env python3
"""Check that the sensors, camera and motor driver run independently and together.

    python3 concurrency_test.py                 45 s per phase, motor only read
    python3 concurrency_test.py --spin          also runs azd_speed_test.py: THE MOTOR TURNS

Phases: each device alone, all together, then all together with the FlowTracker
killed halfway (the others must not notice). Results go to a new folder with
report.json. Exit code 0 means every check passed.
"""

import argparse
import csv
import json
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import serial

HERE = Path(__file__).resolve().parent
TASKS = ("td320", "flowtracker", "camera", "motor")

# Read-only polling of the motor driver: one timestamp per good read.
MOTOR_READER = """
import sys, time
from datetime import datetime, timezone
from azd_speed_test import AZD
drive = AZD()
end = time.monotonic() + float(sys.argv[2])
with open(sys.argv[1], "w") as out:
    out.write("received_utc,alarm,command_hz,feedback_hz\\n")
    while time.monotonic() < end:
        alarm, _, command, feedback = drive.snapshot()
        out.write(f"{datetime.now(timezone.utc).isoformat()},{alarm},{command},{feedback}\\n")
        time.sleep(0.2)
drive.close()
"""


def command(task, folder, seconds, spin):
    py = [sys.executable, "-u", "-B"]
    if task == "td320":
        return py + [str(HERE / "td320_collect.py"), "--duration", str(seconds),
                     "--output", str(folder / "td320.csv")]
    if task == "flowtracker":  # no --duration: stopped with Ctrl-C (SIGINT)
        return py + [str(HERE / "flowtracker_ascii_test.py"), "--repeat", "3",
                     "--output", str(folder / "flowtracker.csv")]
    if task == "camera":
        return ["sh", str(HERE / "record_camera.sh"), "/dev/video0", str(int(seconds)),
                str(folder / "camera.mp4")]
    if spin:
        return py + [str(HERE / "azd_speed_test.py")]
    return py + ["-c", MOTOR_READER, str(folder / "motor.csv"), str(seconds)]


def measure(task, folder, spin):
    """Return (item count, longest gap between items in seconds or None)."""
    if task == "camera":
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=nb_frames", "-of",
             "default=nw=1:nk=1", str(folder / "camera.mp4")], capture_output=True, text=True)
        return int(probe.stdout.strip() or 0), None
    if task == "motor" and spin:
        log = (folder / "motor.log").read_text()
        return log.count("MONITOR"), None
    path = folder / f"{task}.csv"
    if not path.exists():
        return 0, None
    with open(path) as handle:
        times = [datetime.fromisoformat(row["received_utc"]) for row in csv.DictReader(handle)]
    gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
    return len(times), round(max(gaps), 1) if gaps else None


def undervoltage_now():
    """True while the Pi's supply is below its warning level (about 4.63 V)."""
    reply = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True)
    return bool(int(reply.stdout.strip().split("=")[1], 16) & 1)


def undervoltage_events():
    """Under-voltage warnings in the kernel log; catches dips between samples."""
    reply = subprocess.run(["dmesg"], capture_output=True, text=True, check=True)
    return reply.stdout.count("Undervoltage detected")


def watch_power(stop, seen):
    while not stop.is_set():
        seen.append(undervoltage_now())
        stop.wait(0.2)


def run_phase(name, tasks, out, args, kill=None):
    folder = out / name
    folder.mkdir()
    running, logs, result = {}, {}, {}
    origin = time.monotonic()
    for task in tasks:
        logs[task] = open(folder / f"{task}.log", "w")
        result[task] = {"start": round(time.monotonic() - origin, 2)}
        running[task] = subprocess.Popen(command(task, folder, args.seconds, args.spin),
                                         cwd=HERE, stdout=logs[task], stderr=subprocess.STDOUT)
    interrupted = killed = False
    try:
        while running:
            elapsed = time.monotonic() - origin
            if kill in running and not killed and elapsed >= args.seconds / 2:
                running[kill].kill()
                killed = True
            if "flowtracker" in running and not interrupted and elapsed >= args.seconds:
                running["flowtracker"].send_signal(signal.SIGINT)
                interrupted = True
            for task, process in list(running.items()):
                if process.poll() is not None:
                    result[task].update(exit=process.returncode,
                                        runtime=round(elapsed - result[task]["start"], 2))
                    del running[task]
            if elapsed > args.seconds + 30:
                for process in running.values():
                    process.kill()
            time.sleep(0.05)
    finally:
        for process in running.values():
            process.send_signal(signal.SIGINT)
        for handle in logs.values():
            handle.close()
    for task in tasks:
        items, gap = measure(task, folder, args.spin)
        result[task].update(items=items, max_gap=gap,
                            per_second=round(items / result[task]["runtime"], 2))
    return result


def motor_port_is_locked():
    sys.dont_write_bytecode = True
    from azd_speed_test import AZD
    first = AZD()
    try:
        AZD().close()
        return False
    except serial.SerialException:
        return True
    finally:
        first.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=float, default=45)
    parser.add_argument("--spin", action="store_true", help="turn the motor during the test")
    parser.add_argument("--quick", action="store_true",
                        help="skip the one-device phases and their comparisons")
    args = parser.parse_args()

    out = HERE / "runs" / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True)
    checks = [("second motor script is refused the port", motor_port_is_locked())]
    events_before, samples, stop = undervoltage_events(), [], threading.Event()
    watcher = threading.Thread(target=watch_power, args=(stop, samples), daemon=True)
    watcher.start()

    phases = {}
    for task in () if args.quick else TASKS:
        print(f"alone: {task}", flush=True)
        phases[f"alone_{task}"] = run_phase(f"alone_{task}", [task], out, args)
    print("all together", flush=True)
    phases["together"] = run_phase("together", TASKS, out, args)
    print("all together, FlowTracker killed halfway", flush=True)
    phases["fault"] = run_phase("fault", TASKS, out, args, kill="flowtracker")

    stop.set()
    watcher.join()
    events = undervoltage_events() - events_before
    power = {"samples": len(samples), "samples_under_voltage": sum(samples), "new_events": events}
    checks.append((f"Pi power: no under-voltage ({sum(samples)} of {len(samples)} samples, "
                   f"{events} new kernel warnings)", bool(samples) and not any(samples) and not events))

    together = phases["together"]
    for task in TASKS:
        solo = None if args.quick else phases[f"alone_{task}"][task]
        for label, r in (("alone", solo), ("together", together[task])):
            if r:
                checks.append((f"{task} {label}: exit 0 with data",
                               r["exit"] == 0 and r["items"] > 0))
        if solo:
            checks.append((f"{task}: rate together is at least 80% of alone",
                           together[task]["per_second"] >= 0.8 * solo["per_second"]))
        if task != "flowtracker":
            r = phases["fault"][task]
            checks.append((f"{task}: unaffected by the FlowTracker being killed",
                           r["exit"] == 0 and r["items"] >= 0.8 * together[task]["items"]))
    shared = (min(r["start"] + r["runtime"] for r in together.values())
              - max(r["start"] for r in together.values()))
    needed = 5 if args.spin else 0.9 * args.seconds
    checks.append((f"all four overlapped for {shared:.1f} s (need {needed:.0f})", shared >= needed))

    print(f"\n{'phase':<20}{'task':<13}{'exit':>5}{'start':>7}{'runtime':>9}"
          f"{'items':>7}{'per s':>8}{'max gap':>9}")
    for phase, result in phases.items():
        for task, r in result.items():
            print(f"{phase:<20}{task:<13}{r['exit']:>5}{r['start']:>7}{r['runtime']:>9}"
                  f"{r['items']:>7}{r['per_second']:>8}{str(r['max_gap']):>9}")
    print()
    for label, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {label}")
    (out / "report.json").write_text(json.dumps(
        {"seconds": args.seconds, "spin": args.spin, "power": power, "phases": phases,
         "checks": [{"check": c, "passed": ok} for c, ok in checks]}, indent=2))
    print(f"\nreport: {out / 'report.json'}")
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
