#!/usr/bin/env python3
"""Tell the ESP32 the OS state once a second, and log whatever it answers."""

import signal
import subprocess
import time

import serial

PORT = "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"


def os_state():
    # "starting", "running", "degraded", "stopping", ...
    result = subprocess.run(["systemctl", "is-system-running"],
                            capture_output=True, text=True, timeout=5)
    return result.stdout.strip() or "unknown"


def main():
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(True))
    signal.signal(signal.SIGINT, lambda *_: stop.append(True))

    # A serial error ends the script; systemd restarts it (also if the ESP32 is replugged).
    with serial.Serial(PORT, 115200, timeout=0.1, write_timeout=2, exclusive=True) as port:
        print(f"connected to {PORT}", flush=True)
        buffer = b""
        next_beat = 0.0
        while not stop:
            if time.monotonic() >= next_beat:
                port.write(f"PI {os_state()}\n".encode())
                next_beat = time.monotonic() + 1
            buffer += port.read(port.in_waiting or 1)
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                text = line.decode("ascii", "replace").strip()
                if text.startswith(("pi ", "esp32-link")):
                    print(f"esp32: {text}", flush=True)
        port.write(b"PI stopping\n")
        port.flush()
        time.sleep(0.2)


if __name__ == "__main__":
    main()
