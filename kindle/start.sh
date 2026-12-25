#!/bin/sh
# Idempotently start the Kindle weather viewer daemon, detached from the scriptlet.
BASE=/mnt/us/weather
LOG="$BASE/log.txt"
PIDFILE="$BASE/daemon.pid"

if [ -f "$PIDFILE" ]; then
  pid=$(cat "$PIDFILE" 2>/dev/null)
  if [ -n "$pid" ] && [ -d "/proc/$pid" ] && grep -q "weather-daemon" "/proc/$pid/cmdline" 2>/dev/null; then
    echo "$(date '+%F %T') start.sh: already running pid=$pid" >> "$LOG"
    exit 0
  fi
fi

setsid /bin/sh "$BASE/weather-daemon.sh" >> "$LOG" 2>&1 < /dev/null &
sleep 1
exit 0
