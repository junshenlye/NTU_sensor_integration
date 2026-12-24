# Releases: what runs on the Pi

The repo is the master copy. Nothing is edited on the Pi.

| Release | Run length | Sensor missing or silent | Data on the Pi |
| --- | --- | --- | --- |
| `test_production` | 9 speeds x 33 s, about 5 min, 10 s settle | warns, carries on | `~/flume_data/sessions/` |
| `production` | 9 speeds x 10 min, about 90 min, 300 s settle | refuses to start | `~/flume_data/production/sessions/` |

The code in both is identical; only `schedule.json` and `flume.service` differ. **The motor is real in both.**
`production` has not yet been run.

## Update the Pi

On the Mac: edit the source, `python3 build_releases.py`, commit, push.

On the Pi (needs internet):

```sh
cd ~/flume_repo && git pull
sh production_scripts/releases/install.sh test_production     # or: production
```

The install runs the tests first, keeps the previous version in `~/flume_app.old`, and refuses during a run.

## Monitor screen

On the laptop, on the same Wi-Fi:

```sh
python3 production_scripts/monitor/dashboard.py      # then open http://localhost:8080
```

The Pi (`flume-monitor.service`, every 2 s) and the ESP32 (every 1 s) broadcast to it, so no addresses are
needed and it keeps running while either is off. It records everything heard to `field_logs/`. Read only.
Anyone on that Wi-Fi could listen to the broadcasts; the page itself opens only on the laptop.

## Operator

1. REC released. Switch POWER on. Wait 2 minutes. The system is in standby.
2. Latch REC for 2 s: the run starts. The lamp is on while recording; the motor starts after the settle time.
3. Release REC and hold it released. A run still going stops; a finished one is already saved. The Pi shuts down.
4. Wait 60 s. Switch POWER off.

To run again, switch off and on. **If REC is latched at power-on, a run starts by itself and the motor turns**, also when power comes back after a dip. Release REC before anyone works near the rotor. A service restart or an install does not do this.

## How the ESP32 and the Pi talk

USB serial, 115200 baud, one text line per message.

| Direction | Message | Meaning |
| --- | --- | --- |
| ESP32 to Pi | `BTN 1` / `BTN 0` | REC latched / released. On change and every 500 ms |
| ESP32 to Pi | `EV <boot> <ms> <text>` | Event for the log |
| Pi to ESP32 | `LAMP 1` / `LAMP 0` | White lamp on / off. Every second |

The ESP32 only reports the button. The Pi decides, so there is one place where the rules live:

| Pi state | Button | Result |
| --- | --- | --- |
| Standby | released 0.5 s, then latched 2 s | run starts (this is production mode) |
| Running | released 3 s | motor ramps down, data saved, then `sudo shutdown -h now` |
| Run finished, or start refused | released 3 s | `sudo shutdown -h now`, also after a service restart |
| Any | ESP32 silent or unplugged | nothing starts, stops or shuts down |

`sudo shutdown -h now` needs passwordless sudo for the service user, which this Pi has.
A service restart or a deploy never shuts the Pi down.

## systemd

`flume.service` starts at boot and restarts after a crash. The installed release decides which run the button
starts. Check it with `systemctl status flume`, `cat ~/flume_app/VERSION` and
`journalctl -u flume -b`.

Diagrams and file layout: [SYSTEM_OVERVIEW.md](../SYSTEM_OVERVIEW.md).
