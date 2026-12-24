#!/usr/bin/env python3
"""Exercise run_sensors.py against two simulated instruments on pseudo-terminals."""

import csv
import os
import pty
import subprocess
import sys
import tempfile
import threading
import time
import tty
from pathlib import Path

HERE = Path(__file__).resolve().parent


def fake_port():
    master, slave = pty.openpty()
    tty.setraw(slave)
    return master, os.ttyname(slave)


def fake_td320(fd):
    number = 0
    while True:
        number += 1
        os.write(fd, (
            '<Device ID="SIM"><Time>t</Time><Data><RecordNumber>%d</RecordNumber>'
            '<Point Descr="Turbidity"><Value>1.0</Value></Point></Data></Device>\r\n' % number
        ).encode())
        time.sleep(0.5)


def fake_flowtracker(fd):
    buffer = b""
    while True:
        buffer += os.read(fd, 100)
        while b"\r" in buffer:
            line, buffer = buffer.split(b"\r", 1)
            if line.startswith(b"Sensors"):
                reply = b"".join(b"%d,30.0,0,12.2,0,1,2,3,4,5\r\n" % n for n in (1, 2, 3))
                os.write(fd, reply + b"OK\r\n")
            else:
                os.write(fd, b"SIM,FlowTracker\r\nOK\r\n")


td_fd, td_port = fake_port()
ft_fd, ft_port = fake_port()
for target, fd in ((fake_td320, td_fd), (fake_flowtracker, ft_fd)):
    threading.Thread(target=target, args=(fd,), daemon=True).start()

with tempfile.TemporaryDirectory() as out:
    result = subprocess.run(
        [sys.executable, str(HERE / "run_sensors.py"), "--duration", "8", "--interval", "1",
         "--out-dir", out, "--td320-port", td_port, "--flowtracker-port", ft_port],
        capture_output=True, text=True, timeout=40,
    )
    print("\n".join(result.stdout.splitlines()[-8:]))
    counts = {}
    for name in ("td320_data.csv", "flowtracker_data.csv"):
        with open(Path(out) / name) as handle:
            counts[name] = len(list(csv.DictReader(handle)))
    print("exit", result.returncode, "rows", counts)
    ok = result.returncode == 0 and counts["td320_data.csv"] >= 10 and counts["flowtracker_data.csv"] >= 12
    print("PASS" if ok else "FAIL")
    raise SystemExit(0 if ok else 1)
