#!/usr/bin/env python3
"""Turn the LED ring on (or off). Run on the Pi:

    python3 test_light.py            white, brightness 100
    python3 test_light.py 60         white, brightness 60
    python3 test_light.py 60 0 255 0 green at brightness 60
    python3 test_light.py off        turn the ring off

The ring keeps its color after the script ends. Needs the compiled driver ~/ring-test/ringdrv (built from ringdrv.c).
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DRIVER = os.path.join(HERE, "ring-test", "ringdrv")  # the compiled driver lives in ~/ring-test
if not os.path.exists(DRIVER):
    DRIVER = os.path.join(HERE, "ringdrv")


def run(args, brightness):
    env = dict(os.environ, RING_BRIGHT=str(brightness))
    cmd = [DRIVER] + args
    if os.geteuid() != 0:
        cmd = ["sudo", "-E"] + cmd  # the driver needs real-time priority for steady timing
    subprocess.run(cmd, env=env, check=True, stderr=subprocess.DEVNULL)


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "off":
        run(["off"], 0)
        print("ring off")
        return
    brightness = int(argv[0]) if len(argv) >= 1 else 100
    r, g, b = (int(x) for x in argv[1:4]) if len(argv) >= 4 else (255, 255, 255)
    run(["set", str(r), str(g), str(b)], brightness)
    print(f"ring on (brightness {brightness}, color {r} {g} {b})")


if __name__ == "__main__":
    main()
