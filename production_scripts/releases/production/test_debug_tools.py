import json
import tempfile
import unittest
from pathlib import Path

import debug_camera
import debug_common as dc
import debug_motor


class Tests(unittest.TestCase):
    def test_run_in_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "system_events.jsonl"
            self.assertFalse(dc.run_in_progress(Path(folder)))
            log.write_text(json.dumps({"event": "start_requested"}) + "\n")
            self.assertTrue(dc.run_in_progress(Path(folder)))
            with open(log, "a") as out:
                out.write(json.dumps({"event": "end"}) + "\n")
            self.assertFalse(dc.run_in_progress(Path(folder)))

    def test_frames_are_split(self):
        one = b"\xff\xd8abc\xff\xd9"
        frames, rest = debug_camera.split_frames(b"junk\xff\xd9" + one + one + b"\xff\xd8ab")
        self.assertEqual(frames, [one, one])
        self.assertEqual(rest, b"\xff\xd8ab")

    def test_motor_limits(self):
        debug_motor.limits(5, 20, 5, 100)
        for bad in ((34, 20, 5, 100), (5, 121, 5, 100), (5, 20, 0.5, 100), (5, 5, 5, 100)):
            with self.assertRaises(ValueError):
                debug_motor.limits(*bad)

    def test_growth_counts_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.csv"
            growth = dc.Growth(path)
            path.write_text("h\n1\n2\n")
            growth.sample()
            self.assertEqual(growth.rows, 2)


if __name__ == "__main__":
    unittest.main()
