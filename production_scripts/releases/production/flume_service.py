#!/usr/bin/env python3
"""Waits for the record button on the ESP32, checks everything, records and runs the motor.

    --bench            a missing sensor is a warning, not a refusal
    --stage-seconds N  shorten every stage
    --settle N         seconds between "accepted" and the motor (lower the unit, let sediment settle)
    --shutdown-on-release
                       after a run, releasing the button halts the Pi, ready for power off

Latch the button for 2 s to start; release it for 3 s to stop.
If it is already latched when the Pi powers on, the run starts by itself, motor included.

Every event, from the Pi and the ESP32, is appended to <data>/system_events.jsonl. Each run has its
own folder, <data>/sessions/S0001_YYYYMMDD-HHMMSS/, holding events, motor, sensors, camera, summary.
"""

import argparse
import asyncio
import collections
import csv
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import serial

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "data_collection"))
import run_experiment as rx  # noqa: E402
from azd_speed_test import AZD, ModbusError  # noqa: E402

ESP32_PORT = "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"
SENSOR_PORTS = {
    "td320": "/dev/serial/by-id/usb-Prolific_Technology_Inc._USB-Serial_Controller_EHEHb14C705-if00-port0",
    "flowtracker": "/dev/serial/by-id/usb-FTDI_US232R_FT05S3WA-if00-port0",
    "camera": "/dev/video0",
}

DATA_WAIT = 40          # seconds for each recorder to deliver its first data
START_ORDER = ["flowtracker", "td320", "camera"]


def utc():
    return datetime.now(timezone.utc).isoformat()


class Journal:
    """One event log for both boards, written through to disk so a power cut keeps it."""

    def __init__(self, path):
        self.path, self.session = Path(path), None
        self.recent = collections.deque(maxlen=40)

    def last_event(self):
        """The last complete line's event name, or None for a new log."""
        if not self.path.exists():
            return None
        for line in reversed(self.path.read_text(errors="replace").splitlines()[-20:]):
            try:
                return json.loads(line)["event"]
            except (ValueError, KeyError):
                continue
        return None

    def write(self, source, event, **more):
        line = json.dumps({"utc": utc(), "monotonic_s": round(time.monotonic(), 2),
                           "source": source, "event": event, **more}) + "\n"
        print(line, end="", flush=True)
        with open(self.path, "a") as log:
            log.write(line)
            log.flush()
            os.fsync(log.fileno())
        self.recent.append(line)
        if self.session:
            self.session.write(line)
            self.session.flush()

    def open_session(self, folder):
        """Starts the session's copy with what led up to it, including the button press."""
        self.session = open(folder / "events.jsonl", "w")
        self.session.writelines(self.recent)
        self.session.flush()

    def close_session(self):
        if self.session:
            os.fsync(self.session.fileno())
            self.session.close()
            self.session = None


def summarise(folder, outcome, **more):
    """summary.json: how the session ended and what it holds."""
    files = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.name != "summary.json":
            entry = {"bytes": path.stat().st_size}
            if path.suffix == ".csv":
                entry["rows"] = max(0, len(path.read_text(errors="replace").splitlines()) - 1)
            files[str(path.relative_to(folder))] = entry
    (folder / "summary.json").write_text(json.dumps(
        {"session": folder.name, "outcome": outcome, **more, "files": files}, indent=2))


def recover(data, journal):
    """At start: note a power cut or kill, and close off sessions it interrupted."""
    last = journal.last_event()
    journal.write("pi", "service_start", clean_shutdown_before=last in (None, "service_stop"))
    for folder in sorted((data / "sessions").glob("S[0-9]*")):
        if not (folder / "summary.json").exists():
            summarise(folder, "interrupted")
            journal.write("pi", "session_was_interrupted", session=folder.name)


class Button:
    """Turns the ESP32's level reports into deliberate start and stop requests.

    Latched at power-on counts as a request (see first_start_since_boot). Latched when the service
    merely restarts, or left latched after a run, does nothing until it has been released once.
    Stale reports request nothing.
    """

    def __init__(self, start_after=2.0, stop_after=3.0):
        self.start_after, self.stop_after = start_after, stop_after
        self.level, self.since, self.seen, self.armed = None, 0.0, -1e9, False

    def update(self, level, now):
        if level != self.level or now - self.seen > 2:
            self.level, self.since = level, now
        self.seen = now
        if not level and now - self.since >= 0.5:
            self.armed = True

    def _held(self, level, seconds, now):
        return self.level is level and now - self.seen < 1.5 and now - self.since >= seconds

    def wants_start(self, now):
        if self.armed and self._held(True, self.start_after, now):
            self.armed = False
            return True
        return False

    def wants_stop(self, now):
        return self._held(False, self.stop_after, now)


class Link:
    """Owns the ESP32 port: reads the button, sends the lamp. Reconnects if unplugged.

    One asyncio task, no threads: it runs whenever the rest of the service is awaiting.
    """

    def __init__(self, button, port=ESP32_PORT, journal=None):
        self.button, self.port, self.journal = button, port, journal
        self.lamp = False      # a plain white light: on while recording
        self.connected = None

    def _state(self, connected, **more):
        if connected != self.connected and self.journal:
            self.journal.write("pi", "esp32_connected" if connected else "esp32_link_lost", **more)
        self.connected = connected

    async def run(self):
        while True:
            try:
                with serial.Serial(self.port, 115200, timeout=0, write_timeout=1,
                                   exclusive=True) as port:
                    sent, last, buffer = None, 0.0, b""
                    self._state(True)
                    while True:
                        buffer += port.read(port.in_waiting or 1)
                        *lines, buffer = buffer.split(b"\n")
                        now = time.monotonic()
                        for line in lines:
                            self.handle(line.strip().decode("ascii", "replace"), now)
                        if self.lamp != sent or now - last >= 1:
                            port.write(b"LAMP 1\n" if self.lamp else b"LAMP 0\n")
                            sent, last = self.lamp, now
                        await asyncio.sleep(0.05)
            except (serial.SerialException, OSError) as exc:
                self._state(False, error=str(exc))
                await asyncio.sleep(2)

    def handle(self, text, now):
        if text in ("BTN 0", "BTN 1"):
            self.button.update(text == "BTN 1", now)
        elif text.startswith("EV ") and self.journal:
            parts = text.split(" ", 3)
            if len(parts) == 4:
                self.journal.write("esp32", parts[3], esp32_boot=parts[1], esp32_ms=parts[2])


def under_voltage():
    reply = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True)
    return bool(int(reply.stdout.strip().split("=")[1], 16) & 1)


def preflight(args, plan, drive, data):
    """Independent checks. Returns (problems that block, warnings, sensors to skip)."""
    problems, warnings, missing = [], [], []
    total = sum(seconds for _, seconds in plan["stages"]) + plan["ramp"] + args.settle
    if shutil.disk_usage(data).free < total * rx.CAMERA_BYTES_PER_SECOND * 1.2:
        problems.append("not enough free space")
    if under_voltage():
        problems.append("Pi supply is under voltage")
    for name, path in SENSOR_PORTS.items():
        if not Path(path).exists():
            missing.append(name)
            (warnings if args.bench else problems).append(f"{name} is not connected")
    try:
        rx.Motor(drive, plan["current"]).precheck()
    except (ModbusError, OSError) as exc:
        problems.append(f"motor driver: {exc}")
    return problems, warnings, missing


def next_folder(data):
    """sessions/S0007_20261223-162400: the counter keeps order even if the clock is wrong."""
    numbers = [int(p.name[1:].split("_")[0]) for p in (data / "sessions").glob("S[0-9]*_*")]
    folder = data / "sessions" / f"S{max(numbers, default=0) + 1:04d}_{datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True)
    return folder


async def one_run(args, button, link, data, quit_event, recorders_class=rx.Recorders, journal=None):
    """One press: checks, recorders, settle, motor, tidy up. Returns the outcome."""
    journal = journal or Journal(data / "system_events.jsonl")
    plan = rx.load_schedule(args.schedule, args.stage_seconds)
    drive = AZD()
    folder = recorders = None
    outcome, started = "refused", utc()
    reported, low_power, checked = set(), False, 0.0

    stop_noted, reboots = False, 0

    def stopping():
        nonlocal stop_noted
        by_button = button.wants_stop(time.monotonic())
        wanted = quit_event.is_set() or by_button
        if wanted and not stop_noted:
            stop_noted = True
            note("stop_requested", by="button" if by_button else "service shutdown")
        return wanted

    def note(what, **more):
        journal.write("pi", what, **more)

    def watch():
        """Recorder and power problems go into the session's events."""
        nonlocal low_power, checked, reboots
        recorders.tick()
        for name in set(getattr(recorders, "warned", ())) - reported:
            reported.add(name)
            note("recorder_stopped_writing", recorder=name)
        for name in reported - set(getattr(recorders, "warned", ())):
            reported.discard(name)
            note("recorder_resumed", recorder=name)
        if time.monotonic() - checked >= 5:
            checked = time.monotonic()
            log = folder / "flowtracker.log"
            seen = log.read_text(errors="replace").count("YBOOT") if log.exists() else 0
            if seen > reboots:
                reboots = seen
                note("flowtracker_rebooted", boot_screens=seen)
            if under_voltage() != low_power:
                low_power = not low_power
                note("pi_under_voltage", now=low_power)

    try:
        note("start_requested")
        problems, warnings, missing = preflight(args, plan, drive, data)
        note("preflight_done", problems=problems, warnings=warnings)
        if problems:
            note("refused", problems=problems)
            return outcome
        folder = next_folder(data)
        journal.open_session(folder)
        info = {"session": folder.name, "schedule": plan,
                "bench": args.bench, "warnings": warnings}
        (folder / "run.json").write_text(json.dumps(info, indent=2))
        total = args.settle + sum(seconds for _, seconds in plan["stages"]) + plan["ramp"]
        recorders = recorders_class(folder, plan, total)
        for name in missing:
            recorders.commands.pop(name, None)
        note("starting", session=folder.name, warnings=warnings)
        # One at a time: the FlowTracker first, while nothing else is starting up around it.
        waiting = set()
        for name in sorted(recorders.commands, key=START_ORDER.index):
            if stopping():
                break
            began = time.monotonic()
            note("recorder_starting", recorder=name)
            recorders.start(name)
            deadline = time.monotonic() + DATA_WAIT
            while not recorders.ready(name) and time.monotonic() < deadline and not stopping():
                await asyncio.sleep(0.5)
            if not recorders.ready(name):
                waiting.add(name)
                note("no_data_yet", recorder=name, waited_s=round(time.monotonic() - began, 1))
            else:
                note("data_started", recorder=name, after_s=round(time.monotonic() - began, 1))
        if stopping():
            outcome = "cancelled"
            return outcome
        if waiting and not args.bench:
            note("refused", problems=[f"no data from {name}" for name in sorted(waiting)])
            return outcome
        if waiting:
            note("warning", no_data=sorted(waiting))
        link.lamp = True
        note("accepted", settle_seconds=args.settle)
        settled = time.monotonic() + args.settle
        while time.monotonic() < settled:
            if stopping():
                outcome = "cancelled"
                return outcome
            watch()
            await asyncio.sleep(0.2)
        note("settle_done")
        with open(folder / "motor.csv", "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["received_utc", "monotonic_s", "stage", "target_rpm", "actual_rpm",
                             "command_hz", "feedback_hz", "supply_v", "alarm"])
            current, spinning = None, False

            def record(stage, rpm, s):
                nonlocal current, spinning
                if stage != current:
                    current = stage
                    note("motor_stage", stage=stage, target_rpm=rpm)
                actual = s["feedback_hz"] * 60 / rx.STEPS_PER_MOTOR_REV / rx.GEAR_RATIO
                if not spinning and actual >= 0.5:
                    spinning = True
                    note("motor_spinning", actual_rpm=round(actual, 2))
                writer.writerow([utc(), round(time.monotonic(), 2), stage, rpm, round(actual, 2),
                                 s["command_hz"], s["feedback_hz"], s["supply_v"], s["alarm"]])
                handle.flush()

            motor = rx.Motor(drive, plan["current"])
            note("motor_starting")
            done = await rx.run_schedule(motor, plan, stopping, record, watch, mark=note)
        outcome = "complete" if done else "stopped"
        return outcome
    except (ModbusError, OSError) as exc:
        outcome = "fault"
        note("fault", error=str(exc))
        return outcome
    finally:
        link.lamp = False
        if recorders:
            note("recorders_stopping")
            recorders.stop()
            for name, process in getattr(recorders, "processes", {}).items():
                note("recorder_stopped", recorder=name, exit_code=process.poll(),
                     bytes=recorders.size(name))
        note("end", outcome=outcome)
        journal.close_session()
        if folder:
            summarise(folder, outcome, started=started, ended=utc())
        drive.close()


SHUTDOWN = ["sudo", "-n", "shutdown", "-h", "now"]
# In /run, so it survives a service restart or crash but never a reboot.
PENDING = Path("/run/flume/awaiting_release")


async def shutdown_on_release(button, quit_event, journal, command=SHUTDOWN):
    """After a button-started run: wait for REC to be released for 3 s, then halt the Pi.

    Returns True if the Pi was told to halt. A service stop (deploy, reboot) never halts it,
    and neither does a silent or unplugged ESP32.
    """
    while not quit_event.is_set():
        if button.wants_stop(time.monotonic()):
            journal.write("pi", "shutdown_requested", by="button released")
            os.sync()
            result = subprocess.run(command, capture_output=True, text=True)
            if result.returncode:
                journal.write("pi", "shutdown_failed", error=result.stderr.strip()[-200:])
                return False
            return True
        await asyncio.sleep(0.1)
    return False


# Also in /run: there after a service restart or crash, gone after a power cycle.
BOOTED = Path("/run/flume/booted")
BOOT_DEVICE_WAIT = 60


def first_start_since_boot(marker=BOOTED):
    """True once per power-on. False where there is no /run/flume to remember it in."""
    if not marker.parent.is_dir() or marker.exists():
        return False
    marker.touch()
    return True


async def wait_for_devices(args, button, quit_event):
    """Just after power-on the sensors and motor driver may still be appearing: give them time."""
    plan = rx.load_schedule(args.schedule, args.stage_seconds)
    deadline = time.monotonic() + BOOT_DEVICE_WAIT
    while time.monotonic() < deadline and not quit_event.is_set():
        drive = AZD()
        try:
            problems, _, missing = preflight(args, plan, drive, args.data)
        finally:
            drive.close()
        if not problems and not missing or button.wants_stop(time.monotonic()):
            return
        await asyncio.sleep(2)


async def serve():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--schedule", default=rx.HERE / "schedule_css.json")
    parser.add_argument("--data", type=Path, default=Path.home() / "flume_data")
    parser.add_argument("--stage-seconds", type=float)
    parser.add_argument("--settle", type=float, default=300)
    parser.add_argument("--bench", action="store_true")
    parser.add_argument("--shutdown-on-release", action="store_true")
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)

    lock = open(args.data / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another flume service is already running", file=sys.stderr)
        return 1

    journal = Journal(args.data / "system_events.jsonl")
    recover(args.data, journal)

    # A restart during a run could find the motor still turning: stop it first.
    try:
        drive = AZD()
        try:
            motor = rx.Motor(drive, 100)
            if motor.status()["command_hz"]:
                await rx.stop_motor(motor, 10)
                motor.set_watchdog(0)
        finally:
            drive.close()
    except (ModbusError, OSError) as exc:
        print(f"motor driver not reachable yet: {exc}", flush=True)

    quit_event = asyncio.Event()
    for number in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(number, quit_event.set)
    button = Button()
    at_boot = first_start_since_boot()
    button.armed = at_boot
    link = Link(button, journal=journal)
    link_task = asyncio.create_task(link.run())
    journal.write("pi", "ready", bench=args.bench)
    halting = False
    if args.shutdown_on_release and PENDING.exists():
        # Restarted after a button start and before the release: the release still shuts down.
        halting = await shutdown_on_release(button, quit_event, journal)
    while not quit_event.is_set() and not halting:
        if button.wants_start(time.monotonic()):
            if args.shutdown_on_release and PENDING.parent.is_dir():
                PENDING.touch()
            if at_boot and time.monotonic() - button.since < 10:   # latched since power-on
                await wait_for_devices(args, button, quit_event)
            at_boot = False
            await one_run(args, button, link, args.data, quit_event, journal=journal)
            button.armed = False   # must be released before the next run
            if args.shutdown_on_release:
                halting = await shutdown_on_release(button, quit_event, journal)
        await asyncio.sleep(0.1)
    link_task.cancel()
    journal.write("pi", "service_stop")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(serve()))
