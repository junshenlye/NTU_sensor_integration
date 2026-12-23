# Programmed RPM sequence (field CSS test)

`run_experiment.py` runs the stages in `schedule_css.json` while logging the TD320,
FlowTracker, camera and motor. Each run gets its own folder in `runs/`.

Edit the schedule file to change speeds or durations (for erosion tests, set
`minutes` to 15 or 20). `rpm` is the gearbox output shaft. Each stage's time
includes its ramp; the motor ramps to zero after the last one.

| Step | Command | Motor |
|---|---|---|
| Unit tests (simulated driver and clock) | `python3 -m unittest test_run_experiment` | still |
| Read the driver, check disk space | `python3 run_experiment.py --check` | still |
| End to end with real sensors and camera | `python3 run_experiment.py --dry-run --stage-seconds 15` | still |
| Short rehearsal, all nine speeds | `python3 run_experiment.py --stage-seconds 20` | **turns, up to 33 rpm** |
| Full test (about 90 minutes) | `python3 run_experiment.py` | **turns** |

For a long run, start it so a dropped SSH session does not end it:
`sudo systemd-run --uid=locke --unit=flume --working-directory=$PWD python3 run_experiment.py`,
follow it with `journalctl -u flume -f`, stop it with `sudo systemctl stop flume`.

## Before relying on it

- **If the Pi crashes or the USB link drops, the motor keeps turning at its last speed.**
  Have someone able to cut the driver power, or set a communication timeout on the driver.
- Speeds above 4.5 rpm, loaded running and runs longer than seconds are untested.
- Confirm that the gearbox output drives the flume directly (no further reduction).
- `current_percent` limits motor torque. It is set to 100; the earlier unloaded tests used 30.
- A silent sensor only prints a warning; the sequence carries on. See `POTENTIAL_ISSUES.md`.
- The camera needs about 12 GB for 90 minutes and 25 GB for 3 hours.
