#!/usr/bin/env python3
"""Read-only Linux ASCII test for an ADV/Flowtracker sensor."""

import argparse
import csv
import re
import sys
import time
from datetime import datetime, timezone

import serial


BAUDRATE = 230400
DEFAULT_PORT = "/dev/ttyUSB0"
SYSTEM_FIELDS = ("type", "subtype", "version", "serial_number")
SENSOR_FIELDS = (
    "sample_number", "temperature_c", "pressure_dbar", "battery_v",
    "external_v", "pitch_deg", "roll_deg", "ax_counts", "ay_counts",
    "az_counts",
)
SENSOR_RE = re.compile(r"^\s*(\d+)\s*,")


def read_until_ok(port, timeout):
    """Read CR/LF-delimited response lines until the device returns OK."""
    lines = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        raw = port.read_until(b"\r")
        if not raw:
            continue
        for part in raw.replace(b"\n", b"\r").split(b"\r"):
            text = part.decode("ascii", errors="replace").strip()
            if not text:
                continue
            lines.append(text)
            if text == "OK":
                return lines
    return lines


def send_command(port, command, timeout, label=None):
    """Send an ASCII command with the ADV-required CR terminator."""
    port.reset_input_buffer()
    packet = command if isinstance(command, bytes) else command.encode("ascii") + b"\r"
    print(f"TX {packet!r}")
    port.write(packet)
    port.flush()
    lines = read_until_ok(port, timeout)
    print("RX:")
    for line in lines:
        print(f"  {line}")
    return lines


def parse_sensor_rows(lines):
    rows = []
    for line in lines:
        if not SENSOR_RE.match(line):
            continue
        values = [value.strip() for value in line.split(",")]
        if len(values) < len(SENSOR_FIELDS):
            continue
        rows.append(dict(zip(SENSOR_FIELDS, values[: len(SENSOR_FIELDS)])))
    return rows


def collect(args):
    print(f"Opening {args.port} at {BAUDRATE} baud, 8N1")
    with serial.Serial(
        port=args.port,
        baudrate=BAUDRATE,
        bytesize=serial.EIGHTBITS,
        parity=serial.PARITY_NONE,
        stopbits=serial.STOPBITS_ONE,
        xonxoff=False,
        rtscts=False,
        dsrdtr=False,
        timeout=0.25,
        write_timeout=2,
    ) as port:
        # The reference specifies a bare CR for the System identification response.
        system_lines = send_command(port, b"\r", args.timeout, label="System")
        system_text = " ".join(system_lines)
        if not system_lines:
            raise RuntimeError("No response to System; check wiring, port, and baud rate")

        command = f"Sensors {args.samples},{args.sampling_rate},{args.delay_ms}"
        sensor_lines = send_command(port, command, args.timeout)
        rows = parse_sensor_rows(sensor_lines)
        if not rows:
            raise RuntimeError("No sensor data rows received from Sensors command")

        if args.output:
            with open(args.output, "w", newline="") as csv_file:
                fields = ["received_utc", *SENSOR_FIELDS]
                writer = csv.DictWriter(csv_file, fieldnames=fields)
                writer.writeheader()
                for row in rows:
                    writer.writerow({
                        "received_utc": datetime.now(timezone.utc).isoformat(),
                        **row,
                    })
            print(f"Wrote {len(rows)} sensor rows to {args.output}")

        print(f"Validated: System response received; {len(rows)} sensor rows parsed")
        print(f"System response: {system_text}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=DEFAULT_PORT)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--sampling-rate", type=int, default=5)
    parser.add_argument("--delay-ms", type=int, default=100)
    parser.add_argument("--timeout", type=float, default=15)
    parser.add_argument("--output", default="flowtracker_data.csv")
    args = parser.parse_args()
    try:
        collect(args)
    except (serial.SerialException, RuntimeError) as exc:
        print(f"TEST FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
