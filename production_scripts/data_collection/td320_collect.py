#!/usr/bin/env python3
"""Collect TD320 XML data from a serial port and write it to CSV."""

import argparse
import csv
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import serial


DEFAULT_PORT = (
    "/dev/serial/by-id/"
    "usb-Prolific_Technology_Inc._USB-Serial_Controller_EHEHb14C705-if00-port0"
)
BAUDRATE = 9600
SILENCE_WARNING_SECONDS = 15
FRAME_END = b"</Device>"
FRAME_START = re.compile(br"<Device\b")

CSV_FIELDS = [
    "received_utc",
    "sensor_time",
    "record_number",
    "sensor_id",
    "turbidity_ftu",
    "tss_mg_l",
    "temperature_deg_c",
    "txc_amp_mv",
    "c1_amp_mv",
    "c2_amp_mv",
    "raw_temp_mv",
    "used_range",
    "status_code",
]


def local_name(tag):
    """Return an XML tag name without an optional namespace."""
    return tag.rsplit("}", 1)[-1]


def child_text(element, name, default=""):
    for child in element.iter():
        if local_name(child.tag) == name and child.text is not None:
            return child.text.strip()
    return default


def parse_frame(frame):
    root = ET.fromstring(frame)
    data = next((e for e in root.iter() if local_name(e.tag) == "Data"), None)
    if data is None:
        raise ValueError("XML frame has no Data element")

    row = {field: "" for field in CSV_FIELDS}
    row["received_utc"] = datetime.now(timezone.utc).isoformat()
    row["sensor_time"] = child_text(root, "Time")
    row["record_number"] = child_text(data, "RecordNumber")
    row["sensor_id"] = root.attrib.get("ID", "")
    row["status_code"] = child_text(root, "StatusCode")

    point_columns = {
        "Turbidity": "turbidity_ftu",
        "TSS": "tss_mg_l",
        "Temperature": "temperature_deg_c",
        "TXCAmp": "txc_amp_mv",
        "C1Amp": "c1_amp_mv",
        "C2Amp": "c2_amp_mv",
        "RawTemp": "raw_temp_mv",
        "UsedRange": "used_range",
    }
    for point in data.iter():
        if local_name(point.tag) != "Point":
            continue
        column = point_columns.get(point.attrib.get("Descr"))
        if column:
            row[column] = child_text(point, "Value")

    return row


def open_with_retry(attempts=10, delay=2, **settings):
    """Open a serial port, retrying the brief USB I/O errors these adapters throw."""
    for attempt in range(1, attempts + 1):
        try:
            return serial.Serial(**settings)
        except OSError as exc:
            if attempt == attempts:
                raise serial.SerialException(f"could not open port after {attempts} tries: {exc}")
            print(f"Port open failed ({exc}); retry {attempt}/{attempts - 1}", file=sys.stderr)
            time.sleep(delay)


def collect(port, output, duration):
    settings = dict(
        port=port,
        baudrate=BAUDRATE,
        bytesize=serial.EIGHTBITS,
        parity=serial.PARITY_NONE,
        stopbits=serial.STOPBITS_ONE,
        xonxoff=True,
        rtscts=False,
        dsrdtr=False,
        timeout=0.5,
        exclusive=True,
    )

    print(f"Opening {port} at {BAUDRATE} 8N1 with XON/XOFF")
    print(f"Writing CSV to {output}")

    started = time.monotonic()
    buffer = bytearray()
    records = 0
    errors = 0
    last_data = started

    with open_with_retry(**settings) as sensor, open(output, "a", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        if csv_file.tell() == 0:
            writer.writeheader()

        while duration is None or time.monotonic() - started < duration:
            chunk = sensor.read(sensor.in_waiting or 1)
            if chunk:
                buffer.extend(chunk)
                last_data = time.monotonic()
            elif time.monotonic() - last_data >= SILENCE_WARNING_SECONDS:
                print(
                    f"No data for {SILENCE_WARNING_SECONDS} s; "
                    "check instrument power and cable",
                    file=sys.stderr,
                )
                last_data = time.monotonic()

            while True:
                start = FRAME_START.search(buffer)
                if start is None:
                    # Keep a short suffix in case <Device is split across reads.
                    del buffer[:-7]
                    break

                end = buffer.find(FRAME_END, start.start())
                if end < 0:
                    if start.start() > 0:
                        del buffer[: start.start()]
                    break

                frame_end = end + len(FRAME_END)
                frame = bytes(buffer[start.start() : frame_end])
                del buffer[:frame_end]

                try:
                    row = parse_frame(frame)
                except (ET.ParseError, ValueError) as exc:
                    errors += 1
                    print(f"Skipping malformed frame: {exc}", file=sys.stderr)
                    continue

                writer.writerow(row)
                csv_file.flush()
                records += 1
                print(
                    f"record={row['record_number']} "
                    f"turbidity={row['turbidity_ftu']} FTU "
                    f"temperature={row['temperature_deg_c']} C"
                )

    print(f"Finished: {records} records written; {errors} malformed frames skipped")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=DEFAULT_PORT)
    parser.add_argument("--output", default="td320_data.csv")
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="collection time in seconds; omit to run until Ctrl-C",
    )
    args = parser.parse_args()

    try:
        collect(args.port, args.output, args.duration)
    except KeyboardInterrupt:
        print("\nStopped by user")
    except serial.SerialException as exc:
        print(f"Serial error: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
