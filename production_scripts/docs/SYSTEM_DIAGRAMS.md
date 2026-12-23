# Flume rig: system diagrams

Drawn from the code (`flume/`, `esp32-flume/`, `data_collection/`). Dashed or "planned" means not built.
"To confirm" means the code and documents do not say.

Excalidraw versions (open at excalidraw.com): [wiring_and_comms.excalidraw](wiring_and_comms.excalidraw),
[run_sequence.excalidraw](run_sequence.excalidraw).

**As deployed today:** `flume.service` runs with `--dry-run --bench --stage-seconds 15 --settle 10`.
The motor is simulated, a missing sensor is only a warning, and stages are short.

## 1. Wiring and communications

```mermaid
flowchart LR
    BAT["Battery<br/>voltage to confirm"] -->|DC| PDU["PDU<br/>output voltages to confirm"]
    PDU -->|"to confirm"| CONV["DC converter"]
    CONV -->|"5.1 V"| PI["Raspberry Pi 3B+<br/>flume.service"]
    PDU -->|"22.6 V read at driver"| DRV["AZD-KD driver"]
    PDU -->|"to confirm"| TD["TD320"]
    PDU -->|"to confirm"| FT["FlowTracker"]
    DRV <-->|"motor cable, to confirm"| MOT["AZM66AK-TS20 motor<br/>20:1 gearbox"]

    PI <-->|"USB to RS-485, Modbus RTU 115200 8E1, slave 1"| DRV
    PI <-->|"USB-serial (Prolific) 9600 8N1 XON/XOFF"| TD
    PI <-->|"USB-serial (FTDI) 230400 8N1"| FT
    PI <-->|"USB V4L2, MJPEG 1280x720"| CAM["USB camera"]
    PI <-->|"USB serial 115200: BTN, EV up, LAMP down"| ESP["ESP32"]

    BTN["Latching button"] -->|"GPIO23 to GND, internal pull-up"| ESP
    ESP -->|"GPIO13 data"| RING["White LED ring, 24 LEDs<br/>supply to confirm"]

    RTC["RTC DS3231 (planned)"] -.->|I2C| PI
    LEAK["Leak sensor (planned)"] -.-> ESP
```

- **The Pi decides.** The ESP32 reports the button and switches the light. It keeps no run state.
- The LED ring is a plain white work light, on while a session is recording.
- The camera is asked for 30 fps and delivers about 17.

## 2. Sequence from power on

```mermaid
sequenceDiagram
    actor You
    participant B as Button
    participant E as ESP32
    participant P as Pi service
    participant S as TD320 + FlowTracker
    participant C as Camera
    participant M as Motor driver
    participant F as Session folder

    You->>P: power on (battery, PDU)
    Note over E: boots in about 1 s, ring off
    E->>P: BTN 0 or 1 (on change and every 500 ms)
    Note over P: boot time not measured. Lock, mark interrupted sessions,<br/>stop motor if turning (not in dry run), log ready
    P->>E: LAMP 0 (every 1 s, the Pi heartbeat)
    E->>P: EV lines (held until the Pi is alive)

    alt latched before the Pi is ready
        You->>B: latch
        B->>E: GPIO23 LOW
        Note over E: no LAMP in last 3 s: log "ignored"
        Note over P: not armed. Release for 0.5 s, then latch again
    end

    You->>B: latch down (after a release)
    B->>E: GPIO23 LOW (50 ms debounce)
    E->>P: BTN 1
    Note over P: held 2 s: start
    Note over P,M: preflight: disk space, Pi under-voltage, ports exist, driver ready and at least 21 V
    alt preflight fails
        Note over P: log "refused". No session folder
    else passes
        P->>F: new session folder, run.json, events.jsonl
        P->>S: start loggers
        P->>C: start ffmpeg
        S->>F: td320.csv, flowtracker.csv
        C->>F: camera/seg_000.mkv
        Note over P,C: wait up to 40 s for real data. Refused if none (unless --bench)
        P->>E: LAMP 1 (ring steady white)
        Note over P: accepted. Settle 300 s (service file 10 s)
        You->>S: lower the unit, keep hands clear
        P->>M: communication timeout 5000 ms (not yet proven)
        loop 9 stages, 5 to 33 rpm, 10 min each (service file 15 s)
            P->>M: set speed, 10 s ramp
            M-->>P: status every 1 s
            P->>F: motor.csv
        end
        P->>M: ramp to 0 in 10 s, timeout back to 0
        P->>E: LAMP 0
        P->>S: SIGINT (kill after 20 s)
        P->>C: SIGINT (kill after 20 s)
        P->>F: summary.json
    end

    opt release to stop or cancel
        You->>B: release
        E->>P: BTN 0
        Note over P: released 3 s
        P->>M: ramp to 0 if running
        P->>F: summary.json "stopped" or "cancelled"
    end

    opt power cut mid-run
        Note over You,F: everything stops. No summary.json
        You->>P: power returns
        P->>F: summary.json "interrupted"
        Note over P,M: motor is not restarted
    end
```

Other failures:

| What happens | Result |
|---|---|
| Driver alarm, speed not held, or supply below 21 V | motor ramps down, outcome `fault` |
| A sensor or the camera goes silent (30 s) or exits | logged, run carries on |
| Pi under-voltage during a run | logged, run carries on |
| ESP32 USB lost | run carries on, the button cannot stop it, ring goes off after 5 s |
| **Pi crashes or RS-485 drops** | **motor keeps turning** unless the 5 s driver timeout works. It is set in code but **not proven**. Be ready to cut driver power |
| Power cut | `events.jsonl` is synced line by line. CSVs may lose the last lines. Finished 5-minute video pieces should survive |

Planned: `HELLO`/`HB`/`START n`/`ACK`/`ST` messages with checksums, preflight retried at boot until ready,
instrument reply checks, restarting a silent recorder, and a 10 s hold for safe shutdown.

## 3. States

The code has no named state variable. These are the phases it moves through; the labels in quotes
are the outcomes it writes.

```mermaid
stateDiagram-v2
    [*] --> Booting: power on
    Booting --> Disarmed: service logs ready
    Disarmed --> Armed: released 0.5 s
    Armed --> Preflight: latched 2 s
    Preflight --> Disarmed: "refused"
    Preflight --> StartingRecorders: checks pass
    StartingRecorders --> Disarmed: no data "refused"
    StartingRecorders --> Disarmed: released 3 s "cancelled"
    StartingRecorders --> Settling: data arriving, light on
    Settling --> Disarmed: released 3 s "cancelled"
    Settling --> Running: settle time over
    Running --> Stopping: all stages done "complete"
    Running --> Stopping: released 3 s "stopped"
    Running --> Stopping: driver problem "fault"
    Stopping --> Disarmed: files closed, light off
```

Motor turns only in Running and while ramping down in Stopping. After any run the button must be
released once before the next start. A power cut in any phase leads back to Booting, and an
unfinished session is marked `interrupted`.

## 4. Session folder

The data folder is `~/flume_data` by default.

```
flume_data/
  lock                        only one service at a time
  system_events.jsonl         every event from the Pi and the ESP32, all runs
  sessions/
    S0001_YYYYMMDD-HHMMSS/    counter first, so order survives a wrong clock
      run.json                schedule, flags, warnings
      events.jsonl            this session's events, including the button press
      motor.csv               stage, target and actual rpm, supply, alarm (from motor start)
      td320.csv               turbidity, TSS, temperature
      flowtracker.csv         temperature, pressure, battery, tilt (no velocity)
      camera/seg_000.mkv ...  5-minute pieces
      td320.log  flowtracker.log  camera.log
      summary.json            outcome, times, file sizes and row counts
```

`summary.json` outcomes: `complete`, `stopped`, `cancelled`, `refused`, `fault`, `interrupted`.
A missing file means that instrument was skipped or had not started.
