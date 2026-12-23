# Potential issues (as of 23 Dec 2026)

## Open: TD320 sometimes sends nothing

- Seen in 2 of 3 completed runs with the motor spinning, both times in the "FlowTracker killed" phase. No records for about 30 s.
- The third run (20261223_145919) passed with 9 records in that phase.
- Killing the FlowTracker is unlikely to be the cause: in run 20261223_145507 the TD320 was already silent for 15 s before the kill.
- Cause unknown. Not yet tested: motor electrical noise, the TD320's own power supply, XON/XOFF flow control, reopening the port soon after closing it.
- `td320_collect.py` exits with code 0 even when it records nothing, so `run_sensors.py` would report success.

## Pi supply voltage: not implicated in the latest run

- Run 20261223_145919: under-voltage flag clear in all 311 samples, no new kernel warnings.
- The dropout did not happen in that run, so this does not show whether voltage played a part in the earlier ones.
- One under-voltage warning was logged earlier, around when USB devices were plugged back in. Keep watching it.
- The Pi 3 only reports "below about 4.63 V", not the actual voltage.
- Motor driver supply read 22.6 to 22.7 V at the logged points (snapshots).

## Smaller

- `record_camera.sh` lets ffmpeg read standard input. Run from a piped script, it swallows the rest of the script. Adding `-nostdin` would fix it.
- `azd_max_rpm_test.py` does not handle SIGHUP, unlike `azd_speed_test.py`, so a dropped SSH session would skip its safety stop.
- Camera delivers about 17 frames per second, not the 30 requested.
