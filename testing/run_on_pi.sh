#!/bin/sh
# Pauses the button service, runs the live test, then restores the service.
sudo -n systemctl stop flume
trap 'sudo -n systemctl start flume; echo "button service: $(systemctl is-active flume)"' EXIT
python3 -u -B "$HOME/testing/live_sensor_test.py"
