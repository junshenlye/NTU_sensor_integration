#!/usr/bin/env python3
"""Guarded maximum-speed test for AZM66AK-TS20 with AZD-KD."""

from __future__ import annotations

import signal
import sys
import time

from azd_speed_test import AZD, ModbusError


MODEL = "AZM66AK-TS20"
GEAR_RATIO = 20.0
RESOLUTION = 1000
MAX_OUTPUT_RPM = 150.0
MAX_MOTOR_RPM = MAX_OUTPUT_RPM * GEAR_RATIO
MAX_SPEED_HZ = int(MAX_MOTOR_RPM * RESOLUTION / 60.0)
TRAVEL_STEPS = 200_000  # 200 motor rev = 10 output-shaft rev.
CHANGE_RATE = 25_000   # 25 kHz/s; 2 seconds from rest to 50 kHz.
STOP_DECEL = 25_000    # 25 kHz/s; 2 seconds from 50 kHz to rest.
CURRENT_PERMILLE = 1000
MIN_SUPPLY_V = 21.0
MOVE_TIMEOUT = 12.0


def start_bounded_move(drive: AZD) -> None:
    words: list[int] = []
    for value in (
        0,                   # Operation data number 0
        2,                   # Incremental positioning from command position
        TRAVEL_STEPS,
        MAX_SPEED_HZ,
        CHANGE_RATE,
        STOP_DECEL,
        CURRENT_PERMILLE,
        1,                   # Reflect all data and start
    ):
        words.extend(drive.words32(value))
    drive.write_registers(0x0058, words)


def command_stop(drive: AZD) -> None:
    words: list[int] = []
    for value in (
        0,
        7,                   # Continuous position-control operation
        0,
        0,                   # Zero-speed command
        CHANGE_RATE,
        STOP_DECEL,
        CURRENT_PERMILLE,
        1,
    ):
        words.extend(drive.words32(value))
    drive.write_registers(0x0058, words)


def read_state(drive: AZD) -> dict[str, float | int]:
    return {
        "alarm": drive.read_u32(0x0080),
        "outputs": drive.read_u32(0x007E),
        "command_hz": drive.read_i32(0x00CA),
        "feedback_hz": drive.read_i32(0x00D0),
        "command_rpm": drive.read_i32(0x00C8),
        "feedback_rpm": drive.read_i32(0x00CE),
        "supply_v": drive.read_u32(0x0148) / 10.0,
        "inverter_v": drive.read_u32(0x0146) / 10.0,
    }


def validate_state(state: dict[str, float | int]) -> None:
    if state["alarm"] or int(state["outputs"]) & 0x80:
        raise ModbusError(f"driver alarm 0x{int(state['alarm']):08X}")
    if float(state["supply_v"]) < MIN_SUPPLY_V:
        raise ModbusError(
            f"supply voltage {float(state['supply_v']):.1f} V below {MIN_SUPPLY_V:.1f} V cutoff"
        )


def print_state(prefix: str, state: dict[str, float | int]) -> None:
    output_rpm = float(state["feedback_rpm"]) / GEAR_RATIO
    print(
        f"{prefix} alarm=0x{int(state['alarm']):08X} "
        f"command={int(state['command_rpm'])}rpm_motor "
        f"feedback={int(state['feedback_rpm'])}rpm_motor "
        f"output={output_rpm:.1f}rpm "
        f"supply={float(state['supply_v']):.1f}V "
        f"inverter={float(state['inverter_v']):.1f}V",
        flush=True,
    )


def main() -> int:
    drive = AZD()
    motion_commanded = False
    stop_requested = False

    def request_stop(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True
        print(f"STOP requested by signal {signum}", flush=True)

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    try:
        gear_a = drive.read_u32(0x0380)
        gear_b = drive.read_u32(0x0382)
        protection_disable = drive.read_u32(0x0FE8)
        state = read_state(drive)
        print(
            f"TEST model={MODEL} ratio={GEAR_RATIO:g}:1 "
            f"manufacturer_limit={MAX_OUTPUT_RPM:.0f}rpm_output/"
            f"{MAX_MOTOR_RPM:.0f}rpm_motor command={MAX_SPEED_HZ}Hz",
            flush=True,
        )
        print_state("PRECHECK", state)
        if gear_a != 1 or gear_b != 1:
            raise ModbusError(
                f"resolution differs from verified 1000 P/R: A={gear_a}, B={gear_b}"
            )
        if protection_disable != 0:
            raise ModbusError("ABZO mechanism protection is disabled")
        validate_state(state)
        if not int(state["outputs"]) & 0x20:
            raise ModbusError("driver is not READY")
        if state["command_hz"] or state["feedback_hz"]:
            raise ModbusError("motor is not stopped before test")

        origin_command = drive.read_i32(0x00C6)
        origin_feedback = drive.read_i32(0x00CC)
        if origin_command != origin_feedback:
            raise ModbusError(
                f"position mismatch before test: {origin_command}/{origin_feedback}"
            )
        expected_command = origin_command + TRAVEL_STEPS
        peak_feedback_rpm = 0
        min_supply_v = float(state["supply_v"])
        print(
            f"MOVE bounded_travel={TRAVEL_STEPS}steps/10_output_rev "
            f"target={MAX_MOTOR_RPM:.0f}rpm_motor/{MAX_OUTPUT_RPM:.0f}rpm_output",
            flush=True,
        )
        start_bounded_move(drive)
        motion_commanded = True
        started = time.monotonic()
        deadline = started + MOVE_TIMEOUT
        last_report = -1.0
        saw_move = False
        while time.monotonic() < deadline:
            if stop_requested:
                raise KeyboardInterrupt
            state = read_state(drive)
            validate_state(state)
            outputs = int(state["outputs"])
            saw_move = saw_move or bool(outputs & 0x2000)
            peak_feedback_rpm = max(peak_feedback_rpm, abs(int(state["feedback_rpm"])))
            min_supply_v = min(min_supply_v, float(state["supply_v"]))
            elapsed = time.monotonic() - started
            if elapsed - last_report >= 0.25:
                print_state(f"  t={elapsed:.1f}s", state)
                last_report = elapsed
            command_position = drive.read_i32(0x00C6)
            feedback_position = drive.read_i32(0x00CC)
            if (
                saw_move
                and outputs & 0x20
                and not outputs & 0x2000
                and state["command_hz"] == 0
                and state["feedback_hz"] == 0
            ):
                if command_position != expected_command:
                    raise ModbusError(
                        f"unexpected endpoint {command_position}, expected {expected_command}"
                    )
                if abs(feedback_position - command_position) > 2:
                    raise ModbusError(
                        f"endpoint tracking error {feedback_position - command_position:+d} steps"
                    )
                motion_commanded = False
                break
            time.sleep(0.06)
        else:
            raise ModbusError("bounded move did not finish before timeout")

        print_state("FINAL", state)
        if peak_feedback_rpm < MAX_MOTOR_RPM * 0.95:
            raise ModbusError(
                f"peak speed only {peak_feedback_rpm} rpm; expected at least "
                f"{MAX_MOTOR_RPM * 0.95:.0f} rpm"
            )
        print(
            f"PASS peak={peak_feedback_rpm}rpm_motor/"
            f"{peak_feedback_rpm / GEAR_RATIO:.1f}rpm_output "
            f"minimum_supply={min_supply_v:.1f}V",
            flush=True,
        )
        return 0
    except KeyboardInterrupt:
        print("Test interrupted", file=sys.stderr, flush=True)
        return 130
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        if motion_commanded or stop_requested:
            try:
                print("SAFETY STOP: command 0 rpm", flush=True)
                command_stop(drive)
                time.sleep(2.5)
                print_state("SAFETY FINAL", read_state(drive))
            except Exception as exc:
                print(
                    f"SAFETY STOP COMMAND FAILED: {exc}; bounded move will stop at its endpoint",
                    file=sys.stderr,
                    flush=True,
                )
        drive.close()


if __name__ == "__main__":
    raise SystemExit(main())
