#!/usr/bin/env python3
"""Run a monitored output-shaft RPM sequence on an AZM66AK-TS20."""

from __future__ import annotations

import signal
import sys
import time

from azd_speed_test import AZD, ModbusError


MODEL = "AZM66AK-TS20"
GEAR_RATIO = 20.0
RESOLUTION = 1000
OUTPUT_RPM_SEQUENCE = (5, 8, 11, 13, 17, 21, 25, 29, 33)
HOLD_SECONDS = 5.0
CHANGE_RATE = 10_000     # 10 kHz/s
STOP_DECEL = 10_000      # 10 kHz/s
CURRENT_PERMILLE = 1000  # Rated current; permitted for normal operation.
MIN_SUPPLY_V = 21.0
BOUND_STEPS = 575_000    # 28.75 output rev; endpoint remains beyond planned stop.


def output_rpm_to_hz(output_rpm: float) -> int:
    return round(output_rpm * GEAR_RATIO * RESOLUTION / 60.0)


def words32(drive: AZD, value: int) -> list[int]:
    return drive.words32(value)


def start_bounded_sequence(drive: AZD, initial_hz: int) -> None:
    words: list[int] = []
    for value in (
        0,                   # Operation data number 0
        2,                   # Incremental positioning from command position
        BOUND_STEPS,
        initial_hz,
        CHANGE_RATE,
        STOP_DECEL,
        CURRENT_PERMILLE,
        1,                   # Reflect all fields and start
    ):
        words.extend(words32(drive, value))
    drive.write_registers(0x0058, words)


def update_speed(drive: AZD, speed_hz: int) -> None:
    # Manufacturer procedure: arm trigger -4, then write operating speed.
    drive.write_registers(0x0066, words32(drive, -4))
    drive.write_registers(0x005E, words32(drive, speed_hz))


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


def output_feedback_rpm(state: dict[str, float | int]) -> float:
    return float(state["feedback_rpm"]) / GEAR_RATIO


def validate_state(state: dict[str, float | int], require_motion: bool = False) -> None:
    if state["alarm"] or int(state["outputs"]) & 0x80:
        raise ModbusError(f"driver alarm 0x{int(state['alarm']):08X}")
    if float(state["supply_v"]) < MIN_SUPPLY_V:
        raise ModbusError(
            f"supply voltage {float(state['supply_v']):.1f} V below {MIN_SUPPLY_V:.1f} V cutoff"
        )
    if require_motion and not int(state["outputs"]) & 0x2000:
        raise ModbusError("bounded positioning move ended before the sequence completed")


def print_state(prefix: str, state: dict[str, float | int]) -> None:
    print(
        f"{prefix} command={float(state['command_rpm']) / GEAR_RATIO:.2f}rpm_output "
        f"feedback={output_feedback_rpm(state):.2f}rpm_output "
        f"motor={int(state['feedback_rpm'])}rpm "
        f"supply={float(state['supply_v']):.1f}V "
        f"alarm=0x{int(state['alarm']):08X}",
        flush=True,
    )


def wait_until_settled(
    drive: AZD,
    target_output_rpm: float,
    stop_requested: callable,
) -> dict[str, float | int]:
    deadline = time.monotonic() + 3.0
    consecutive = 0
    latest: dict[str, float | int] | None = None
    while time.monotonic() < deadline:
        if stop_requested():
            raise KeyboardInterrupt
        latest = read_state(drive)
        validate_state(latest, require_motion=True)
        if abs(output_feedback_rpm(latest) - target_output_rpm) <= 0.20:
            consecutive += 1
            if consecutive >= 2:
                return latest
        else:
            consecutive = 0
        time.sleep(0.08)
    actual = output_feedback_rpm(latest) if latest else float("nan")
    raise ModbusError(
        f"speed failed to settle at {target_output_rpm:.1f} rpm; latest={actual:.2f} rpm"
    )


def main() -> int:
    drive = AZD()
    motion_commanded = False
    stop_flag = False

    def request_stop(signum: int, _frame: object) -> None:
        nonlocal stop_flag
        stop_flag = True
        print(f"STOP requested by signal {signum}", flush=True)

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    try:
        gear_a = drive.read_u32(0x0380)
        gear_b = drive.read_u32(0x0382)
        protection_disable = drive.read_u32(0x0FE8)
        state = read_state(drive)
        print(
            f"TEST model={MODEL} sequence={OUTPUT_RPM_SEQUENCE}rpm_output "
            f"hold={HOLD_SECONDS:.1f}s_each",
            flush=True,
        )
        print_state("PRECHECK", state)
        if gear_a != 1 or gear_b != 1:
            raise ModbusError(f"unexpected resolution parameters A={gear_a}, B={gear_b}")
        if protection_disable != 0:
            raise ModbusError("ABZO mechanism protection is disabled")
        validate_state(state)
        if not int(state["outputs"]) & 0x20:
            raise ModbusError("driver is not READY")
        if state["command_hz"] or state["feedback_hz"]:
            raise ModbusError("motor is not stopped before sequence")

        origin_command = drive.read_i32(0x00C6)
        origin_feedback = drive.read_i32(0x00CC)
        if origin_command != origin_feedback:
            raise ModbusError(
                f"position mismatch before sequence: {origin_command}/{origin_feedback}"
            )

        initial_hz = output_rpm_to_hz(OUTPUT_RPM_SEQUENCE[0])
        start_bounded_sequence(drive, initial_hz)
        motion_commanded = True
        minimum_supply = float(state["supply_v"])
        stage_results: list[tuple[int, float, float]] = []

        for stage, target_output_rpm in enumerate(OUTPUT_RPM_SEQUENCE, start=1):
            target_hz = output_rpm_to_hz(target_output_rpm)
            if stage > 1:
                update_speed(drive, target_hz)
            state = wait_until_settled(
                drive,
                target_output_rpm,
                lambda: stop_flag,
            )
            actual_target = target_hz * 60.0 / RESOLUTION / GEAR_RATIO
            print(
                f"STAGE {stage}/{len(OUTPUT_RPM_SEQUENCE)} "
                f"requested={target_output_rpm}rpm exact_command={actual_target:.3f}rpm "
                f"HOLD {HOLD_SECONDS:.0f}s",
                flush=True,
            )
            hold_start = time.monotonic()
            next_report = 0.0
            samples: list[float] = []
            while time.monotonic() - hold_start < HOLD_SECONDS:
                if stop_flag:
                    raise KeyboardInterrupt
                state = read_state(drive)
                validate_state(state, require_motion=True)
                actual = output_feedback_rpm(state)
                samples.append(actual)
                minimum_supply = min(minimum_supply, float(state["supply_v"]))
                elapsed = time.monotonic() - hold_start
                if elapsed >= next_report:
                    print_state(f"  hold={elapsed:.1f}s", state)
                    next_report += 2.0
                if abs(actual - actual_target) > 0.35:
                    raise ModbusError(
                        f"tracking error at {target_output_rpm} rpm: actual={actual:.2f} rpm"
                    )
                time.sleep(0.12)
            mean_actual = sum(samples) / len(samples)
            max_error = max(abs(value - actual_target) for value in samples)
            stage_results.append((target_output_rpm, mean_actual, max_error))
            print(
                f"STAGE_RESULT target={target_output_rpm}rpm "
                f"mean={mean_actual:.3f}rpm max_error={max_error:.3f}rpm",
                flush=True,
            )

        print("STOP: controlled deceleration to zero", flush=True)
        update_speed(drive, 0)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            state = read_state(drive)
            validate_state(state)
            if state["command_hz"] == 0 and state["feedback_hz"] == 0:
                motion_commanded = False
                break
            time.sleep(0.1)
        else:
            raise ModbusError("motor did not stop before timeout")

        final_command = drive.read_i32(0x00C6)
        final_feedback = drive.read_i32(0x00CC)
        if abs(final_feedback - final_command) > 2:
            raise ModbusError(
                f"final position tracking error {final_feedback - final_command:+d} steps"
            )
        print_state("FINAL", state)
        for target, mean_actual, max_error in stage_results:
            print(
                f"SUMMARY target={target}rpm mean={mean_actual:.3f}rpm "
                f"max_error={max_error:.3f}rpm",
                flush=True,
            )
        travelled_steps = final_command - origin_command
        print(
            f"PASS stages={len(stage_results)} minimum_supply={minimum_supply:.1f}V "
            f"travel={travelled_steps}steps/{travelled_steps / RESOLUTION / GEAR_RATIO:.3f}output_rev",
            flush=True,
        )
        return 0
    except KeyboardInterrupt:
        print("Sequence interrupted", file=sys.stderr, flush=True)
        return 130
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        if motion_commanded or stop_flag:
            try:
                print("SAFETY STOP: command zero speed", flush=True)
                update_speed(drive, 0)
                time.sleep(2.0)
                print_state("SAFETY FINAL", read_state(drive))
            except Exception as exc:
                print(
                    f"SAFETY STOP COMMAND FAILED: {exc}; bounded endpoint remains active",
                    file=sys.stderr,
                    flush=True,
                )
        drive.close()


if __name__ == "__main__":
    raise SystemExit(main())
