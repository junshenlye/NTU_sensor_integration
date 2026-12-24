"""Counterexamples for flume_service.py. No hardware: fake button reports, recorders and motor."""

import argparse
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import flume_service as fs


def feed(button, level, start, seconds):
    """Reports every 0.5 s, as the ESP32 sends them. Returns the end time."""
    steps = int(seconds / 0.5)
    for i in range(steps + 1):
        button.update(level, start + i * 0.5)
    return start + steps * 0.5


class ButtonTests(unittest.TestCase):
    def test_latched_at_power_on_starts(self):
        b = fs.Button()
        b.armed = True
        self.assertTrue(b.wants_start(feed(b, True, 0, 3)))

    def test_power_on_is_seen_only_once(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "booted"
            self.assertTrue(fs.first_start_since_boot(marker))
            self.assertFalse(fs.first_start_since_boot(marker))
        self.assertFalse(fs.first_start_since_boot(Path("/no/such/booted")))

    def test_latched_at_restart_never_starts(self):
        b = fs.Button()
        now = feed(b, True, 0, 30)
        self.assertFalse(b.wants_start(now))

    def test_release_then_latch_starts_once(self):
        b = fs.Button()
        now = feed(b, True, feed(b, False, 0, 1) + 0.5, 2)
        self.assertTrue(b.wants_start(now))
        self.assertFalse(b.wants_start(feed(b, True, now + 0.5, 5)))

    def test_brief_bump_does_not_start_or_stop(self):
        b = fs.Button()
        now = feed(b, True, feed(b, False, 0, 1) + 0.5, 1)
        self.assertFalse(b.wants_start(now))
        now = feed(b, False, now + 0.5, 2)
        self.assertFalse(b.wants_stop(now))

    def test_silent_esp32_requests_nothing(self):
        b = fs.Button()
        now = feed(b, False, 0, 10)
        self.assertFalse(b.wants_stop(now + 5))

    def test_time_without_reports_does_not_count_as_holding(self):
        b = fs.Button()
        feed(b, False, 0, 1)
        b.update(True, 2)
        b.update(True, 60)        # ESP32 was away
        self.assertFalse(b.wants_start(60))


class SimulatedDrive:
    """Stands in for the motor driver: follows each command at once, moves nothing."""

    words32 = staticmethod(fs.AZD.words32)

    def __init__(self):
        self.hz = self.watchdog = 0

    def write_registers(self, address, words):
        if address == fs.rx.WATCHDOG_REGISTER:
            self.watchdog = (words[0] << 16) | words[1]
            return
        self.hz = (words[6] << 16) | words[7]

    def snapshot(self):
        return 0, 0x20, self.hz, self.hz

    def read_u32(self, address):
        if address == fs.rx.WATCHDOG_REGISTER:
            return self.watchdog
        return 240 if address == 0x0148 else 1

    def close(self):
        pass


class FakeLink:
    lamp = False



class FakeRecorders:
    silent, stopped = (), 0

    def __init__(self, folder, plan, seconds):
        self.commands = {"td320": 1, "flowtracker": 1, "camera": 1}

    started = []

    def start(self, only=None):
        FakeRecorders.started.append(only)

    def ready(self, name):
        return name not in self.silent

    def tick(self):
        pass

    def stop(self):
        FakeRecorders.stopped += 1


class ShutdownTests(unittest.TestCase):
    def setUp(self):
        self.journal = fs.Journal(Path(tempfile.mkdtemp()) / "events.jsonl")

    def held(self, level, seconds=4):
        button = fs.Button()
        now = fs.time.monotonic()
        feed(button, level, now - seconds, seconds)
        return button

    def halt(self, button, quit_event=None, command=("true",)):
        async def go():
            return await asyncio.wait_for(
                fs.shutdown_on_release(button, quit_event or asyncio.Event(), self.journal,
                                       list(command)), 0.5)
        return asyncio.run(go())

    def test_released_button_halts(self):
        self.assertTrue(self.halt(self.held(False)))

    def test_latched_button_does_not_halt(self):
        with self.assertRaises(asyncio.TimeoutError):
            self.halt(self.held(True))

    def test_silent_esp32_does_not_halt(self):
        with self.assertRaises(asyncio.TimeoutError):
            self.halt(fs.Button())

    def test_service_stop_does_not_halt(self):
        quit_event = asyncio.Event()
        quit_event.set()
        self.assertFalse(self.halt(self.held(False), quit_event))

    def test_failed_shutdown_is_logged(self):
        self.assertFalse(self.halt(self.held(False), command=("false",)))
        self.assertEqual(self.journal.last_event(), "shutdown_failed")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        schedule = self.data / "s.json"
        schedule.write_text(json.dumps({"ramp_seconds": 1, "current_percent": 50,
                                        "stages": [{"rpm": 5, "minutes": 1}]}))
        self.args = argparse.Namespace(schedule=schedule, stage_seconds=2, settle=0.3,
                                       bench=False)
        FakeRecorders.stopped, FakeRecorders.silent = 0, ()
        self.link = FakeLink()
        patches = [mock.patch.object(fs, "AZD", SimulatedDrive),
                   mock.patch.object(fs, "under_voltage", lambda: False),
                   mock.patch.object(fs, "SENSOR_PORTS", {"camera": "/dev/null"})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_once(self, button=None, quit_event=None):
        return asyncio.run(fs.one_run(self.args, button or fs.Button(), self.link, self.data,
                                      quit_event or asyncio.Event(), FakeRecorders))

    def test_complete_run_leaves_a_complete_folder(self):
        self.assertEqual(self.run_once(), "complete")
        folder, = (self.data / "sessions").iterdir()
        for name in ("run.json", "events.jsonl", "motor.csv", "summary.json"):
            self.assertTrue((folder / name).exists(), name)
        self.assertEqual((FakeRecorders.stopped, self.link.lamp), (1, False))
        summary = json.loads((folder / "summary.json").read_text())
        self.assertEqual((summary["outcome"], folder.name[:6]), ("complete", "S0001_"))

    def test_silent_sensor_refuses_before_the_motor(self):
        FakeRecorders.silent = ("td320",)
        with mock.patch.object(fs, "DATA_WAIT", 0.6):
            self.assertEqual(self.run_once(), "refused")
        folder, = (self.data / "sessions").iterdir()
        self.assertFalse((folder / "motor.csv").exists())
        self.assertEqual(FakeRecorders.stopped, 1)

    def test_recorders_start_one_at_a_time_flowtracker_first(self):
        FakeRecorders.started = []
        self.run_once()
        self.assertEqual(FakeRecorders.started, ["flowtracker", "td320", "camera"])

    def test_missing_sensor_is_refused_without_a_folder(self):
        with mock.patch.object(fs, "SENSOR_PORTS", {"td320": "/nonexistent"}):
            self.assertEqual(self.run_once(), "refused")
        self.assertFalse((self.data / "sessions").exists())
        self.assertFalse(self.link.lamp)

    def test_shutdown_during_settle_cancels(self):
        quit_event = asyncio.Event()
        quit_event.set()
        self.assertEqual(self.run_once(quit_event=quit_event), "cancelled")
        self.assertEqual(FakeRecorders.stopped, 1)


class PowerCutTests(unittest.TestCase):
    def test_interrupted_session_is_marked_and_logged(self):
        data = Path(tempfile.mkdtemp())
        folder = fs.next_folder(data)
        (folder / "motor.csv").write_text("a,b\n1,2\n")
        journal = fs.Journal(data / "system_events.jsonl")
        journal.write("pi", "motor_stage")
        with open(journal.path, "a") as log:
            log.write('{"utc": "half a li')          # cut mid-write
        fs.recover(data, journal)
        self.assertEqual(json.loads((folder / "summary.json").read_text())["outcome"], "interrupted")
        self.assertIn('"clean_shutdown_before": false', journal.path.read_text())


if __name__ == "__main__":
    unittest.main()
