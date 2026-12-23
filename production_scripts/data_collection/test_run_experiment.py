"""Tests for run_experiment.py with a simulated driver and clock. No hardware, no motion."""

import asyncio
import unittest

import run_experiment as rx
from azd_speed_test import AZD, ModbusError


class Sim:
    """A driver that ramps at the commanded rate on a simulated clock."""

    words32 = staticmethod(AZD.words32)

    def __init__(self):
        self.now = self.speed = 0.0
        self.target = self.rate = 0
        self.commands, self.trace = [], []
        self.alarm_at = self.stall_at = None
        self.fail_writes = self.watchdog = 0

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        for _ in range(round(seconds * 10)):
            self.now = round(self.now + 0.1, 1)
            step = self.rate * 0.1
            self.speed += max(-step, min(step, self.target - self.speed))
            self.trace.append(self.speed)

    def write_registers(self, address, words):
        if address == rx.WATCHDOG_REGISTER:
            self.watchdog = (words[0] << 16) | words[1]
            return
        if self.fail_writes:
            self.fail_writes -= 1
            raise ModbusError("simulated lost reply")
        values = [(words[i] << 16) | words[i + 1] for i in range(0, len(words), 2)]
        self.target, self.rate = values[3], values[4]
        self.commands.append((round(self.now, 1), values[3], values[4]))

    def snapshot(self):
        alarm = 0x30 if self.alarm_at is not None and self.now >= self.alarm_at else 0
        stalled = self.stall_at is not None and self.now >= self.stall_at
        feedback = 0 if stalled else round(self.speed)
        return alarm, 0x20, self.target, feedback

    def read_u32(self, address):
        if address == rx.WATCHDOG_REGISTER:
            return self.watchdog
        return 227 if address == 0x0148 else 1


def run(sim, plan, stopping=lambda: False):
    motor = rx.Motor(sim, plan["current"], sleep=lambda _: None)
    return asyncio.run(rx.run_schedule(motor, plan, stopping, lambda *a: None,
                                       clock=sim.clock, sleep=sim.sleep))


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.plan = rx.load_schedule(rx.HERE / "schedule_css.json")

    def test_client_sequence_runs_in_order_and_takes_90_minutes(self):
        sim = Sim()
        self.assertTrue(run(sim, self.plan))
        speeds = [hz for _, hz, _ in sim.commands]
        self.assertEqual(speeds, [rx.rpm_to_hz(r) for r in (5, 8, 11, 13, 17, 21, 25, 29, 33)] + [0])
        self.assertEqual([t for t, _, _ in sim.commands[:9]], [600.0 * i for i in range(9)])
        self.assertAlmostEqual(sim.now, 90 * 60 + 11, delta=1)
        self.assertEqual(sim.speed, 0)

    def test_every_speed_change_takes_about_ten_seconds(self):
        sim = Sim()
        run(sim, self.plan)
        previous = 0
        for _, target, rate in sim.commands:
            self.assertAlmostEqual(abs(target - previous) / rate, 10, delta=0.1)
            previous = target

    def test_stop_request_ramps_down(self):
        sim = Sim()
        self.assertFalse(run(sim, self.plan, stopping=lambda: sim.now > 700))
        self.assertEqual((sim.target, sim.speed), (0, 0))
        self.assertLess(sim.now, 715)

    def test_alarm_or_stall_stops_the_sequence(self):
        for fault in ("alarm_at", "stall_at"):
            sim = Sim()
            setattr(sim, fault, 100)
            with self.assertRaises(ModbusError):
                run(sim, self.plan)
            self.assertEqual(sim.target, 0, fault)

    def test_one_lost_reply_is_retried_and_a_dead_link_is_not_ignored(self):
        sim = Sim()
        sim.fail_writes = 2
        self.assertTrue(run(sim, self.plan))
        sim = Sim()
        sim.fail_writes = 99
        with self.assertRaises(ModbusError):
            run(sim, self.plan)

    def test_stage_length_can_be_overridden(self):
        plan = rx.load_schedule(rx.HERE / "schedule_css.json", stage_seconds=1200)
        self.assertEqual({seconds for _, seconds in plan["stages"]}, {1200})

    def test_watchdog_is_on_while_turning_and_off_after(self):
        sim = Sim()
        seen = []
        run(sim, self.plan, stopping=lambda: seen.append(sim.watchdog) or sim.now > 20)
        self.assertEqual((seen[-1], sim.watchdog), (rx.WATCHDOG_MS, 0))

    def test_bad_values_are_refused(self):
        with self.assertRaises(ValueError):
            rx.load_schedule(rx.HERE / "schedule_css.json", stage_seconds=5)


if __name__ == "__main__":
    unittest.main()
