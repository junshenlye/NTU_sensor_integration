#!/bin/sh
# Run from the Mac: watch the live test on the Pi.
exec ssh -t  locke@192.168.1.149 sh testing/run_on_pi.sh
