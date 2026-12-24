# Underwater flume: system design (draft for review)

Status: **design only**. Items marked *(built)* exist and have been tried. Everything else is proposed.
Items marked **[D#]** are decisions for you, listed at the end with a suggested answer.

## 1. The one rule

**The Pi decides. The ESP32 asks and watches.**

| | Raspberry Pi 3B+ | ESP32 |
|---|---|---|
| Owns | motor driver, sensors, camera, files, run state | button, lamp |
| Decides | whether a run may start, when it ends | when a button press is deliberate |
| Protects against | two runs, two programs on one port | bounce, double press, press before ready, silent Pi |

The ESP32 cannot see the motor or sensor ports, so it cannot by itself prevent races between them.
The Pi does that with one service, one lock and exclusive serial ports.

```
Battery -> PDU -+-> motor driver + motor
                +-> sensors
                +-> 5.1 V converter -> Pi 3B+ -- USB serial --> ESP32 --> lamp
                                        |                        ^
                                        +-- RS-485, USB, camera   +-- record button
```

## 2. What happens, from power on

| Step | Who | What | Time |
|---|---|---|---|
| 1 | PDU | everything powers up | 0 s |
| 2 | ESP32 | boots, lamp off, sends `HELLO`, ignores the button | about 1 s |
| 3 | Pi | boots, systemd starts `flume.service` | not yet measured; use `systemd-analyze` |
| 4 | Pi | preflight checks, retried for up to 90 s while instruments wake | |
| 5 | Pi | all pass: state `READY` | |
| 6 | you | latch the button down and leave it there 2 s **[D1]** | |
| 7 | ESP32 | sends `START`; gives up if not acknowledged within 3 s | under 1 s |
| 8 | Pi | re-checks, starts recorders, confirms each is writing, lamp on | about 15 s |
| 9 | Pi | lamp stays on: a plain white light, it never blinks | |
| 10 | you | lower the unit; it records a baseline while sediment settles **[D2]** | set in the schedule |
| 11 | Pi | motor runs the RPM sequence *(sequence built)* | 90 min |
| 12 | Pi | ramps down, closes files, marks the run complete, lamp off | about 20 s |

Recorders start **before** you lower the unit, so a failure shows while you can still fix it.
The motor starts on a timer, so keep hands clear. Later it can also wait for the FlowTracker to report
depth and a steady tilt.

## 3. Communication

USB serial, 115200 baud, both directions, one text line per message with a checksum (motor noise can
corrupt characters): `TYPE args*XX`, where `XX` is the XOR of the characters before `*`.

| From | Message | Meaning |
|---|---|---|
| ESP32 | `HELLO <boot_id>` | I have just started; tell me the state |
| ESP32 | `HB` every 1 s | I am alive |
| ESP32 | `START <n>` / `STOP <n>` | button request, `n` counts up |
| Pi | `ST <state>` every 1 s | current state (this is the Pi heartbeat) |
| Pi | `ACK <n>` | request `n` received; a repeat of `n` does nothing |
| Pi | `LAMP 0` / `LAMP 1` | lamp off / white |

A request is identified by `boot_id` plus `n`, and the Pi answers accepted or refused.
Checksums and a `STOP` button can wait until after the first test.

Opening the port can restart the ESP32. That must be harmless: it keeps no run state, sends `HELLO`,
and the Pi tells it what to show. A restarting ESP32 never counts as a button press.

## 4. States

```
BOOT -> PREFLIGHT -> READY -> STARTING -> SETTLING -> RUNNING -> STOPPING -> READY
              \________________\__________\__________\___________\-----> FAULT
```

| State | Button does | Motor |
|---|---|---|
| BOOT, PREFLIGHT, FAULT | nothing | still |

On every start the service first commands 0 rpm and confirms it, because a restart during a run
would otherwise find the motor still turning. Failed checks keep retrying; they never strand you.
| READY | latched for 2 s: start | still |
| STARTING, SETTLING | released for 3 s: cancel | still |
| RUNNING | released for 3 s: stop **[D1]** | turning |
| STOPPING | nothing | ramping down |

Button rules (latching button): the level is the request, latched = record, released = stop. 50 ms
debounce. A button already latched at boot does nothing until it has been released once, so a power
cut cannot restart a run. After a run ends by itself, release and latch again to start another. The
Pi ignores `START` unless it is `READY`.

## 5. Preflight: independent checks first

These do not depend on each other, so they run in parallel, each with its own timeout and result.

| Check | Pass when | If it fails |
|---|---|---|
| Schedule file | loads and is in range *(built)* | block |
| Storage | writable, room for the whole run *(built)* | block |
| Clock | later than the previous run | warn only **[D3]** |
| Pi power | no under-voltage now | block; keep logging through the run |
| Motor driver | answers, no alarm, ready, still, supply at least 21 V *(built)* | block |
| TD320 | one valid record within 10 s | block **[D4]** |
| FlowTracker | identifies itself and returns a sample | block **[D4]** |
| Camera | captures one frame | block |
| ESP32 | heartbeat both ways | block |

Then, **in order**, because each needs the one before:

1. Take the run lock (`flock`), so a second run cannot start.
2. Create the run folder and write `run.json` with the check results.
3. Start the sensor loggers; wait for a first row from each.
4. Start the camera; wait for its file to grow.
5. Lamp on, then check power and the camera again with the lamp drawing current.
6. Settle, read the motor driver again, then start the sequence.

If any step fails or a stop arrives, undo in reverse: motor, lamp, camera, sensors, lock.

## 6. Recording

Each instrument has its own process, so one failing does not stop the others *(built)*.
During a run a silent or exited recorder is logged and restarted; the motor carries on **[D4]**.

```
/home/locke/flume_data/
  next_run                          run counter, so order survives a wrong clock
  runs/
    0007_20261223T150414/
      run.json                      schedule, code version, check results, how it ended
      events.jsonl                  every state change, warning and button request
      motor.csv                     stage, target and actual RPM, supply, alarm
      td320.csv
      flowtracker.csv
      camera/seg_000.mkv ...        5-minute pieces
      logs/td320.log ...
      COMPLETE                      missing means the run was interrupted
```

- Add `monotonic_s` (seconds since the run began) to every CSV, so streams line up even if the clock is wrong.
- Write the camera as 5-minute MKV pieces. Today it writes one MP4, which is likely unreadable if power is cut.
- One logger owns the TD320 port from boot, so preflight does not close and reopen it. Log its raw bytes.
- Allow about 15 GB per 90-minute run.

## 7. What can go wrong underwater

| Failure | Today | Needed |
|---|---|---|
| **Pi crashes or USB-RS485 drops** | **motor keeps turning at its last speed** | the driver's Modbus communication timeout (section 7a) |
| Power switched off mid-run | files and SD card can be damaged | camera segments; a shutdown step before power off (hold button 10 s when `READY`) |
| Power returns mid-deployment | nothing restarts | mark the old run interrupted; **do not restart the motor by itself [D5]** |
| TD320 goes silent *(seen twice)* | warning only | restart the logger, log it, find the cause before the field |
| Battery runs low | motor aborts below 21 V | check battery capacity against 90+ minutes; stop cleanly and keep the data |
| No network underwater | SSH and Wi-Fi are gone | everything runs on the Pi alone; copy data after surfacing |
| You cannot tell if it started | lamp is only a light | the lamp comes on only once recording has started |
| Water gets in | not detected | consider a leak sensor on an ESP32 pin |

### 7a. Motor failsafe: do this first

The reviewer read in Oriental Motor's AZ function manual (HM-60262-8E) that the driver has a Modbus
communication timeout at registers `138Ah/138Bh`: 1 to 10000 ms, **default 0 = off**; on expiry it
raises alarm `85h` and stops the motor. **Confirmed on your driver at 5 rpm (2026-12-23):** it brakes at
the operation's stop rate. The alarm then has to be reset before the next run.

- Set it to about 5 s before motion, and back to 0 once stopped.
- Fix `stop_motor()` first: it sleeps 11 s without talking to the driver, which would trip the timeout.
- Not known: whether that stop is ramped or abrupt (it matters for the sediment bed).
- By default three RS-485 errors in a row also stop the motor, so electrical noise could end a run.
- An ESP32-controlled power relay is left out for now: an ESP32 restart could cut the motor.

### 7b. Other gaps

- **The FlowTracker records no water velocity.** The code only sends `Sensors` (temperature, pressure,
  battery, tilt, accelerometer). Confirm whether the client needs velocity **[D7]**.
- 24 white LEDs can draw about 1.4 A at full brightness: give the lamp its own 5 V supply and cap it.
- A single reading below 21 V aborts a run; require several in a row.
- Water or pressure could close the button and stop a run; the button enclosure must be sealed and rated for depth.

## 8. Test plan, in order

Do not move to the next step until the current one passes.

| # | Test | Motor | Pass when |
|---|---|---|---|
| 1 | Button -> ESP32 -> Pi -> `run_experiment.py --stage-seconds 15` with the motor driver powered off, 10 times, with early press, double press, long hold | still | exactly one complete run folder per valid press |
| 2 | Set the driver timeout; run 5 rpm unloaded with someone at the power cut; unplug USB-RS485, then `kill -9` the service | turns | **motor stops within about 5 s, both ways** |
| 3 | 30 minutes, 5 to 33 rpm, logging TD320 raw bytes and Pi voltage | turns | RPM follows target, no TD320 gap |
| 4 | Pull each sensor, the ESP32 and the camera during a run | turns | warning logged, others keep recording |
| 5 | Full 90-minute run on battery | turns | complete data, battery margin left |
| 6 | Shallow water, sealed, then field | turns | as test 5, and no water inside |

**Do not submerge it until test 2 passes.**

## 9. Still to build

1. `flume.service`: one program for the states, the ESP32 link and the run. It replaces `esp32-link`.
2. ESP32 firmware: button, hold timing, messages, white lamp. It replaces the status colours.
3. Preflight checks, run folders, camera segments, `monotonic_s`.
4. The driver communication timeout (section 7a). **Do this before unattended or underwater runs.**

## Decisions for you

| # | Question | Suggested |
|---|---|---|
| D1 | The button is latching. Are 2 s to start and 3 s to stop right? | yes |
| D2 | How long after the lamp comes on before the motor starts, to lower the unit and let sediment settle? | 5 min, editable; ask the client |
| D3 | The Pi has no battery clock. Add an RTC module? | yes (DS3231) |
| D4 | Does a failed sensor block the start, and stop a run? | block the start; do not stop a run |
| D5 | After a power cut, resume the motor? | no |
| D6 | May the lamp blink to confirm a press? | **decided: no** |
| D7 | Does the client need FlowTracker water velocity? | ask before building |

Button wiring: one side to GPIO23, the other to ground, using the internal pull-up (the lamp is on GPIO13).
