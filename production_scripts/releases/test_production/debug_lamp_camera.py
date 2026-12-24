#!/usr/bin/env python3
"""Is the picture usable with the lamp on? Takes one with it off and one with it on."""

import re
import subprocess

from debug_camera import CAMERA
from debug_common import esp32_lines, esp32_port, run_tool


def add(parser):
    parser.add_argument("--settle", type=float, default=3, help="seconds for the camera to adjust")
    parser.add_argument("--min-brightness", type=float, default=40)
    parser.add_argument("--max-brightness", type=float, default=215)
    parser.add_argument("--min-change", type=float, default=10)


def picture(path, settle):
    """One still after the exposure has settled, and its average brightness (0 to 255)."""
    subprocess.run(CAMERA[:-2] + ["-ss", str(settle), "-frames:v", "1", "-y", str(path)], timeout=settle + 20)
    stats = subprocess.run(["ffmpeg", "-nostdin", "-i", str(path), "-vf", "signalstats,metadata=print",
                            "-f", "null", "-"], capture_output=True, text=True).stderr
    found = re.search(r"YAVG=([\d.]+)", stats)
    return float(found.group(1)) if found else None


async def test(args, report):
    light = {}
    with esp32_port() as port:
        for name, lamp in (("lamp_off", False), ("lamp_on", True)):
            async for _ in esp32_lines(report, port, 2, lamp):
                pass
            # The lamp goes off 5 s after the last command: send a fresh one and be quick.
            port.write(b"LAMP 1\n" if lamp else b"LAMP 0\n")
            light[name] = picture(report.folder / f"{name}.jpg", min(args.settle, 3))
    if not report.check("both pictures taken", None not in light.values(), light):
        return
    on, off = light["lamp_on"], light["lamp_off"]
    report.check("brightness in range with lamp on", args.min_brightness <= on <= args.max_brightness, f"{on:.0f}")
    report.check("lamp changes the picture", abs(on - off) >= args.min_change, f"off {off:.0f}, on {on:.0f}")
    report.say("  open lamp_on.jpg: numbers do not catch blur, glare or a wrong angle")


if __name__ == "__main__":
    run_tool("debug_lamp_camera", __doc__, test, add)
