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


class State:
    def __init__(self, log):
        self.log = log
        self.pi, self.pi_at, self.seen = {}, None, None
        self.esp, self.esp_at, self.quiet = {}, None, {"pi": True, "esp32": True}
        self.run_began = None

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
        self.pi, self.pi_at = report, time.monotonic()

    def status(self):
        now = time.monotonic()
        return {**self.pi,
                "pi_age": None if self.pi_at is None else round(now - self.pi_at),
                "wifi": None if self.esp_at is None else {**self.esp, "age": round(now - self.esp_at)}}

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


async def serve_page(state, reader, writer):
    try:
        request = (await asyncio.wait_for(reader.readline(), 5)).split()
        while (await asyncio.wait_for(reader.readline(), 5)).strip():
            pass
        path = request[1] if len(request) > 1 and request[0] == b"GET" else b""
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
            await state.watch()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
