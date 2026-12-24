#!/usr/bin/env python3
"""Runs on the laptop. One timeline of a whole session, from switch-on to switch-off.

    python3 field_recorder.py [pi-address]        default locke.local; Ctrl+C to stop

The ESP32 broadcasts over Wi-Fi as soon as it has power, before the Pi has booted. Once the Pi's
monitor answers, its events are added. Everything goes to field_logs/<start time>.log.
The laptop must be on the same network. It only listens and reads; it controls nothing.
"""

import asyncio
import json
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

PORT = 47800
FOLDER = Path(__file__).resolve().parents[2] / "field_logs"


class Recorder(asyncio.DatagramProtocol):
    def __init__(self, log):
        self.log, self.state, self.heard = log, None, None

    def write(self, source, text):
        line = f"{datetime.now():%H:%M:%S.%f}"[:12] + f"  {source:6} {text}"
        print(line, flush=True)
        self.log.write(line + "\n")
        self.log.flush()

    def datagram_received(self, data, address):
        text = data.decode("ascii", "replace")[:200]
        parts = text.split(" ")
        if self.heard is None:
            self.write("esp32", f"heard on Wi-Fi from {address[0]}")
        self.heard = time.monotonic()
        if text.startswith("EV "):
            self.write("esp32", " ".join(parts[3:]) + f"  (boot {parts[1]}, {parts[2]} ms)")
        elif text.startswith("HB "):
            state = " ".join(p for p in parts[3:] if not p.startswith("rssi"))
            if state != self.state:          # only changes, not every second
                self.state = state
                self.write("esp32", state)


async def watch(recorder, url):
    seen, online = set(), None
    while True:
        try:
            reply = await asyncio.to_thread(urllib.request.urlopen, url, None, 4)
            status = json.loads(reply.read())
            if online is not True:
                recorder.write("pi", f"online, release {status['release']}")
                seen = {(e["utc"], e["event"]) for e in status["events"]} if online is None else seen
                online = True
            for e in reversed(status["events"]):
                key = (e["utc"], e["event"])
                if key not in seen and e["source"] == "pi":
                    recorder.write("pi", f"{e['event']} " + " ".join(map(str, e["detail"].values())))
                seen.add(key)
        except (OSError, ValueError, KeyError):
            if online is not False:
                recorder.write("pi", "not answering (off, booting or off the network)")
                online = False
        if recorder.heard and time.monotonic() - recorder.heard > 5:
            recorder.write("esp32", "silent (power off, or Wi-Fi lost)")
            recorder.heard, recorder.state = None, None
        await asyncio.sleep(1)


async def main():
    pi = sys.argv[1] if len(sys.argv) > 1 else "locke.local"
    FOLDER.mkdir(exist_ok=True)
    (FOLDER / ".gitignore").write_text("*\n")
    path = FOLDER / f"{datetime.now():%Y%m%d_%H%M%S}.log"
    with open(path, "w") as log:
        recorder = Recorder(log)
        await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: recorder, local_addr=("0.0.0.0", PORT))
        recorder.write("laptop", f"recording to {path}")
        await watch(recorder, f"http://{pi}:8080/status")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
