#!/bin/sh
# Stop the Kindle weather viewer and return to the normal Kindle UI.
BASE=/mnt/us/weather
PIDFILE="$BASE/daemon.pid"
if [ -f "$PIDFILE" ]; then
  pid=$(cat "$PIDFILE" 2>/dev/null)
  [ -n "$pid" ] && kill "$pid" 2>/dev/null
  rm -f "$PIDFILE"
fi
pkill -f weather-daemon.sh 2>/dev/null
sleep 1
lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1
start lab126_gui >/dev/null 2>&1
echo "$(date '+%F %T') stopped via stop.sh" >> "$BASE/log.txt"
