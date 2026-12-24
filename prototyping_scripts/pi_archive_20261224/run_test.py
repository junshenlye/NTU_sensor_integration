#!/usr/bin/env python3
"""Run the camera, both sensors and (optionally) the motor, and log the whole test.

  python3 run_test.py                  # 60 s, sensors + camera, motor is only read
  python3 run_test.py --motor          # same, plus 2 cycles of 1.5 turns each way at 12 rpm
  python3 run_test.py --duration 300 --motor --turns 3 --rpm 20 --cycles 5

Ctrl-C ends the test early, stops the motor and still saves everything.
Devices start independently; one failing does not stop the others.

Each run creates ~/sessions/<date_time>/ containing:
  session.json         settings, start/end time, outcome
  events.jsonl         one JSON event per line: what happened and when
  td320.csv            turbidity, TSS, temperature
  flowtracker.csv      temperature, battery, tilt, acceleration
  motor.csv            encoder position, output angle, rpm, supply voltage, alarm
  camera.mp4           video
  camera_frames.txt    wall-clock time of each frame, in ms since the Unix epoch
  *.log                raw output from each device program
All times are from the Pi's clock. *_utc columns are ISO 8601 UTC.
"""

import argparse
import csv
import glob
import json
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import azd_precision_test as positioning
from azd_speed_test import AZD, safety_stop

HERE = Path(__file__).resolve().parent
STEPS_PER_OUTPUT_TURN = 20_000  # 1000 steps/motor rev x 20:1 gearbox
GEAR_RATIO = 20
stop = threading.Event()


def utc():
    return datetime.now(timezone.utc).isoformat()


def say(text):
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        pass


class Events:
    def __init__(self, path):
        self.file = open(path, "a", buffering=1)
        self.lock = threading.Lock()
        self.start = time.monotonic()

    def log(self, source, event, **details):
        t = round(time.monotonic() - self.start, 3)
        record = {"utc": utc(), "t": t, "source": source, "event": event, **details}
        with self.lock:
            self.file.write(json.dumps(record) + "\n")
        extra = " ".join(f"{k}={v}" for k, v in details.items())
        say(f"[{t:7.1f}s] {source:11} {event} {extra}".rstrip())


class Device:
    """A child program that is restarted if it exits before the test is over."""

    def __init__(self, name, command, data_file, events, folder):
        self.name, self.command, self.data_file, self.events = name, command, data_file, events
        self.output = open(folder / f"{name}.log", "a")
        self.process = None
        self.has_data = False
        self.retry_at = 0
        self.restarts = 0

    def tick(self):
        if not self.has_data and self.data_file.exists() and self.data_file.stat().st_size > 400:
            self.has_data = True
            self.events.log(self.name, "first_data")
        if self.process is not None:
            code = self.process.poll()
            if code is None:
                return
            self.events.log(self.name, "exited_early", code=code)
            self.process = None
            self.retry_at = time.monotonic() + 3
        if time.monotonic() < self.retry_at:
            return
        if self.name == "camera":
            if self.restarts:  # never overwrite footage already recorded
                return
        command = self.command()
        if command is None:
            self.events.log(self.name, "not_connected")
            self.retry_at = time.monotonic() + 10
            return
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=self.output,
                                        stderr=subprocess.STDOUT, start_new_session=True)
        self.events.log(self.name, "started" if not self.restarts else "restarted")
        self.restarts += 1

    def close(self):
        p = self.process
        if p is not None and p.poll() is None:
            p.send_signal(signal.SIGINT)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
                self.events.log(self.name, "killed", reason="did not stop within 10s")
                return
        self.events.log(self.name, "stopped")


def supervise(devices, finished):
    while not finished.is_set():
        for device in devices:
            try:
                device.tick()
            except Exception as exc:
                device.events.log(device.name, "error", message=str(exc))
                device.retry_at = time.monotonic() + 5
        finished.wait(0.5)
    for device in devices:
        device.close()


def camera_command(folder):
    found = glob.glob("/dev/v4l/by-id/*Webcam*index0")
    if not found:
        return None
    return ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin", "-copyts",
            "-use_wallclock_as_timestamps", "1", "-f", "v4l2", "-input_format", "mjpeg",
            "-video_size", "1280x720", "-framerate", "30", "-i", found[0],
            "-map", "0:v", "-c:v", "copy", "-avoid_negative_ts", "make_zero", str(folder / "camera.mp4"),
            "-map", "0:v", "-c:v", "copy", "-f", "mkvtimestamp_v2", str(folder / "camera_frames.txt")]


def run_motor(args, folder, events, began):
    """Log motor state for the whole test; move it only if --motor was given."""
    drive = None
    moving = False
    plan = []
    if args.motor:
        plan = [sign for _ in range(args.cycles) for sign in (1, -1)]
    try:
        drive = AZD()
        alarm, outputs, command_hz, feedback_hz = drive.snapshot()
        origin = drive.read_i32(0xCC)
        events.log("motor", "connected", position=origin, alarm=alarm)
        if plan and (alarm or outputs & 0x80 or not outputs & 0x20 or command_hz or feedback_hz
                     or origin != drive.read_i32(0xC6)):
            events.log("motor", "precheck_failed", alarm=alarm, outputs=hex(outputs))
            plan = []
        steps = round(args.turns * STEPS_PER_OUTPUT_TURN)
        positioning.OPERATING_SPEED = round(args.rpm * STEPS_PER_OUTPUT_TURN / 60)
        target = None
        move_started = 0
        index = 0
        with open(folder / "motor.csv", "w", newline="", buffering=1) as file:
            writer = csv.writer(file)
            writer.writerow(["received_utc", "position_steps", "output_deg", "output_rpm", "supply_v", "alarm"])
            while True:
                position = drive.read_i32(0xCC)
                rpm = drive.read_i32(0xCE) / GEAR_RATIO
                supply = drive.read_u32(0x148) / 10
                alarm = drive.read_u32(0x80)
                writer.writerow([utc(), position, round((position - origin) * 360 / STEPS_PER_OUTPUT_TURN, 2),
                                 rpm, supply, alarm])
                if alarm:
                    raise RuntimeError(f"driver alarm {alarm:#x}")
                if moving:
                    if abs(position - target) <= 2 and drive.read_i32(0xD0) == 0:
                        moving = False
                        index += 1
                        events.log("motor", "move_done", position=position, error_steps=position - target)
                    elif time.monotonic() - move_started > args.turns * 60 / args.rpm + 6:
                        raise RuntimeError("move did not finish in time")
                elapsed = time.monotonic() - began
                if stop.is_set() or (elapsed >= args.duration and not moving and index >= len(plan)):
                    break
                if not moving and index < len(plan) and elapsed >= args.motor_after:
                    target = position + plan[index] * steps
                    events.log("motor", "move_start", direction="forward" if plan[index] > 0 else "back",
                               turns=args.turns, rpm=args.rpm, target=target)
                    moving = True
                    move_started = time.monotonic()
                    positioning.start_incremental_move(drive, plan[index] * steps)
                time.sleep(0.1 if moving else 0.5)
    except Exception as exc:
        events.log("motor", "error", message=str(exc))
    finally:
        if drive is not None:
            if moving:
                events.log("motor", "safety_stop_start")
                events.log("motor", "safety_stop_done", confirmed=safety_stop(drive))
            drive.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--duration", type=float, default=60, help="seconds (default 60)")
    parser.add_argument("--motor", action="store_true", help="actually move the motor")
    parser.add_argument("--turns", type=float, default=1.5, help="output turns per move (max 10)")
    parser.add_argument("--rpm", type=float, default=12, help="output rpm (max 30)")
    parser.add_argument("--cycles", type=int, default=2, help="forward-and-back cycles")
    parser.add_argument("--motor-after", type=float, default=15, help="seconds before the first move")
    parser.add_argument("--sessions-dir", type=Path, default=Path.home() / "sessions")
    args = parser.parse_args()
    if not (0 < args.turns <= 10 and 1 <= args.rpm <= 30 and args.cycles >= 1):
        parser.error("need 0 < turns <= 10, 1 <= rpm <= 30, cycles >= 1")

    folder = args.sessions_dir / datetime.now().strftime("%Y%m%d_%H%M%S")
    folder.mkdir(parents=True)
    events = Events(folder / "events.jsonl")
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: stop.set())

    info = {"schema_version": 1, "started_utc": utc(),
            "settings": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(args).items()},
            "steps_per_output_turn": STEPS_PER_OUTPUT_TURN}
    (folder / "session.json").write_text(json.dumps(info, indent=2))
    events.log("session", "start", folder=str(folder))

    def sensor(script, output, pattern, extra):
        def command():
            if not glob.glob(f"/dev/serial/by-id/*{pattern}*"):
                return None
            return [sys.executable, "-B", "-u", str(HERE / script), "--output", str(folder / output), *extra]
        return command

    devices = [
        Device("td320", sensor("td320_collect.py", "td320.csv", "Prolific", []), folder / "td320.csv", events, folder),
        Device("flowtracker", sensor("flowtracker_ascii_test.py", "flowtracker.csv", "FTDI", ["--repeat", "3"]),
               folder / "flowtracker.csv", events, folder),
        Device("camera", lambda: camera_command(folder), folder / "camera.mp4", events, folder),
    ]
    finished = threading.Event()
    supervisor = threading.Thread(target=supervise, args=(devices, finished))
    supervisor.start()
    began = time.monotonic()
    try:
        run_motor(args, folder, events, began)
        while not stop.is_set() and time.monotonic() - began < args.duration:
            time.sleep(0.2)
    finally:
        if stop.is_set():
            events.log("session", "stop_requested")
        finished.set()
        supervisor.join()
        info["ended_utc"] = utc()
        info["duration_s"] = round(time.monotonic() - began, 1)
        info["ended_early"] = stop.is_set()
        (folder / "session.json").write_text(json.dumps(info, indent=2))
        events.log("session", "end", duration_s=info["duration_s"])
        say(f"\nSaved to {folder}")


if __name__ == "__main__":
    main()
