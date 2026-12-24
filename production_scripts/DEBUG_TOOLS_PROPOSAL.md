# Debug tools: manual

> **Status, 2026-12-24: built.** The tools are in `debug_tools/` and install with both releases. The motor
> tools (`debug_motor.py --spin`, `debug_noise.py`) have **not** been run on the machine yet.
>
> **Camera focus:** `ssh -t <user>@<pi address> python3 -B flume_app/debug_camera.py --focus`, open the address it
> prints, turn the lens until "detail" is highest, then Ctrl+C.

**(?)** marks anything not confirmed from the code. Pass limits marked (?) are starting values to set on site.

Each tool tests one part of the machine and prints `PASS`, `FAIL` or `REFUSED` with the reason.

## 1. Which tool do I need?

| Symptom | Run | Then look at |
| --- | --- | --- |
| Don't know what is wrong | `debug_all.py` | The first FAIL in the list |
| Before a run on site | `debug_all.py`, then `debug_motor.py --spin` | |
| "... is not connected" | `debug_ports.py` | USB lead, hub, the device's own power |
| Latching REC does nothing | `debug_esp32.py` | If it passes: `journalctl -u flume -b` for `refused` and its reason |
| Lamp never comes on | `debug_lamp.py` | If it passes, the run was probably refused: `journalctl -u flume -b` |
| Lamp goes off during a run | `debug_health.py`, `debug_esp32.py` | `esp32_link_lost` in the log: USB lead or Pi power |
| No turbidity data, or it comes and goes | `debug_td320.py --duration 300` | If it passes with the motor still: `debug_noise.py` |
| No FlowTracker data | `debug_flowtracker.py` | Instrument power, battery voltage, repeated boot screens |
| Picture black, washed out or blurred | `debug_lamp_camera.py` | Open the saved pictures |
| No video file | `debug_camera.py` | USB lead, free space |
| Motor will not start | `debug_motor.py` (read only) | Alarm code, READY, supply voltage |
| Motor sounds wrong or wrong speed | **Release REC. If it keeps turning, cut the driver power.** Then `debug_motor.py` | Alarm code |
| Pi slow, restarts, or USB devices vanish | `debug_health.py` | Under-voltage, temperature, free space |
| Monitor page (port 8080) does not open | `systemctl status flume-monitor` | Same network? Pi switched on? |

## 2. How to run a tool

1. Release REC. Wait until no run is going.
2. From the laptop: `ssh -t <user>@<pi address>`
3. Run the tool: `python3 -B ~/flume_app/debug_td320.py`
4. Read the last line. **Wait for `flume.service restored` before touching REC.**
5. To copy results, on the laptop: `scp -r <user>@<pi address>:flume_data/debug/<folder> .`

**After "restored", REC is live again: latching it starts a real run and turns the motor.**

Stop any tool early with Ctrl+C. It tidies up and restores the service.

| Exit code | Meaning |
| --- | --- |
| 0 | PASS |
| 1 | FAIL |
| 2 | REFUSED: nothing was tested |
| 130 | Stopped by the operator |

Options every tool has:

| Option | Default | Meaning |
| --- | --- | --- |
| `--out` | `~/flume_data/debug/` | Where results go |
| `--help` | | Lists the options |

Each test makes a folder `<tool>_YYYYMMDD-HHMMSS/` with `result.json` (settings, measurements, each check, release
version), `tool.log`, and the files listed below. This is outside `sessions/`, so tests never mix with real
runs. Nothing is deleted automatically.

## 3. The tools

| Tool | Tests | Stops flume.service | Motor turns | Time (est.) |
| --- | --- | --- | --- | --- |
| `debug_all.py` | Everything except motion | yes | no | 4 min |
| `debug_ports.py` | USB devices present | no | no | 5 s |
| `debug_health.py` | Pi power, heat, disk, clock | no | no | 30 s |
| `debug_td320.py` | Turbidity sensor | yes | no | 1 min |
| `debug_flowtracker.py` | FlowTracker | yes | no | 1 min |
| `debug_camera.py` | Webcam | yes | no | 20 s |
| `debug_lamp.py` | White LED ring | yes | no | 30 s |
| `debug_lamp_camera.py` | Picture with the light on | yes | no | 30 s |
| `debug_esp32.py` | REC button and ESP32 link | yes | no | 1 min |
| `debug_motor.py` | Driver; motion with `--spin` | yes | **only with `--spin`** | 10 s; 40 s with `--spin` |
| `debug_noise.py` | Whether the motor disturbs the sensors | yes | **yes** | 5 min |

### debug_all.py: check everything

Runs ports, health, motor (read only), TD320, FlowTracker, camera, lamp with camera, and the ESP32 link without
button presses. Stops the service once and restores it once. Carries on after a failure.

- **Options:** `--skip NAME` (repeatable; default none)
- **Saves:** one folder with a subfolder per test, and a combined `result.json`
- **Pass:** every test passes. Skipped tests are listed as SKIPPED, never as passed.
- **Reuses:** the other tools
- **Example:** `python3 -B ~/flume_app/debug_all.py --skip flowtracker`

### debug_ports.py: USB devices

Checks that all five devices are present, and which program holds each one. Opens nothing, so it is safe at any
time, even during a run. Lists USB serial devices it does not recognise.

- **Options:** none
- **Saves:** `ports.json`
- **Pass:** ESP32, TD320, FlowTracker, motor adapter and `/dev/video0` all exist
- **Note:** the expected names include each adapter's serial number. A **replacement adapter shows as missing
  plus one unknown device**, and the name must then be changed in the code.
- **Reuses:** the `PORTS` list in `flume_monitor.py`
- **Example:** `python3 -B ~/flume_app/debug_ports.py`

### debug_health.py: Pi and power

Safe at any time, even during a run.

- **Options:** `--duration 30` (seconds of sampling)
- **Saves:** `health.csv` (time, under-voltage, temperature), plus uptime, free space and clock state
- **Pass:**
  - no under-voltage during the test (the Pi only reports "below about 4.63 V", not the voltage)
  - temperature below 75 C (?)
  - enough space for the installed schedule: about 16 GB for `production`, 1 GB for `test_production`
  - clock synchronised, otherwise a **warning**: the Pi has no battery clock, so times may be wrong off-network
- Under-voltage earlier in this boot is a warning, not a failure.
- **Reuses:** `under_voltage()` and the space rule in `flume_service.py`; kernel-log count in `concurrency_test.py`
- **Example:** `python3 -B ~/flume_app/debug_health.py --duration 120`

### debug_td320.py: turbidity sensor

Listens to the sensor, which sends records by itself.

- **Options:** `--duration 60` (seconds), `--max-gap 15` (seconds allowed without a record)
- **Saves:** `td320.csv` (turbidity, temperature, raw amplitudes, status code) and the longest gap
- **Pass:** at least one record, no gap over `--max-gap` (including start and end), no malformed records, turbidity is
  a number
- **Shown but not judged:** the value itself (no reference in the repo) and the status code (meaning (?))
- **Reuses:** `td320_collect.py`. That script exits 0 even with no data, so the tool counts the rows itself.
- **Example:** `python3 -B ~/flume_app/debug_td320.py --duration 300`

### debug_flowtracker.py: FlowTracker

Asks the instrument who it is, then requests batches of samples.

- **Options:** `--duration 45` (seconds), `--interval 3` (pause between batches), `--samples 3` (per batch)
- **Saves:** `flowtracker.csv` (temperature, pressure, battery and external volts, pitch, roll, accelerometer) and
  `flowtracker.log`
- **Pass:** it identifies as an ADV, at least 3 batches arrive, and no boot screen (`YBOOT`) appears after the first
  good batch
- **Shown but not judged:** battery voltage (safe minimum (?))
- **Note:** the existing code collects these status readings only. **It does not collect water velocity**, so a pass
  does not prove velocity measurement.
- **Reuses:** `flowtracker_ascii_test.py`
- **Example:** `python3 -B ~/flume_app/debug_flowtracker.py --duration 120`

### debug_camera.py: webcam

Records a short clip with the same settings as a real run (1280x720 MJPEG), and saves one still.

- **Options:** `--duration 10` (seconds), `--min-fps 12`
- **Saves:** `camera.mkv`, `still.jpg`
- **Pass:** the clip opens, is 1280x720, and averages at least `--min-fps`. The camera is asked for 30 but
  delivers about 17, so 17 is normal.
- **Does not judge** whether the picture is good. Use `debug_lamp_camera.py`.
- **Reuses:** the `ffmpeg` command in `run_experiment.py` and frame count in `concurrency_test.py`
- **Example:** `python3 -B ~/flume_app/debug_camera.py --duration 30`

### debug_lamp.py: light

Turns the lamp on, off, then on again and goes silent, to prove the ESP32 switches it off by itself.

- **Options:** `--seconds 5` (time on), `--no-ask` (skip the question)
- **Saves:** `esp32_events.txt`
- **Pass:** the ESP32 reports `lamp on` and `lamp off`; after the Pi goes silent it reports `lamp off` 5 s after the
  last message (1 s tolerance (?)); and you answer yes to "Did the whole ring light up white?"
- With `--no-ask` the light itself is **not** proven: the ESP32 reports the command, not the LEDs.
- **Note:** brightness is fixed in the ESP32 program (30 out of 255). Changing it means reflashing.
- **Reuses:** `Link` in `flume_service.py`
- **Example:** `python3 -B ~/flume_app/debug_lamp.py --seconds 20`

### debug_lamp_camera.py: is the picture usable with the light on?

Takes one picture with the lamp off and one with it on, then compares them. Run it with the camera in its real
position and, if possible, in the water.

- **Options:** `--settle 3` (seconds for the camera to adjust), `--min-brightness 40`, `--max-brightness 215`
  (average, 0 to 255), `--min-change 10`
- **Saves:** `lamp_off.jpg`, `lamp_on.jpg`, brightness figures for both
- **Pass:** lamp-on brightness is between the two limits, and differs from lamp-off by at least `--min-change`.
  All limits (?).
- **Always open `lamp_on.jpg`.** The numbers catch a black or washed-out picture. They do not catch blur, glare
  or a camera pointing the wrong way.
- **Note:** automatic exposure (?) may hide the difference in a bright room. Cover the camera or set `--min-change 0`.
- **Reuses:** `Link`, the camera command, and `ffmpeg`'s own brightness measurement (`signalstats`), so no new package
- **Example:** `python3 -B ~/flume_app/debug_lamp_camera.py --settle 5`

### debug_esp32.py: REC button and link

Asks you to latch and release REC while it watches. The service is stopped, so **this cannot start a run**.

- **Options:** `--presses 3`, `--timeout 60` (seconds), `--link-only` (no presses)
- **Saves:** `button.csv` (time, level), `esp32_events.txt`
- **Pass:** a button message at least every 1.5 s (normal is 0.5 s); exactly the requested presses seen, no extras;
  the ESP32 did not restart during the test
- The ESP32's own log may say "start requested" here. Ignore it: only the service starts runs.
- Opening the port may restart the ESP32 (?), so the tool counts restarts only after the first message.
- **End with REC released.**
- **Reuses:** `Link` and `Button` in `flume_service.py`
- **Example:** `python3 -B ~/flume_app/debug_esp32.py --presses 5`

### debug_motor.py: motor and driver

**Without `--spin` it only reads:** alarm, READY, supply voltage, speed. **With `--spin` the motor turns.**

- **Options:**

| Option | Default | Limit |
| --- | --- | --- |
| `--spin` | off | |
| `--rpm` | 5 (gearbox output, the slowest real stage) | 33 (the fastest real stage) |
| `--seconds` | 20 | 120 |
| `--ramp` | 5 | at least 1, and shorter than `--seconds` |
| `--current` | 100 % (as in real runs) | 100. Earlier unloaded tests used 30 |

- **Saves:** `motor.csv` (target and actual rpm, supply, alarm)
- **Pass, read only:** driver answers, no alarm, READY, supply at least 21 V, motor still
- **Pass, with `--spin`:** also holds speed within 5 % (or 50 Hz, whichever is larger) after the ramp, and the stop is
  confirmed
- It never resets an alarm. No reset tool exists; today that is done by hand.
- **Reuses:** `Motor`, `run_schedule` and `stop_motor` in `run_experiment.py`, with a one-stage schedule
- **Example:** `python3 -B ~/flume_app/debug_motor.py --spin --rpm 8 --seconds 30`

### debug_noise.py: does the motor disturb the sensors?

For the open fault where the TD320 sometimes goes silent (`data_collection/POTENTIAL_ISSUES.md`). Records both sensors
with the motor still, turning, then still again.

- **Options:** `--phase 90` (seconds each, maximum 120), `--rpm 5` (maximum 33)
- **Saves:** `td320.csv`, `flowtracker.csv`, `motor.csv`, `health.csv`, a table per phase
- **Pass:** in every phase, no TD320 gap over 15 s, and at least 80 % of the first phase's record rate while turning
- One pass proves little, since the fault comes and goes. Repeat it several times.
- Same motor safety rules and confirmation as `debug_motor.py --spin`.
- **Reuses:** ideas and checks from `concurrency_test.py`; `Recorders` and `run_schedule`
- **Example:** `python3 -B ~/flume_app/debug_noise.py --phase 120`

## 4. Rules every tool follows

### 4.1 Stopping and restoring flume.service

In standby the service holds only the ESP32 port. It opens the sensors, camera and motor when a run starts. Every tool
that opens a device still stops it, so that latching REC cannot start a run in the middle of a test.

1. **Refuse if a run is in progress.** Same test as `install.sh`: the last main event in either
   `system_events.jsonl` is `start_requested`. There is no force option.
2. **Refuse if a finished run is waiting for REC to be released** (`/run/flume/awaiting_release` exists). See 4.3.
3. **Refuse if another debug tool is running** (a lock file in `~/flume_data/`).
4. Note whether the service was running, then set a **safety timer** in systemd that starts it again after the tool's
   maximum time plus a margin. This covers a tool that is killed outright. (?) To be proven on the Pi.
5. Repeat check 1, then `sudo -n systemctl stop flume`.
6. Test.
7. **Always restore**, on pass, fail, error, Ctrl+C or a dropped SSH connection: stop the motor, lamp off, close the
   ports, start the service, wait for its `ready` event, cancel the timer.

If the service was already stopped, it stays stopped and the tool says so. If restoring fails, the tool prints
`FLUME.SERVICE IS NOT RUNNING` and the command `sudo systemctl start flume`. A power cycle also restores it.

The monitor page stays up during tests. It shows the service as inactive, and its ESP32 details are out of date until
the service returns. Do not install a release during a test: the installer starts the service.

### 4.2 Motor safety

- Motion needs `--spin` **and** typing `SPIN` at the prompt. There is no option to skip it, and it refuses without a
  terminal. `debug_noise.py` asks the same way.
- The prompt states speed and time, and asks you to confirm: flume clear, hands away, someone at the driver's power
  switch.
- Low default speed, hard limits on speed and time.
- The driver must be healthy and still before it moves.
- Ctrl+C, closing the terminal or a lost SSH connection ramps the motor down: about 5 to 10 s with the default ramp.
- **Driver watchdog:** if the Pi goes silent for 5 s, the driver stops the motor itself. `SYSTEM_DESIGN.md` records
  this as confirmed at 5 rpm only; a comment in the code still says not proven. It leaves alarm `85h`, which must be
  reset before the next run.
- If you see `STOP NOT CONFIRMED`, **cut the driver power**.
- REC does **not** stop the motor during a debug tool. Use Ctrl+C.

### 4.3 REC and the service restarting

| When the service comes back | What happens | Why |
| --- | --- | --- |
| REC latched | Nothing starts | It must first see REC released for 0.5 s, then latched for 2 s |
| REC then released | No shutdown | Shutdown only follows a button-started run |
| REC latched after that | **A real run starts** | This is normal operation |
| A finished run was still waiting for release, REC now released | **The Pi shuts down** after 3 s | The waiting mark survives a service restart |

The last row is why tools refuse in that state. Release REC, let the Pi shut down, switch POWER off and on, then test.

Tools never start a run, never shut the Pi down, and never remove the waiting mark. If REC is latched when a tool
ends, it reminds you to release it.

### 4.4 Lamp

The ESP32 turns the lamp off when the Pi is silent for 5 s. So the lamp tools send `LAMP 1` every second for as long
as it should stay on, and the lamp going off after a crashed tool is normal.

## 5. Where the tools live

- Source in a new folder `production_scripts/debug_tools/`: one file per tool, plus `debug_common.py` (section 4 rules)
  and `test_debug_tools.py`.
- Add them to the `CODE` list in `build_releases.py`. They then ship in both releases and land in `~/flume_app/`, next
  to the code they reuse, always at the same version.
- Add the new tests to `install.sh`, so a broken tool blocks the install.
- Installed the usual way: see `releases/README.md`. That needs internet on the Pi, so **install before going to site**.
- No new Python packages. The motor tools use the same limits in both releases.

## 6. Build order and effort

Rough estimates for one developer, not counting waiting for access to the machine.

| Step | What | Effort |
| --- | --- | --- |
| 1 | `debug_common.py`: refuse, stop, restore, results. Test Ctrl+C, dropped SSH and `kill -9` on the Pi | 1 day |
| 2 | `debug_ports.py`, `debug_health.py` | 0.5 day |
| 3 | `debug_td320.py`, `debug_flowtracker.py` | 0.5 day |
| 4 | `debug_esp32.py`, `debug_lamp.py` | 0.5 day |
| 5 | `debug_camera.py`, `debug_lamp_camera.py`, limits set with real pictures | 1 day |
| 6 | `debug_motor.py`: read only first, then `--spin` with someone at the power switch | 1 day |
| 7 | `debug_all.py`, release and installer changes | 0.5 day |
| 8 | `debug_noise.py` | 0.5 day |

Total about 5 to 6 days. Steps 1 to 4 already cover most site faults.

**To settle while building:** the camera limits, FlowTracker minimum battery voltage, TD320 status codes, whether
opening the port restarts the ESP32, and whether an alarm reset tool is wanted.

## 7. Until the tools exist

These use only what is installed now.

| Check | Command on the Pi |
| --- | --- |
| Overview | Monitor page on port 8080 |
| Service log | `journalctl -u flume -b` |
| USB serial devices | `ls -l /dev/serial/by-id/ /dev/video0` |
| Pi power (`0x0` is good) | `vcgencmd get_throttled` |

The commands below need the service stopped. First make sure no run is in progress, and that no finished run is waiting:
`ls /run/flume/awaiting_release` must say "No such file". Then:

```sh
sudo systemctl stop flume
python3 -B ~/flume_app/td320_collect.py --duration 60 --output ~/td320_check.csv
python3 -B ~/flume_app/flowtracker_ascii_test.py --output ~/flowtracker_check.csv
python3 -B ~/flume_app/run_experiment.py --check     # reads the motor driver, no motion
sudo systemctl start flume                           # do not forget this
```

Never run `run_experiment.py` without `--check`, or `azd_speed_test.py`, unless you mean to turn the motor.
