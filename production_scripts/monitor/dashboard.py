#!/usr/bin/env python3
"""The dashboard, on the laptop: http://localhost:8080

    python3 dashboard.py            Ctrl+C to stop

The Pi and the ESP32 send to it over Wi-Fi (the Pi on port 47802, the ESP32 on 47800), so it keeps
running, and keeps recording, while either of them is off. It only listens: it controls nothing.
Everything heard is also written to field_logs/<start time>.log. Only this laptop can open the page.
"""

import asyncio
import json
import time
import zlib
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOGS = HERE.parents[1] / "field_logs"
ESP32_PORT, PI_PORT, WEB_PORT = 47800, 47802, 8080
FOCUS_PORT = 8090          # debug_camera.py --focus on the Pi
FRAME_PORT = 8091          # flume_monitor.py: the latest picture of a run


class State:
    def __init__(self, log):
        self.log = log
        self.pi, self.pi_at, self.seen = {}, None, None
        self.esp, self.esp_at, self.quiet = {}, None, {"pi": True, "esp32": True}
        self.run_began = None
        self.pi_host, self.focus = None, None

    def write(self, source, text):
        if self.run_began:                       # how far into the run, as minutes:seconds
            minutes, seconds = divmod(int(time.monotonic() - self.run_began), 60)
            text = f"[run {minutes}:{seconds:02d}] {text}"
        line = f"{datetime.now():%H:%M:%S.%f}"[:12] + f"  {source:6} {text}"
        print(line, flush=True)
        self.log.write(line + "\n")
        self.log.flush()

    def from_esp32(self, data, address):
        parts = data.decode("ascii", "replace")[:200].split(" ")
        if self.quiet["esp32"]:
            self.write("esp32", f"heard on Wi-Fi from {address}")
        self.quiet["esp32"], self.esp_at = False, time.monotonic()
        if parts[0] == "EV" and len(parts) > 3:
            self.write("esp32", " ".join(parts[3:]) + f"  (boot {parts[1]}, {parts[2]} ms)")
        elif parts[0] == "HB" and len(parts) > 3:
            now = dict(p.split("=", 1) for p in parts[3:] if "=" in p)
            changed = {k: v for k, v in now.items() if k != "rssi" and self.esp.get(k) != v}
            if changed:
                self.write("esp32", " ".join(f"{k}={v}" for k, v in changed.items()))
            self.esp = {**now, "boot": parts[1]}

    def from_pi(self, data, address):
        try:
            report = json.loads(zlib.decompress(data))
            events = {(e["utc"], e["event"]): e for e in report["events"]}
        except (ValueError, KeyError, TypeError, zlib.error):
            return
        if self.quiet["pi"]:
            self.write("pi", f"heard from {address}, release {report.get('release')}")
        self.quiet["pi"] = False
        if self.seen is not None:
            for key in sorted(events.keys() - self.seen):
                e = events[key]
                if e["source"] == "pi":
                    if e["event"] == "start_requested":
                        self.run_began = time.monotonic()
                    self.write("pi", f"{e['event']} " + " ".join(map(str, e["detail"].values())))
                    if e["event"] == "end":
                        self.run_began = None
        self.seen = (self.seen or set()) | events.keys()
        self.pi, self.pi_at, self.pi_host = report, time.monotonic(), address

    def status(self):
        now = time.monotonic()
        return {**self.pi,
                "pi_age": None if self.pi_at is None else round(now - self.pi_at),
                "focus": self.focus,
                "wifi": None if self.esp_at is None else {**self.esp, "age": round(now - self.esp_at)}}

    async def fetch(self, port, path):
        """One small request to the Pi: the reply's body, or None."""
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(self.pi_host, port), 2)
            writer.write(f"GET {path} HTTP/1.1\r\n\r\n".encode())
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
            body = await asyncio.wait_for(reader.read(), 2) if b" 200 " in head else None
            writer.close()
            return body
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return None

    async def look_for_camera(self):
        """The focus tool's live view if it is running, otherwise the latest picture of a run."""
        while True:
            found = None
            if self.pi_host:
                detail = await self.fetch(FOCUS_PORT, "/detail")
                if detail is not None:
                    found = {"url": "/camera/stream", "live": True,
                             "note": "focus view: " + detail.decode("ascii", "replace")[:80]}
                elif (self.pi.get("session") or {}).get("outcome") == "running":
                    found = {"url": "/camera/frame.jpg", "live": False,
                             "note": "recording now, a new picture every 2 s"}
            self.focus = found
            await asyncio.sleep(2)

    async def watch(self):
        """Notes when either side stops sending."""
        while True:
            for name, at, limit in (("pi", self.pi_at, 10), ("esp32", self.esp_at, 5)):
                if not self.quiet[name] and time.monotonic() - at > limit:
                    self.quiet[name] = True
                    if name == "esp32":
                        self.esp = {}
                    self.write(name, "silent (power off, halted or off the network)")
            await asyncio.sleep(1)


class Listener(asyncio.DatagramProtocol):
    def __init__(self, receive):
        self.receive = receive

    def datagram_received(self, data, address):
        self.receive(data, address[0])


async def pass_camera(state, path, writer):
    """Hand the Pi's picture on, so the browser only ever talks to this laptop.

    (A browser without macOS "Local Network" permission cannot fetch from the Pi itself.)
    """
    port, wanted = (FOCUS_PORT, "/stream") if path == b"/camera/stream" else (FRAME_PORT, "/frame.jpg")
    if not state.pi_host:
        return
    try:
        pi_reader, pi_writer = await asyncio.wait_for(asyncio.open_connection(state.pi_host, port), 3)
    except (OSError, asyncio.TimeoutError):
        return
    try:
        pi_writer.write(f"GET {wanted} HTTP/1.1\r\n\r\n".encode())
        while chunk := await asyncio.wait_for(pi_reader.read(65536), 5):
            writer.write(chunk)
            await writer.drain()
    finally:
        pi_writer.close()


async def serve_page(state, reader, writer):
    try:
        request = (await asyncio.wait_for(reader.readline(), 5)).split()
        while (await asyncio.wait_for(reader.readline(), 5)).strip():
            pass
        path = request[1] if len(request) > 1 and request[0] == b"GET" else b""
        path = path.split(b"?")[0]
        if path in (b"/camera/stream", b"/camera/frame.jpg"):
            await pass_camera(state, path, writer)
            return
        if path == b"/":
            code, kind, body = "200 OK", "text/html", (HERE / "monitor.html").read_bytes()
        elif path == b"/status":
            code, kind, body = "200 OK", "application/json", json.dumps(state.status()).encode()
        else:
            code, kind, body = "404 Not Found", "text/plain", b"not found"
        writer.write(f"HTTP/1.1 {code}\r\nContent-Type: {kind}; charset=utf-8\r\n"
                     f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                     f"Connection: close\r\n\r\n".encode() + body)
        await writer.drain()
    except (asyncio.TimeoutError, ConnectionError):
        pass
    finally:
        writer.close()


async def main():
    LOGS.mkdir(exist_ok=True)
    (LOGS / ".gitignore").write_text("*\n")
    path = LOGS / f"{datetime.now():%Y%m%d_%H%M%S}.log"
    with open(path, "w") as log:
        state = State(log)
        loop = asyncio.get_running_loop()
        for port, receive in ((ESP32_PORT, state.from_esp32), (PI_PORT, state.from_pi)):
            await loop.create_datagram_endpoint(lambda r=receive: Listener(r),
                                                local_addr=("0.0.0.0", port))
        async with await asyncio.start_server(lambda r, w: serve_page(state, r, w), "127.0.0.1", WEB_PORT):
            state.write("laptop", f"dashboard at http://localhost:{WEB_PORT}, recording to {path}")
            await asyncio.gather(state.watch(), state.look_for_camera())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
