"""Rules every debug tool follows: refuse during a run, stop flume.service, always restore it, save results."""

import argparse
import asyncio
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
for folder in ("flume", "data_collection", "monitor"):       # source tree; a release is one flat folder
    sys.path.append(str(HERE.parent / folder))

DATA = Path.home() / "flume_data"
AWAITING = Path("/run/flume/awaiting_release")
NESTED = "FLUME_DEBUG_NESTED"     # set by debug_all.py, which has already stopped the service
LABELS = {0: "PASS", 1: "FAIL", 2: "REFUSED", 130: "STOPPED"}


def run_in_progress(data=DATA):
    """The same test as install.sh."""
    for log in (data / "system_events.jsonl", data / "production/system_events.jsonl"):
        if not log.exists():
            continue
        last = None
        for line in log.read_text(errors="replace").splitlines():
            for event in ("start_requested", "end", "service_start"):
                if f'"event": "{event}"' in line:
                    last = event
        if last == "start_requested":
            return True
    return False


def systemctl(*args):
    return subprocess.run(["sudo", "-n", "systemctl", *args], capture_output=True, text=True)


def service_active():
    return subprocess.run(["systemctl", "is-active", "--quiet", "flume"]).returncode == 0


class Report:
    def __init__(self, folder, stop):
        self.folder, self.stop = folder, stop
        self.checks, self.values, self.warnings = [], {}, []

    def say(self, text):
        try:
            print(text, flush=True)
        except OSError:          # the terminal has gone
            pass
        with open(self.folder / "tool.log", "a") as log:
            log.write(text + "\n")

    def check(self, name, ok, detail=""):
        self.checks.append({"check": name, "ok": bool(ok), "detail": str(detail)})
        self.say(f"  {'ok  ' if ok else 'FAIL'} {name} {detail}")
        return ok

    def warn(self, text):
        self.warnings.append(text)
        self.say(f"  warning: {text}")

    async def pause(self, seconds):
        """Wait, returning False as soon as the operator stops the tool."""
        try:
            await asyncio.wait_for(self.stop.wait(), seconds)
            return False
        except asyncio.TimeoutError:
            return True


def options(doc, add):
    parser = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DATA / "debug", help="where results go")
    add(parser)
    return parser


async def _run(name, args, test, needs_stop, max_seconds):
    folder = args.out / f"{name}_{datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    stop = asyncio.Event()

    def stopped():
        if not stop.is_set():
            stop.set()

    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        asyncio.get_running_loop().add_signal_handler(number, stopped)
    report = Report(folder, stop)
    restore = False
    lock = None
    code = 1
    try:
        if needs_stop and not os.environ.get(NESTED):
            DATA.mkdir(exist_ok=True)
            lock = open(DATA / "debug.lock", "w")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                report.say("REFUSED: another debug tool is running")
                code = 2
                return code
            reason = ("a run is in progress" if run_in_progress() else
                      "a finished run is waiting for REC to be released (the Pi will then shut down)"
                      if AWAITING.exists() else None)
            if reason:
                report.say(f"REFUSED: {reason}")
                code = 2
                return code
            if service_active():
                # Starts the service again even if this tool is killed outright.
                subprocess.run(["sudo", "-n", "systemd-run", "--quiet", "--collect", "--unit=flume-restore",
                                f"--on-active={int(max_seconds + 120)}", "systemctl", "start", "flume"],
                               capture_output=True)
                restore = True
                result = systemctl("stop", "flume")
                if result.returncode:
                    report.say(f"REFUSED: cannot stop flume.service: {result.stderr.strip()}")
                    code = 2
                    return code
            else:
                report.say("flume.service was not running; it stays stopped")
        try:
            await test(args, report)
        except Exception as exc:       # a broken device must still end in a result and a restore
            report.check("ran to the end", False, f"{type(exc).__name__}: {exc}")
        code = 130 if stop.is_set() else 0 if report.checks and all(c["ok"] for c in report.checks) else 1
        return code
    finally:
        if restore:
            systemctl("start", "flume")
            if service_active():
                systemctl("stop", "flume-restore.timer")
                report.say("flume.service restored (REC is live again)")
            else:
                report.say("FLUME.SERVICE IS NOT RUNNING: sudo systemctl start flume")
        version = HERE / "VERSION"
        (folder / "result.json").write_text(json.dumps(
            {"tool": name, "result": LABELS[code], "settings": {k: str(v) for k, v in vars(args).items()},
             "checks": report.checks, "warnings": report.warnings, "values": report.values,
             "release": version.read_text().split() if version.exists() else None}, indent=2))
        report.say(f"{LABELS[code]}  {name}  ({folder})")
        if lock:
            lock.close()


def run_tool(name, doc, test, add=lambda parser: None, needs_stop=True, max_seconds=600):
    args = options(doc, add).parse_args()
    raise SystemExit(asyncio.run(_run(name, args, test, needs_stop, max_seconds)))


async def subprocess_for(report, command, seconds, log, sample=lambda: None):
    """Run a logger for `seconds` (or until stopped), calling sample() twice a second."""
    with open(log, "w") as out:
        process = await asyncio.create_subprocess_exec(
            *command, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end and process.returncode is None:
                sample()
                if not await report.pause(0.5):
                    break
        finally:
            died = process.returncode
            if died is None:
                os.killpg(process.pid, signal.SIGINT)
                try:
                    await asyncio.wait_for(process.wait(), 20)
                except asyncio.TimeoutError:
                    os.killpg(process.pid, signal.SIGKILL)
    return died


class Growth:
    """Watches a CSV and remembers the longest wait between new rows."""

    def __init__(self, path):
        self.path, self.rows, self.longest = Path(path), 0, 0.0
        self.since = time.monotonic()

    def sample(self):
        rows = max(0, len(self.path.read_text(errors="replace").splitlines()) - 1) if self.path.exists() else 0
        now = time.monotonic()
        self.longest = max(self.longest, now - self.since)
        if rows > self.rows:
            self.rows, self.since = rows, now


def esp32_port():
    import serial
    import flume_service as fs
    return serial.Serial(fs.ESP32_PORT, 115200, timeout=0, write_timeout=1, exclusive=True)


async def esp32_lines(report, port, seconds, lamp=False, send=True):
    """Yield the ESP32's lines, telling it the Pi is alive once a second (unless send is off)."""
    end, last, buffer = time.monotonic() + seconds, 0.0, b""
    while time.monotonic() < end:
        if send and time.monotonic() - last >= 1:
            port.write(b"LAMP 1\n" if lamp else b"LAMP 0\n")
            last = time.monotonic()
        buffer += port.read(port.in_waiting or 1)
        *lines, buffer = buffer.split(b"\n")
        for line in lines:
            yield line.strip().decode("ascii", "replace")
        if not await report.pause(0.05):
            return
