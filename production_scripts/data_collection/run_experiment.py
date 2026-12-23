#!/usr/bin/env python3
"""Run a programmed RPM sequence on the flume motor while recording everything.

    python3 run_experiment.py --check                 validate and read the driver; no motion
    python3 run_experiment.py                         run schedule_css.json: THE MOTOR TURNS
    python3 run_experiment.py --stage-seconds 20      short rehearsal of the same speeds
    python3 run_experiment.py --dry-run --stage-seconds 15     everything but the motor

RPM means gearbox output shaft speed. Each stage's time includes its ramp, and
the motor ramps down to zero after the last stage. Ctrl-C ramps down and stops.
Edit the schedule file to change speeds and durations.
"""

import argparse
import asyncio
import csv
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from azd_speed_test import AZD, ModbusError

HERE = Path(__file__).resolve().parent
GEAR_RATIO = 20.0          # AZM66AK-TS20
STEPS_PER_MOTOR_REV = 1000
MAX_RPM = 150.0            # gearbox output limit
MIN_SUPPLY_V = 21.0
CAMERA_BYTES_PER_SECOND = 2_300_000
SILENT_SECONDS = 30        # warn when a sensor writes nothing for this long
# Driver's Modbus communication timeout (AZ function manual, 138Ah/138Bh): the motor stops
# if the Pi goes silent. 0 = off. NOT YET PROVEN on this driver: test by unplugging USB.
WATCHDOG_REGISTER = 0x138A
WATCHDOG_MS = 5000
# The driver brakes at the stop rate when that timeout trips: reach 0 within this many seconds.
FAILSAFE_STOP_SECONDS = 10


def rpm_to_hz(rpm):
    return round(rpm * GEAR_RATIO * STEPS_PER_MOTOR_REV / 60)


def load_schedule(path, stage_seconds=None):
    plan = json.loads(Path(path).read_text())
    ramp = float(plan["ramp_seconds"])
    current = float(plan["current_percent"])
    if ramp < 1:
        raise ValueError("ramp_seconds must be at least 1")
    if not 0 < current <= 100:
        raise ValueError("current_percent must be above 0 and at most 100")
    stages = []
    for number, stage in enumerate(plan["stages"], 1):
        rpm = float(stage["rpm"])
        seconds = stage_seconds or float(stage["minutes"]) * 60
        if not 0 < rpm <= MAX_RPM:
            raise ValueError(f"stage {number}: rpm must be above 0 and at most {MAX_RPM:g}")
        if seconds <= ramp:
            raise ValueError(f"stage {number}: must last longer than the {ramp:g} s ramp")
        stages.append((rpm, seconds))
    if not stages:
        raise ValueError("no stages")
    return {"ramp": ramp, "current": current, "camera": bool(plan.get("camera", True)),
            "stages": stages}


class Motor:
    """Speed commands and status over Modbus, retrying the odd failed exchange."""

    def __init__(self, drive, current_percent, sleep=time.sleep):
        self.drive, self.permille, self.sleep = drive, round(current_percent * 10), sleep

    def _retry(self, action, attempts=4):
        for attempt in range(1, attempts + 1):
            try:
                return action()
            except (ModbusError, OSError):
                if attempt == attempts:
                    raise
                self.sleep(0.2)

    def set_watchdog(self, milliseconds):
        current = self._retry(lambda: self.drive.read_u32(WATCHDOG_REGISTER))
        if current not in (0, WATCHDOG_MS):
            raise ModbusError(f"unexpected communication timeout value {current}; not changing it")
        words = self.drive.words32(milliseconds)
        self._retry(lambda: self.drive.write_registers(WATCHDOG_REGISTER, words))
        if self._retry(lambda: self.drive.read_u32(WATCHDOG_REGISTER)) != milliseconds:
            raise ModbusError("driver did not accept the communication timeout")

    def set_speed(self, hz, rate):
        words = []
        stop_rate = max(rate, math.ceil(abs(hz) / FAILSAFE_STOP_SECONDS))
        # data no., continuous operation, position, speed, change rate, stop rate, current, apply
        for value in (0, 7, 0, hz, rate, stop_rate, self.permille, 1):
            words.extend(self.drive.words32(value))
        self._retry(lambda: self.drive.write_registers(0x0058, words))

    def status(self):
        def read():
            alarm, outputs, command, feedback = self.drive.snapshot()
            return {"alarm": alarm, "outputs": outputs, "command_hz": command,
                    "feedback_hz": feedback, "supply_v": self.drive.read_u32(0x0148) / 10}
        return self._retry(read)

    def precheck(self):
        gear = self._retry(lambda: (self.drive.read_u32(0x0380), self.drive.read_u32(0x0382)))
        if gear != (1, 1):
            raise ModbusError(f"driver resolution is not 1000 P/R (gear {gear})")
        state = self.status()
        check_health(state)
        if not state["outputs"] & 0x20:
            raise ModbusError("driver is not READY")
        if state["command_hz"] or abs(state["feedback_hz"]) > 20:
            raise ModbusError("motor is already moving")
        return state


class SimulatedDrive:
    """Stands in for the driver in --dry-run: follows each command at once, moves nothing."""

    words32 = staticmethod(AZD.words32)

    def __init__(self):
        self.hz = self.watchdog = 0

    def write_registers(self, address, words):
        if address == WATCHDOG_REGISTER:
            self.watchdog = (words[0] << 16) | words[1]
            return
        self.hz = (words[6] << 16) | words[7]

    def snapshot(self):
        return 0, 0x20, self.hz, self.hz

    def read_u32(self, address):
        if address == WATCHDOG_REGISTER:
            return self.watchdog
        return 240 if address == 0x0148 else 1

    def close(self):
        pass


def check_health(state):
    if state["alarm"] or state["outputs"] & 0x80:
        raise ModbusError(f"driver alarm 0x{state['alarm']:08X}")
    if state["supply_v"] < MIN_SUPPLY_V:
        raise ModbusError(f"motor supply {state['supply_v']:.1f} V is below {MIN_SUPPLY_V} V")


async def run_schedule(motor, plan, stopping, record, tick=lambda: None,
                 clock=time.monotonic, sleep=asyncio.sleep):
    """Run every stage, then ramp to zero. Returns True if all stages completed.

    The ramp to zero also happens after a stop request or any error.
    """
    previous = 0
    started = False
    motor.set_watchdog(WATCHDOG_MS)
    try:
        for number, (rpm, seconds) in enumerate(plan["stages"], 1):
            if stopping():
                return False
            target = rpm_to_hz(rpm)
            rate = max(1, math.ceil(abs(target - previous) / plan["ramp"]))
            print(f"stage {number}/{len(plan['stages'])}: {rpm:g} rpm for {seconds:g} s", flush=True)
            began = clock()
            started = True   # the command may reach the driver even if the reply is lost
            motor.set_speed(target, rate)
            off_speed = 0
            while clock() - began < seconds:
                if stopping():
                    return False
                state = motor.status()
                record(number, rpm, state)
                check_health(state)
                if clock() - began > plan["ramp"] + 3:
                    wrong = abs(state["feedback_hz"] - target) > max(50, 0.05 * target)
                    off_speed = off_speed + 1 if wrong else 0
                    if off_speed >= 5:
                        raise ModbusError(
                            f"motor is not holding speed: {state['feedback_hz']} Hz, wanted {target} Hz")
                tick()
                await sleep(1)
            previous = target
        return True
    finally:
        if not started or await stop_motor(motor, plan["ramp"], sleep):
            motor.set_watchdog(0)


async def stop_motor(motor, ramp, sleep=asyncio.sleep):
    print(f"ramping down over {ramp:g} s", flush=True)
    last = "no reply"
    for _ in range(3):
        try:
            speed = abs(motor.status()["command_hz"])
            motor.set_speed(0, max(100, math.ceil(speed / ramp)))
            for _ in range(math.ceil(ramp) + 1):   # keep talking, or the driver times out
                await sleep(1)
                motor.status()
        except (ModbusError, OSError) as exc:
            last = exc
            await sleep(1)
        try:
            state = motor.status()
            if state["command_hz"] == 0 and abs(state["feedback_hz"]) <= 20:
                print("motor stopped", flush=True)
                return True
            last = f"still at {state['feedback_hz']} Hz"
        except (ModbusError, OSError) as exc:
            last = exc
    print(f"STOP NOT CONFIRMED ({last}): CUT THE DRIVER POWER", file=sys.stderr, flush=True)
    return False


class Recorders:
    """The sensor loggers and camera, each in its own process."""

    def __init__(self, folder, plan, seconds):
        py = [sys.executable, "-u", "-B"]
        self.folder = folder
        self.commands = {
            "td320": py + [str(HERE / "td320_collect.py"), "--output", str(folder / "td320.csv")],
            "flowtracker": py + [str(HERE / "flowtracker_ascii_test.py"), "--repeat", "3",
                                 "--output", str(folder / "flowtracker.csv")],
        }
        if plan["camera"]:
            (folder / "camera").mkdir(exist_ok=True)
            self.commands["camera"] = [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-f", "v4l2",
                "-input_format", "mjpeg", "-video_size", "1280x720", "-framerate", "30",
                "-i", "/dev/video0", "-an", "-c:v", "copy", "-f", "segment",
                "-segment_time", "300", "-reset_timestamps", "1", str(folder / "camera/seg_%03d.mkv")]
        self.processes, self.seen, self.warned = {}, {}, set()

    def start(self, only=None):
        for name, command in self.commands.items():
            if only is not None and name != only:
                continue
            with open(self.folder / f"{name}.log", "w") as log:
                self.processes[name] = subprocess.Popen(
                    command, cwd=HERE, stdin=subprocess.DEVNULL, stdout=log,
                    stderr=subprocess.STDOUT, start_new_session=True)
            self.seen[name] = (0, time.monotonic())

    def size(self, name):
        if name == "camera":
            return sum(f.stat().st_size for f in (self.folder / "camera").glob("*.mkv"))
        path = self.folder / f"{name}.csv"
        return path.stat().st_size if path.exists() else 0

    def ready(self, name):
        """True once real data has arrived, not just a CSV header."""
        if name == "camera":
            return self.size(name) > 100_000
        path = self.folder / f"{name}.csv"
        return path.exists() and len(path.read_text().splitlines()) > 1

    def tick(self):
        """Report a recorder that has exited or stopped writing. The motor keeps running."""
        for name, process in self.processes.items():
            size = self.size(name)
            if size > self.seen[name][0]:
                self.seen[name] = (size, time.monotonic())
                self.warned.discard(name)
            quiet = time.monotonic() - self.seen[name][1] > SILENT_SECONDS
            if name not in self.warned and (process.poll() is not None or quiet):
                why = "has exited" if process.poll() is not None else "has stopped writing data"
                print(f"WARNING {datetime.now():%H:%M:%S}: {name} {why}", flush=True)
                self.warned.add(name)

    def stop(self):
        for process in self.processes.values():
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGINT)
        for process in self.processes.values():
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--schedule", default=HERE / "schedule_css.json")
    parser.add_argument("--stage-seconds", type=float, help="override every stage duration")
    parser.add_argument("--check", action="store_true", help="no motion, no recording")
    parser.add_argument("--dry-run", action="store_true",
                        help="real sensors and camera, simulated motor: nothing turns")
    args = parser.parse_args()

    plan = load_schedule(args.schedule, args.stage_seconds)
    total = sum(seconds for _, seconds in plan["stages"]) + plan["ramp"]
    need = total * CAMERA_BYTES_PER_SECOND * 1.2 if plan["camera"] else 200e6
    free = shutil.disk_usage(HERE).free
    print(f"{len(plan['stages'])} stages, {total / 60:.1f} min; "
          f"needs about {need / 1e9:.1f} GB, {free / 1e9:.1f} GB free", flush=True)
    for rpm, seconds in plan["stages"]:
        print(f"  {rpm:g} rpm = {rpm_to_hz(rpm)} Hz for {seconds:g} s")
    if need > free:
        print("not enough free space for the camera recording", file=sys.stderr)
        return 1

    stop = []
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: stop.append(True))

    drive = SimulatedDrive() if args.dry_run else AZD()
    try:
        motor = Motor(drive, plan["current"])
        state = motor.precheck()
        print(f"driver ready, supply {state['supply_v']:.1f} V", flush=True)
        if args.check:
            return 0

        folder = HERE / "runs" / f"{'dryrun' if args.dry_run else 'experiment'}_{datetime.now():%Y%m%d_%H%M%S}"
        folder.mkdir(parents=True)
        (folder / "schedule.json").write_text(json.dumps(plan, indent=2))
        recorders = Recorders(folder, plan, total)
        with open(folder / "motor.csv", "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["received_utc", "stage", "target_rpm", "actual_rpm",
                             "command_hz", "feedback_hz", "supply_v", "alarm"])

            def record(stage, rpm, s):
                actual = s["feedback_hz"] * 60 / STEPS_PER_MOTOR_REV / GEAR_RATIO
                writer.writerow([datetime.now(timezone.utc).isoformat(), stage, rpm,
                                 round(actual, 2), s["command_hz"], s["feedback_hz"],
                                 s["supply_v"], s["alarm"]])
                handle.flush()

            try:
                recorders.start()
                print(f"recording to {folder}", flush=True)
                done = asyncio.run(run_schedule(motor, plan, lambda: bool(stop), record, recorders.tick))
            finally:
                recorders.stop()
        print("sequence complete" if done else "stopped before the end", flush=True)
        return 0 if done else 130
    except (ModbusError, OSError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        drive.close()


if __name__ == "__main__":
    raise SystemExit(main())
