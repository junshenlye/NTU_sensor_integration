#!/usr/bin/env python3
"""Guarded AZD-KD Modbus RTU speed staircase test."""

from __future__ import annotations

import signal
import struct
import sys
import time

import serial


PORT = "/dev/serial/by-id/usb-Silicon_Labs_USB_to_RS-485_Converter_VCS08_7e8e3f465776ee11ba5e719db16f70a1-if00-port0"
SLAVE = 1
BAUD = 115200
STEP_SECONDS = 2.0
SPEEDS_HZ = (500, 1000, 1500, 1000, 500)
CHANGE_RATE = 1000  # 1.0 kHz/s with the default rate unit.
STOP_DECEL = 1000   # 1.0 kHz/s with the default rate unit.
CURRENT_PERMILLE = 300  # 30% rated current for this unloaded test.


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def frame(payload: bytes) -> bytes:
    crc = crc16(payload)
    return payload + bytes((crc & 0xFF, crc >> 8))


class ModbusError(RuntimeError):
    pass


class AZD:
    def __init__(self) -> None:
        self.serial = serial.Serial(
            PORT,
            BAUD,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_EVEN,
            stopbits=serial.STOPBITS_ONE,
            timeout=0.6,
            write_timeout=0.6,
            exclusive=True,  # a second motor script must not share the Modbus line
        )

    def close(self) -> None:
        self.serial.close()

    def exchange(self, request: bytes, expected_length: int) -> bytes:
        self.serial.reset_input_buffer()
        time.sleep(0.01)
        self.serial.write(frame(request))
        self.serial.flush()
        response = self.serial.read(expected_length)
        if len(response) != expected_length:
            raise ModbusError(
                f"short/no response: expected {expected_length} bytes, got {len(response)}"
            )
        if crc16(response[:-2]) != int.from_bytes(response[-2:], "little"):
            raise ModbusError("invalid response CRC")
        if response[0] != SLAVE:
            raise ModbusError(f"unexpected slave address {response[0]}")
        if response[1] & 0x80:
            raise ModbusError(
                f"Modbus exception for function {response[1] & 0x7F:#x}: {response[2]:#x}"
            )
        return response

    def read_u32(self, address: int) -> int:
        request = struct.pack(">BBHH", SLAVE, 0x03, address, 2)
        response = self.exchange(request, 9)
        if response[1:3] != bytes((0x03, 0x04)):
            raise ModbusError(f"unexpected read response: {response.hex(' ')}")
        return int.from_bytes(response[3:7], "big", signed=False)

    def read_i32(self, address: int) -> int:
        value = self.read_u32(address)
        return value - (1 << 32) if value & 0x80000000 else value

    def write_registers(self, address: int, words: list[int]) -> None:
        body = struct.pack(">BBHHB", SLAVE, 0x10, address, len(words), len(words) * 2)
        body += struct.pack(">" + "H" * len(words), *words)
        response = self.exchange(body, 8)
        expected = struct.pack(">BBHH", SLAVE, 0x10, address, len(words))
        if response[:-2] != expected:
            raise ModbusError(f"unexpected write response: {response.hex(' ')}")

    @staticmethod
    def words32(value: int) -> list[int]:
        value &= 0xFFFFFFFF
        return [(value >> 16) & 0xFFFF, value & 0xFFFF]

    def set_speed(self, speed_hz: int) -> None:
        # Direct data operation, registers 0x0058 through 0x0067.
        words: list[int] = []
        for value in (
            0,                 # Operation data number 0
            7,                 # Continuous operation (position control)
            0,                 # Position unused for continuous operation
            speed_hz,
            CHANGE_RATE,
            STOP_DECEL,
            CURRENT_PERMILLE,
            1,                 # Trigger: reflect all data
        ):
            words.extend(self.words32(value))
        self.write_registers(0x0058, words)

    def snapshot(self) -> tuple[int, int, int, int]:
        alarm = self.read_u32(0x0080)
        outputs = self.read_u32(0x007E)
        command_hz = self.read_i32(0x00CA)
        feedback_hz = self.read_i32(0x00D0)
        return alarm, outputs, command_hz, feedback_hz


def say(*args, **kwargs) -> None:
    """print() that cannot interrupt a stop if the terminal or SSH session is gone."""
    try:
        print(*args, **kwargs)
    except (OSError, ValueError):
        pass


def safety_stop(drive: AZD, attempts: int = 5) -> bool:
    """Command 0 Hz until the driver confirms the motor is stopped."""
    last: object = "no attempt made"
    for _ in range(attempts):
        try:
            drive.set_speed(0)
        except Exception as exc:  # The command may still have arrived; verify below.
            last = exc
        time.sleep(1.5)
        try:
            _alarm, _outputs, command, feedback = drive.snapshot()
        except Exception as exc:
            last = exc
            continue
        if command == 0 and feedback == 0:
            say("SAFETY STOP confirmed: motor is at 0Hz", flush=True)
            return True
        last = f"still moving: command={command}Hz feedback={feedback}Hz"
    say(f"SAFETY STOP FAILED: {last}; CUT DRIVER POWER", file=sys.stderr, flush=True)
    return False


def main() -> int:
    drive = AZD()
    stop_requested = False

    def request_stop(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True
        say(f"STOP requested by signal {signum}", flush=True)

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGHUP, request_stop)  # SSH session or terminal closed

    started = False
    try:
        alarm, outputs, command, feedback = drive.snapshot()
        ready = bool(outputs & 0x20)
        alarm_output = bool(outputs & 0x80)
        say(
            f"PRECHECK alarm=0x{alarm:08X} ready={ready} "
            f"alarm_output={alarm_output} command={command}Hz feedback={feedback}Hz",
            flush=True,
        )
        if alarm != 0 or alarm_output or not ready:
            raise ModbusError("driver is not in a safe READY/no-alarm state")

        for index, speed in enumerate(SPEEDS_HZ, start=1):
            if stop_requested:
                raise KeyboardInterrupt
            say(f"STAGE {index}/5: command {speed}Hz for {STEP_SECONDS:.1f}s", flush=True)
            # Set first: the command can reach the driver even if its reply is lost.
            started = True
            drive.set_speed(speed)
            time.sleep(0.8)
            alarm, outputs, command, feedback = drive.snapshot()
            say(
                f"MONITOR alarm=0x{alarm:08X} outputs=0x{outputs:08X} "
                f"command={command}Hz feedback={feedback}Hz "
                f"supply={drive.read_u32(0x0148) / 10:.1f}V",
                flush=True,
            )
            if alarm != 0 or outputs & 0x80:
                raise ModbusError("driver reported an alarm during motion")
            deadline = time.monotonic() + (STEP_SECONDS - 0.8)
            while time.monotonic() < deadline:
                if stop_requested:
                    raise KeyboardInterrupt
                time.sleep(0.05)

        say("STOP: command 0Hz with configured deceleration", flush=True)
        drive.set_speed(0)
        time.sleep(1.5)
        alarm, outputs, command, feedback = drive.snapshot()
        say(
            f"FINAL alarm=0x{alarm:08X} outputs=0x{outputs:08X} "
            f"command={command}Hz feedback={feedback}Hz",
            flush=True,
        )
        if alarm != 0 or command != 0 or feedback != 0:
            raise ModbusError("final stopped/no-alarm verification failed")
        started = False  # Only after the stop is verified.
        say("PASS: speed sequence completed and motor is stopped", flush=True)
        return 0
    except KeyboardInterrupt:
        say("Test interrupted", file=sys.stderr, flush=True)
        return 130
    except Exception as exc:
        say(f"FAIL: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        if started or stop_requested:
            say("SAFETY STOP: command 0Hz", flush=True)
            safety_stop(drive)
        drive.close()


if __name__ == "__main__":
    raise SystemExit(main())
