#!/usr/bin/env python3
"""Run the TD320 and FlowTracker loggers at the same time. Ctrl-C stops both."""

import argparse
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def relay(name, stream):
    for line in stream:
        print(f"[{name}] {line}", end="", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=float, help="seconds; omit to run until Ctrl-C")
    parser.add_argument("--interval", type=float, default=3, help="pause between FlowTracker batches")
    parser.add_argument("--out-dir", type=Path, default=HERE)
    parser.add_argument("--td320-port")
    parser.add_argument("--flowtracker-port")
    args = parser.parse_args()

    commands = {
        "td320": [str(HERE / "td320_collect.py"),
                  "--output", str(args.out_dir / "td320_data.csv")],
        "flowtracker": [str(HERE / "flowtracker_ascii_test.py"),
                        "--output", str(args.out_dir / "flowtracker_data.csv"),
                        "--repeat", str(args.interval)],
    }
    if args.td320_port:
        commands["td320"] += ["--port", args.td320_port]
    if args.flowtracker_port:
        commands["flowtracker"] += ["--port", args.flowtracker_port]

    stop = threading.Event()
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: stop.set())

    # One process per sensor, so a fault in one does not stop the other.
    running = {}
    readers = []
    for name, command in commands.items():
        process = subprocess.Popen(
            [sys.executable, "-u", *command],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        running[name] = process
        reader = threading.Thread(target=relay, args=(name, process.stdout), daemon=True)
        reader.start()
        readers.append(reader)

    deadline = time.monotonic() + args.duration if args.duration else None
    reported = set()
    failed = False
    while not stop.is_set() and len(reported) < len(running):
        if deadline and time.monotonic() >= deadline:
            break
        for name, process in running.items():
            if name not in reported and process.poll() is not None:
                reported.add(name)
                failed = failed or process.returncode != 0
                print(f"[{name}] exited with code {process.returncode}", flush=True)
        time.sleep(0.2)

    for process in running.values():
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
    for process in running.values():
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
    for reader in readers:
        reader.join(timeout=2)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
