#!/usr/bin/env python3
"""LED ring: on, off, on again, then silence to prove the ESP32 switches it off by itself."""

import sys
import time

from debug_common import esp32_lines, esp32_port, run_tool


def add(parser):
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--no-ask", action="store_true", help="do not ask whether the ring lit up")


async def test(args, report):
    seen = []

    async def watch(port, seconds, lamp=False, send=True):
        start = time.monotonic()
        async for line in esp32_lines(report, port, seconds, lamp, send):
            if line.startswith("EV "):
                text = line.split(" ", 3)[-1]
                seen.append((text, time.monotonic() - start))
                report.say(f"  esp32: {text}")

    with esp32_port() as port:
        await watch(port, 2)
        report.say("lamp ON")
        await watch(port, args.seconds, lamp=True)
        report.check("ESP32 reported lamp on", any(t == "lamp on" for t, _ in seen))
        report.say("lamp OFF")
        seen.clear()
        await watch(port, 2)
        report.check("ESP32 reported lamp off", any(t == "lamp off" for t, _ in seen))
        await watch(port, 3, lamp=True)
        report.say("going silent: the lamp should go off by itself")
        seen.clear()
        await watch(port, 7, send=False)
        off = [after for t, after in seen if t == "lamp off"]
        report.check("off by itself after silence", off and 3 <= off[0] <= 6.5,
                     f"after {off[0]:.1f} s" if off else "it stayed on")
    if not args.no_ask and sys.stdin.isatty() and not report.stop.is_set():
        answer = input("Did the whole ring light up white? [y/n] ")
        report.check("operator saw the ring light", answer.strip().lower().startswith("y"), answer)
    else:
        report.warn("the light itself was not confirmed by eye")


if __name__ == "__main__":
    run_tool("debug_lamp", __doc__, test, add)
