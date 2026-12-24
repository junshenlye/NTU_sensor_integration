#!/usr/bin/env python3
"""AZD-KD guarded closed-loop positioning response test."""

from __future__ import annotations

import signal
import sys
import time

from azd_speed_test import AZD, ModbusError


TRAVEL_STEPS = 500       # Half a revolution at the detected 1000 P/R setting.
OPERATING_SPEED = 4000  # Hz; 240 r/min at 1000 P/R.
CHANGE_RATE = 20_000    # 20 kHz/s with the default acceleration unit.
STOP_DECEL = 20_000
CURRENT_PERMILLE = 500  # 50% rated current for the unloaded test.
CYCLES = 5
MOVE_TIMEOUT = 3.0


def words32(value: int) -> list[int]:
    value &= 0xFFFFFFFF
    return [(value >> 16) & 0xFFFF, value & 0xFFFF]


def start_incremental_move(drive: AZD, delta_steps: int) -> None:
    words: list[int] = []
    for value in (
        0,                  # Operation data number
        2,                  # Incremental position, based on command position
        delta_steps,
        OPERATING_SPEED,
        CHANGE_RATE,
        STOP_DECEL,
        CURRENT_PERMILLE,
        1,                  # Trigger: reflect all data and start
    ):
        words.extend(words32(value))
    drive.write_registers(0x0058, words)


def wait_for_move(drive: AZD, expected_command: int) -> tuple[float, int, int]:
    started_at = time.monotonic()
    deadline = started_at + MOVE_TIMEOUT
    saw_move = False

    while time.monotonic() < deadline:
        alarm = drive.read_u32(0x0080)
        outputs = drive.read_u32(0x007E)
        if alarm or outputs & 0x80:
            raise ModbusError(f"alarm during positioning: 0x{alarm:08X}")
        saw_move = saw_move or bool(outputs & 0x2000)
        ready = bool(outputs & 0x20)
        if ready and saw_move:
            command = drive.read_i32(0x00C6)
            feedback = drive.read_i32(0x00CC)
            if command != expected_command:
                raise ModbusError(
                    f"unexpected command position {command}, expected {expected_command}"
                )
            return time.monotonic() - started_at, command, feedback
        time.sleep(0.01)

    raise ModbusError("positioning move timed out")


def main() -> int:
    drive = AZD()
    stop_requested = False
    motion_started = False

    def request_stop(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True
        print(f"STOP requested by signal {signum}", flush=True)

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    try:
        alarm, outputs, command_hz, feedback_hz = drive.snapshot()
        command_position = drive.read_i32(0x00C6)
        feedback_position = drive.read_i32(0x00CC)
        gear_a = drive.read_u32(0x0380)
        gear_b = drive.read_u32(0x0382)
        resolution = 1000 * gear_b / gear_a
        print(
            f"PRECHECK alarm=0x{alarm:08X} outputs=0x{outputs:08X} "
            f"speed={command_hz}/{feedback_hz}Hz position={command_position}/{feedback_position} "
            f"resolution={resolution:g}steps/rev",
            flush=True,
        )
        if alarm or outputs & 0x80 or not outputs & 0x20:
            raise ModbusError("driver is not READY with zero alarm")
        if command_hz or feedback_hz:
            raise ModbusError("motor is not stopped")
        if gear_a != 1 or gear_b != 1 or resolution != 1000:
            raise ModbusError("resolution changed since test planning")
        if command_position != feedback_position:
            raise ModbusError("command and feedback positions differ before test")

        origin = command_position
        target = origin
        results: list[tuple[int, int, float, int]] = []

        for cycle in range(1, CYCLES + 1):
            for direction in (1, -1):
                if stop_requested:
                    raise KeyboardInterrupt
                delta = direction * TRAVEL_STEPS
                target += delta
                label = "forward" if direction > 0 else "reverse"
                print(
                    f"CYCLE {cycle}/{CYCLES} {label}: {delta:+d} steps to {target}",
                    flush=True,
                )
                start_incremental_move(drive, delta)
                motion_started = True
                elapsed, command, feedback = wait_for_move(drive, target)
                error = feedback - command
                results.append((cycle, direction, elapsed, error))
                print(
                    f"RESULT cycle={cycle} direction={label} time={elapsed:.4f}s "
                    f"command={command} feedback={feedback} error={error:+d}step",
                    flush=True,
                )
                motion_started = False

        alarm, outputs, command_hz, feedback_hz = drive.snapshot()
        final_command = drive.read_i32(0x00C6)
        final_feedback = drive.read_i32(0x00CC)
        times = [item[2] for item in results]
        errors = [abs(item[3]) for item in results]
        print(
            f"FINAL alarm=0x{alarm:08X} outputs=0x{outputs:08X} "
            f"speed={command_hz}/{feedback_hz}Hz position={final_command}/{final_feedback}",
            flush=True,
        )
        print(
            f"SUMMARY moves={len(results)} min={min(times):.4f}s "
            f"mean={sum(times)/len(times):.4f}s max={max(times):.4f}s "
            f"max_encoder_error={max(errors)}step",
            flush=True,
        )
        if alarm or command_hz or feedback_hz:
            raise ModbusError("motor did not finish stopped and alarm-free")
        if final_command != origin or final_feedback != origin:
            raise ModbusError(
                f"failed to return to origin {origin}: {final_command}/{final_feedback}"
            )
        print("PASS: positioning response test completed and returned to origin", flush=True)
        return 0
    except KeyboardInterrupt:
        print("Test interrupted", file=sys.stderr, flush=True)
        return 130
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        if motion_started or stop_requested:
            try:
                print("SAFETY STOP: command 0Hz", flush=True)
                drive.set_speed(0)
                time.sleep(1.5)
            except Exception as exc:
                print(f"SAFETY STOP FAILED: {exc}; cut driver power", file=sys.stderr, flush=True)
        drive.close()


if __name__ == "__main__":
    raise SystemExit(main())
