# Pi to ESP32 heartbeat: test plan

The claim to prove: the ring is green only while the Pi's OS is up and `esp32-link` is running.

Watch the log on the Pi with `journalctl -u esp32-link -f`.

| # | Test | How | Pass when | Result (23 Dec 2026) |
|---|------|-----|-----------|----------------------|
| 1 | Service starts and links | `sudo systemctl enable --now esp32-link` | log shows `pi UP (running)` | Pass (log) |
| 2 | Heartbeat lost and regained | `kill -STOP` the service's PID, wait 7 s, `kill -CONT` | log shows `pi WAITING (timeout)`, then `pi UP` | Pass (log; both lines read after resume) |
| 3 | Program crashes | `kill -9` the service's PID | systemd restarts it, `pi UP` again | Pass (log) |
| 4 | No false dropouts | leave it for 30 s | no `WAITING` lines, no restarts | Pass (log) |
| 5 | Service stopped | `sudo systemctl stop esp32-link` | ring blinks amber; `start` turns it green | Not run: check by eye |
| 6 | Pi reboots | `sudo reboot` | amber while down, green once up (blue if seen while starting) | Not run |
| 7 | Pi shut down | `sudo poweroff` | ring blinks amber, or goes dark if USB power is cut | Not run |
| 8 | ESP32 replugged | unplug its USB, plug back in | green again within a few seconds | Not run |

Results marked "log" come from what the ESP32 reported over serial, not from watching the ring.

While the service runs it owns the ESP32's serial port. Stop it before flashing or sending colour commands.
