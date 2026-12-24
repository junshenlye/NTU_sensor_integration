# Flume system overview

## 1. Hardware and links

```mermaid
flowchart LR
    SW[POWER switch] -->|powers the whole system| SYS[Flume system]
    REC[REC latching button] -->|GPIO23| ESP[ESP32]
    ESP -->|GPIO13| LAMP[White lamp, 24-LED ring]
    ESP <-->|USB serial 115200| PI[Raspberry Pi 3B<br/>flume.service]
    PI <-->|RS-485 Modbus 115200| DRV[AZD motor driver] --> MOT[Motor + 20:1 gearbox]
    FT[FlowTracker] <-->|USB serial 230400| PI
    TD[TD320 turbidity] -->|USB serial 9600| PI
    CAM[USB webcam] -->|USB video| PI
    PI -->|writes| DATA[(~/flume_data)]
    DATA -->|read only| MON[flume-monitor] -->|UDP broadcast 47802| DASH[dashboard.py on the laptop]
    MON --> BROWSER[Your browser]
```

## 2. What the system does

```mermaid
stateDiagram-v2
    [*] --> Standby: POWER on
    Standby --> Checks: REC released 0.5 s, then latched 2 s
    Checks --> Finished: refused or cancelled
    Checks --> Recording: recorders started, lamp on
    state Recording {
        [*] --> Settle
        Settle --> Stages: settle time over
        Stages --> Stages: next of 9 speeds
        Stages --> RampDown: last stage done
    }
    Recording --> Finished: complete or fault
    Recording --> Release: REC released 3 s (motor ramps down, data saved)
    Finished --> Release: REC released 3 s
    Release --> Shutdown: sudo shutdown -h now
    Shutdown --> PowerOff: wait 60 s, POWER off
    PowerOff --> [*]
```

"Release" means letting the REC button up. A service restart or deploy does not shut the Pi down.

| Release | Run | Settle | Sensor missing or silent |
| --- | --- | --- | --- |
| `test_production` | 9 x 33 s, about 5 min | 10 s | warns, carries on |
| `production` | 9 x 10 min, about 90 min | 300 s | refuses to start |

**The motor is real in both.** `production` has not yet been run.

## 3. Files

### Repo: `production_scripts/`

```text
production_scripts/
├── SYSTEM_OVERVIEW.md            this page
├── SYSTEM_DESIGN.md              design draft
├── OPERATIONS_PROPOSAL.md        modes and operator procedure proposal
├── build_releases.py             builds releases/ from the source folders
├── flume/                        source: main service
│   ├── flume_service.py          button, checks, run, shutdown
│   ├── test_flume_service.py     its tests
│   └── flume.service             systemd unit (releases get their own generated one)
├── data_collection/              source: motor and sensors
│   ├── run_experiment.py         motor schedule and recorders
│   ├── test_run_experiment.py    its tests
│   ├── azd_speed_test.py         motor driver Modbus code and speed test
│   ├── td320_collect.py          turbidity logger
│   ├── flowtracker_ascii_test.py FlowTracker logger
│   ├── run_sensors.py            runs both sensor loggers
│   ├── concurrency_test.py       sensors, camera and motor together
│   ├── record_camera.sh          camera recording script
│   ├── schedule_css.json         the 9 speeds
│   ├── schedule_5min.json        short schedule
│   ├── EXPERIMENT.md             speed sequence notes
│   └── POTENTIAL_ISSUES.md       known issues
├── monitor/
│   ├── flume_monitor.py          sends Pi status to the laptop (UDP 47802)
│   └── monitor.html              dashboard page
│   ├── dashboard.py              laptop: receives Pi and ESP32, serves localhost:8080
├── releases/                     generated: do not edit by hand
│   ├── README.md                 deploy and operator notes
│   ├── install.sh                installs a release on the Pi
│   ├── test_production/          5-minute version
│   └── production/               90-minute version
├── docs/                         diagrams
├── esp32-flume/                  ESP32 firmware for the flume: button and lamp
├── esp32-link/                   heartbeat experiment: is the Pi's OS awake
├── esp32-ring/                   LED ring test
└── esp32-button-test/            latching button test
```

### Raspberry Pi (home folder)

```text
~/
├── flume_repo/                   copy of the repo, updated with git pull
├── flume_app/                    installed release that runs
│   ├── VERSION                   commit and release name
│   ├── flume_service.py          main service
│   ├── flume_monitor.py          sends status to the laptop
│   └── schedule.json             speeds and durations for this release
├── flume_app.old/                previous version
└── flume_data/
    ├── system_events.jsonl       test_production event log
    ├── sessions/S0001_date-time/ one folder per test run
    │   ├── run.json              settings and warnings
    │   ├── events.jsonl          what happened
    │   ├── motor.csv             target and actual speed
    │   ├── td320.csv             turbidity
    │   ├── flowtracker.csv       FlowTracker samples
    │   ├── camera/seg_000.mkv    video, 5-minute pieces
    │   ├── *.log                 recorder output
    │   └── summary.json          outcome and file sizes
    └── production/               same layout, for production runs
```

## 4. Who talks to whom

| From | To | Actual message | When |
| --- | --- | --- | --- |
| ESP32 | Pi | `BTN 1` (latched) / `BTN 0` (released) | on change and every 500 ms |
| ESP32 | Pi | `EV <boot> <ms> <text>` | event for the log |
| Pi | ESP32 | `LAMP 1` / `LAMP 0` | on change and every second |
| Pi | Motor driver | Modbus register writes (speed, ramp, current, 5 s watchdog) | during a run |
| Pi | Motor driver | Modbus register reads (alarm, speed, supply voltage) | checks, then about every second while turning |
| Pi | FlowTracker | carriage return, then `Sensors <samples>,<rate>,<delay>` | repeatedly while recording |
| FlowTracker | Pi | identification text, then sensor rows | in reply |
| TD320 | Pi | XML `<Device ...> ... </Device>` records | while recording |
| Webcam | Pi | MJPEG video, 1280x720, 30 fps (read by `ffmpeg`) | while recording |
| Pi and ESP32 | Laptop dashboard | UDP broadcast: Pi on 47802 every 2 s, ESP32 on 47800 every 1 s |
| Browser (same laptop) | Dashboard | `GET /` and `GET /status` on localhost:8080 |

The ESP32 only reports the button. The Pi makes every decision, including shutdown. If the ESP32 is silent or
unplugged, nothing starts, stops on button release, or shuts down. The monitor only reads files and system
state: it has no controls, and anyone on the same network can view it.
