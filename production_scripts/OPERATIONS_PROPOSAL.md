# Operations proposal: modes, two buttons, power and operator procedure

Status: **proposal, 2026-12-24.** Built since: shutdown on button release and the two releases (see
`releases/README.md`, which is current where the two differ). Not built: `flume` commands, data pull script,
read-only system partition.

## 1. Decisions in one page

| Topic | Proposal |
| --- | --- |
| POWER switch | Powers the entire system. The Pi boots by itself |
| REC button (latching, ESP32 GPIO23) | Off: **test/standby** environment. Latched: **production** recording |
| Shutdown | Releasing REC after a latch stops the run, saves and shuts the Pi down |
| Safety net | Make the system partition read-only, so a switch-off without shutdown does not corrupt it |
| Lamp | Unchanged: plain white, on while recording. It never blinks or signals anything else |
| Data | Separate folders for production and test, pulled over the network, never deleted automatically |

## 2. The two environments

| | Standby and test (REC released) | Production (REC latched) |
| --- | --- | --- |
| What happens | Waits. Allows test runs, data retrieval, updates, shutdown | Runs the client sequence and records |
| Started by | A laptop command, e.g. `flume test` | Latching REC for 2 s |
| Schedule | 9 speeds x 33 s (about 5 min) | 9 speeds x 10 min (about 90 min) |
| Settle before motor | 10 s | 300 s |
| A sensor missing or silent | Warn and carry on | Refuse to start |
| Code | The working copy | A tagged release |
| Data | `~/flume_data/test/sessions/T0001_...` | `~/flume_data/production/sessions/P0001_...` |

- Releasing REC for 3 s stops the run and shuts the Pi down. To return to standby, switch POWER off and on.
- A test run is refused while REC is latched, and latching REC during a test stops the test first.
- The motor turns in **both**. A test is not simulated.
- Each run records its environment, code version and settings in `run.json`.
- Production code changes only by deploying a release: stop, copy, force to card (`sync`), checksum, restart.

**Today** the button still runs the 5-minute test with sensor failures only warning. That changes to
production only once this is built.

## 3. Buttons

| State | REC | POWER |
| --- | --- | --- |
| Off | Nothing | Switch on: system boots |
| Booting | Ignored; release and latch again | Leave on |
| Standby (never latched) | Latch 2 s: production | Switch off (protected by the read-only system) |
| Recording or run finished | Release 3 s: stop, save, **shut down** | Do not switch off before releasing REC |

### 3.1 How switching off works

Release REC, wait 60 s, switch POWER off. No new parts are needed.

- The release must last 3 s, so a bump does not end a run. A real accidental release does end it, and
  running again needs a power cycle.
- A run that finishes by itself keeps the Pi on until REC is released.
- Power off and on is the only way back to standby and test. If REC is still latched at power-on, nothing
  starts, and releasing it then does **not** shut down. Only releasing after a production start does.
- The lamp going off shows the release was seen. It does **not** show the Pi has finished halting; that is
  what the 60 s wait is for. A small LED on a `gpio-poweroff` pin would show it, if wanted.
- If POWER cuts everything during a run, the motor driver's 5 s timeout stops the motor (proven at 5 rpm
  only) and leaves an alarm that must be reset before the next run.

## 4. Operator procedure

### 4.1 Today (works with what is installed)

Needs a laptop on the same network. Latching runs the 5-minute test on the **real motor**.

1. Check the motor is clear and REC is released. Switch POWER on. Wait 2 minutes.
2. Latch REC for 2 s. The sensors start one by one, the lamp comes on, the motor starts 10 s later.
3. To stop early, release REC for 3 s. Otherwise wait about 5 minutes for the motor to stop.
4. Release REC. The lamp should be off.
5. Shut down: `ssh -t locke@192.168.1.149 sudo shutdown -h now`
6. Wait 30 s. Switch POWER off.

### 4.2 Target (after the changes in section 6)

**Before deployment, on deck**
1. Charge the battery. Switch POWER on with REC released. Wait 2 minutes.
2. `flume status`: free space, clock, all sensors, motor driver, no alarm.
3. Retrieve old data. One 90-minute run is about 11 GB and about 20 GB is free.
4. Run `flume test` and check it passes.
5. Seal the box.

**Production run**
1. Latch REC. Lamp on means recording.
2. The motor starts after the settle time. The run ends by itself.
3. If the lamp does not come on within 2 minutes, go to Recovery.

**Shut down**
1. Release REC and hold it released. The lamp goes off; a run still going stops first.
2. Wait 60 s.
3. Switch POWER off.

**Retrieve data** (switch POWER on and do not latch REC)
1. Run `./pull_data.sh` on the laptop. It refuses while a run is in progress.
2. It copies new sessions, resumes if the link drops, verifies checksums and marks them retrieved.
3. Deleting from the Pi is a separate, confirmed command, allowed only for verified sessions.

### 4.3 Recovery

| Symptom | Do |
| --- | --- |
| Lamp never comes on | Release REC, wait 60 s, switch off and on, latch again. Still off: read `flume status` |
| Power was lost during a run | Switch on. The session is marked `interrupted`. Reset the motor alarm before running again |
| Motor will not start, driver alarm | Find the cause, then reset the alarm (today: by hand over RS-485; proposed: `flume reset-alarm`) |
| Motor sounds wrong | Release REC. If it keeps turning, cut the driver's power |
| Pi unreachable on the network | Switch off and on. Do not latch REC |
| Session has sensor gaps | Do not use it as good data, even if it says `complete`. Check power and leads, repeat |

## 5. Data retrieval layout

```
flume_data/
  system_events.jsonl          both modes, both boards
  production/sessions/P0001_YYYYMMDD-HHMMSS/
  test/sessions/T0001_YYYYMMDD-HHMMSS/
      run.json  events.jsonl  motor.csv  td320.csv  flowtracker.csv  camera/  *.log  summary.json
```

`summary.json` should gain `data_ok`: false when a sensor had a gap or rebooted. Today `complete` only
means the motor schedule finished.

## 6. Build order

1. **Two environments:** REC runs the production settings, `flume test` runs the 5-minute one, separate folders.
2. **Shutdown on release** in the service.
3. **Retrieval and status:** `pull_data.sh`, `flume status`, `flume reset-alarm`, `data_ok`.
4. **Release script** with sync and checksum.
5. **Card protection:** read-only system partition, separate data partition. A power cut has already damaged one file.

Bench tests: release during a run and after one, 10 times each, with no damaged files; switch off in
standby 10 times after step 5.

## 7. Open questions

1. Is a 60 s wait acceptable, or do you want a small LED that shows the Pi has halted?
2. Is it acceptable that running a second time needs a power cycle?
3. Will there be a laptop and network at the flume for retrieval, or must data come off the SD card?
4. Should production refuse to start when the clock is unset? The Pi has no battery clock, so without a network
   its timestamps can be wrong.
