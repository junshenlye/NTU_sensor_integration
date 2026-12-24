#!/usr/bin/env python3
"""Runs on the Pi and sends its status to the dashboard on the laptop (dashboard.py), every 2 s.

It broadcasts on the local network, so neither side needs the other's address. It only reads the
event log, the session files and the system state: it never opens a serial port or the camera. The one thing it answers is a request for the latest
picture of a run (port 8091).
"""

import asyncio
import csv
import json
import math
import shutil
import socket
import subprocess
import sys
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 47802
FRAME_PORT = 8091          # http: the newest camera picture, only while a run is recording
ROOTS = [Path.home() / "flume_data", Path.home() / "flume_data" / "production"]
PORTS = {
    "ESP32": "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0",
    "Turbidity (TD320)": "/dev/serial/by-id/usb-Prolific_Technology_Inc._USB-Serial_Controller_EHEHb14C705-if00-port0",
    "FlowTracker": "/dev/serial/by-id/usb-FTDI_US232R_FT05S3WA-if00-port0",
    "Camera": "/dev/video0",
    "Motor driver": "/dev/serial/by-id/usb-Silicon_Labs_USB_to_RS-485_Converter_VCS08_7e8e3f465776ee11ba5e719db16f70a1-if00-port0",
}


def tail(path, lines, chunk=200_000):
    """The last complete lines of a file that may be growing."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - chunk))
            return handle.read().decode("utf-8", "replace").split("\n")[:-1][-lines:]
    except OSError:
        return []


def table(path):
    """All complete CSV rows as dicts."""
    try:
        with open(path, errors="replace") as handle:
            return [r for r in csv.DictReader(handle) if None not in r.values()]
    except (OSError, csv.Error):  # a power cut can leave NUL bytes in a file
        return []


def series(rows, field, points=300):
    """[seconds since 1970, value] pairs, thinned to about `points`, always with the newest."""
    out = []
    for row in rows:
        try:
            when = datetime.fromisoformat(row["received_utc"]).timestamp()
        except (KeyError, ValueError):
            continue
        value = number(row.get(field))
        if value is not None:
            out.append([round(when, 1), value])
    step = max(1, math.ceil(len(out) / points))
    return out[::-1][::step][::-1]


def age(stamp):
    try:
        return round((datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds())
    except (TypeError, ValueError):
        return None


def run(command):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def read(path, default=""):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return default


def number(text):
    try:
        value = float(text)
        return value if math.isfinite(value) else None  # NaN would make /status invalid JSON
    except (TypeError, ValueError):
        return None


def events_of(root):
    out = []
    for line in tail(root / "system_events.jsonl", 600):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            out.append({**event, **{k: str(event.get(k) or "") for k in ("utc", "source", "event")}})
    return out


def esp32_state(events):
    state = {"link": "unknown", "button": "unknown", "lamp": "unknown", "boot": "?"}
    for e in events:
        name = e.get("event", "")
        if name in ("esp32_connected", "esp32_link_lost"):
            state["link"] = "connected" if name == "esp32_connected" else "LOST"
        if e.get("source") == "esp32":
            state["boot"] = e.get("esp32_boot", "?")
            if name.startswith("button latched"):
                state["button"] = "latched"
            elif name.startswith("button released"):
                state["button"] = "released"
            elif name.startswith("lamp "):
                state["lamp"] = name.split()[1]
    return state


def session(root):
    folders = sorted((root / "sessions").glob("S[0-9]*"))
    if not folders:
        return None
    folder = folders[-1]
    try:
        summary = json.loads(read(folder / "summary.json") or "null")
    except ValueError:
        summary = None
    outcome = "running" if summary is None else \
        str(summary.get("outcome", "unknown") if isinstance(summary, dict) else "unknown")
    motor = table(folder / "motor.csv")
    out = {"name": folder.name, "outcome": outcome,
           "motor_now": motor[-1] if motor else None, "sensors": {},
           "series": {"target_rpm": series(motor, "target_rpm"), "actual_rpm": series(motor, "actual_rpm")}}
    for name, fields in (("td320", {"turbidity_ftu": "turbidity", "temperature_deg_c": "water_c"}),
                         ("flowtracker", {"temperature_c": "tracker_c", "battery_v": "tracker_v"})):
        rows = table(folder / f"{name}.csv")
        out["sensors"][name] = {
            "rows": len(rows), "age_s": age(rows[-1].get("received_utc")) if rows else None,
            "values": {f: number(rows[-1].get(f)) for f in fields} if rows else {}}
        out["series"].update({key: series(rows, field) for field, key in fields.items()})
    out["sensors"]["flowtracker"]["boot_screens"] = read(folder / "flowtracker.log").count("YBOOT")
    videos = list((folder / "camera").glob("*.mkv"))
    out["sensors"]["camera"] = {
        "megabytes": round(sum(v.stat().st_size for v in videos) / 1e6, 1),
        "age_s": round(time.time() - max(v.stat().st_mtime for v in videos)) if videos else None}
    return out


def status():
    def changed(root):
        try:
            return (root / "system_events.jsonl").stat().st_mtime
        except OSError:
            return 0
    root = max(ROOTS, key=changed)
    events = events_of(root)
    service = dict(line.split("=", 1) for line in run(
        ["systemctl", "show", "flume", "-p", "ActiveState", "-p", "SubState", "-p", "NRestarts"]
    ).splitlines() if "=" in line)
    throttled = run(["vcgencmd", "get_throttled"]).partition("=")[2]
    temperature = number(read("/sys/class/thermal/thermal_zone0/temp"))
    return {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pi": {"uptime_s": int(float(read("/proc/uptime", "0 0").split()[0])),
               "temp_c": round(temperature / 1000, 1) if temperature else None,
               "throttled": throttled,
               "free_gb": round(shutil.disk_usage(Path.home()).free / 1e9, 1)},
        "service": service,
        "release": (read(HERE / "VERSION") or "not installed from a release").replace("\n", " "),
        "ports": {name: Path(path).exists() for name, path in PORTS.items()},
        "esp32": esp32_state(events),
        "data_dir": str(root),
        "session": session(root),
        "events": [{"utc": e.get("utc", ""), "source": e.get("source", ""), "event": e.get("event", ""),
                    "detail": {k: v for k, v in e.items() if k in
                               ("recorder", "stage", "target_rpm", "outcome", "problems", "by", "error")}}
                   for e in events[-40:]][::-1],
        "journal": run(["journalctl", "-u", "flume", "-n", "40", "--no-pager"]).splitlines()[-40:],
        "files": sorted(p.name for p in HERE.iterdir() if p.is_file()),
    }


def last_frame(data):
    """The last whole JPEG in a stretch of the video file, or None."""
    end = data.rfind(b"\xff\xd9")
    start = data.rfind(b"\xff\xd8", 0, max(end, 0))
    return data[start:end + 2] if end >= 0 and start >= 0 else None


def newest_picture():
    """Cut from the end of the video being recorded, so the camera and recorder are not touched."""
    videos = [v for root in ROOTS for v in root.glob("sessions/S*/camera/*.mkv")]
    if not videos:
        return None
    newest = max(videos, key=lambda v: v.stat().st_mtime)
    if time.time() - newest.stat().st_mtime > 10:
        return None
    with open(newest, "rb") as video:
        video.seek(max(0, newest.stat().st_size - 800_000))
        return last_frame(video.read())


async def serve_picture(reader, writer):
    try:
        while (await asyncio.wait_for(reader.readline(), 5)).strip():
            pass
        frame = newest_picture()
        status_line, kind, body = ("200 OK", "image/jpeg", frame) if frame else \
            ("404 Not Found", "text/plain", b"not recording")
        writer.write(f"HTTP/1.1 {status_line}\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n"
                     f"Cache-Control: no-store\r\nConnection: close\r\n\r\n".encode() + body)
        await writer.drain()
    except (asyncio.TimeoutError, OSError):
        pass
    finally:
        writer.close()


async def main():
    target = sys.argv[1] if len(sys.argv) > 1 else "255.255.255.255"
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65_535)
    failing = False
    await asyncio.start_server(serve_picture, "0.0.0.0", FRAME_PORT)
    print(f"sending status to {target} port {PORT}", flush=True)
    while True:
        report = status()
        packet = zlib.compress(json.dumps(report).encode())
        if len(packet) > 60_000:          # one datagram is the limit
            packet = zlib.compress(json.dumps({**report, "journal": [], "events": []}).encode())
        try:
            sock.sendto(packet, (target, PORT))
            failing = False
        except OSError as exc:            # no network yet: try again
            if not failing:
                print(f"cannot send: {exc}", flush=True)
            failing = True
        await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
