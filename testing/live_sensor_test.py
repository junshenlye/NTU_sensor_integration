#!/usr/bin/env python3
"""Bench test, not production: prints every reading as it arrives. The motor is never touched.

Phases: FlowTracker alone, then with camera + TD320, then with 4 cores busy. Ctrl-C stops it.
"""
import csv, os, signal, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path.home() / "production_scripts/data_collection"))
import flowtracker_ascii_test as ft  # noqa: E402
import serial  # noqa: E402

FT_PORT = "/dev/serial/by-id/usb-FTDI_US232R_FT05S3WA-if00-port0"
CODE = Path.home() / "production_scripts/data_collection"
CAMERA = ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "v4l2", "-input_format", "mjpeg",
          "-video_size", "1280x720", "-framerate", "30", "-i", "/dev/video0", "-c", "copy", "-y", "/tmp/live.mkv"]
TD320 = [sys.executable, "-u", "-B", str(CODE / "td320_collect.py"), "--output", "/tmp/live_td.csv"]
BUSY = [sys.executable, "-c", "while True: pass"]


def say(text):
    print(f"{time.strftime('%T')}  {text}", flush=True)


def read_flowtracker():
    import contextlib, io
    try:
        with serial.Serial(FT_PORT, ft.BAUDRATE, timeout=0.25, write_timeout=2, exclusive=True) as port:
            with contextlib.redirect_stdout(io.StringIO()):
                first = " ".join(ft.send_command(port, b"\r", 5, quiet=0.5))
                rows = ft.parse_sensor_rows(ft.send_command(port, "Sensors 1,5,100", 5))
    except OSError as exc:
        return False, f"PORT ERROR {exc}"
    if rows:
        return True, f"OK      temp {rows[0]['temperature_c']} C   battery {rows[0]['battery_v']} V"
    return False, "BOOTING (restarted)" if ("BOOT" in first or "FW" in first) else "SILENT"


def phase(name, commands, count):
    say(f"===== {name} =====")
    for path in ("/tmp/live_td.csv", "/tmp/live.mkv"):
        if os.path.exists(path):
            os.remove(path)
    procs = [subprocess.Popen(c, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) for c in commands]
    good, seen = 0, 1
    try:
        time.sleep(3)
        for n in range(1, count + 1):
            ok, text = read_flowtracker()
            good += ok
            say(f"FlowTracker {n:2d}/{count}  {text}")
            if os.path.exists("/tmp/live_td.csv"):
                lines = open("/tmp/live_td.csv").read().splitlines()
                for row in lines[seen:]:
                    say(f"TD320            {row[:90]}")
                seen = max(seen, len(lines))
            if CAMERA in commands:
                size = os.path.getsize("/tmp/live.mkv") / 1e6 if os.path.exists("/tmp/live.mkv") else 0
                say(f"camera           {size:.0f} MB recorded")
            time.sleep(1)
    finally:
        for p in procs:
            p.send_signal(signal.SIGINT)
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    flag = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True).stdout.strip()
    say(f"----- {name}: {good}/{count} good, Pi power flag {flag}")
    return f"{name}: {good}/{count}"


results = []
try:
    results.append(phase("FlowTracker alone", [], 6))
    results.append(phase("with camera + TD320", [CAMERA, TD320], 12))
    results.append(phase("with 4 cores busy", [BUSY] * 4, 5))
finally:
    say("SUMMARY  " + "  |  ".join(results))
