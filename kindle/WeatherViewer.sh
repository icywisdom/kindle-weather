#!/bin/sh
# Name: Weather Viewer
# Author: kindle-weather contributors
# DontUseFBInk
# Tap to start the Kindle weather dashboard (full-screen, landscape).

BASE=/mnt/us/weather
mkdir -p "$BASE"
if [ -x "$BASE/start.sh" ]; then
  "$BASE/start.sh"
else
  echo "$(date '+%F %T') scriptlet: missing $BASE/start.sh" >> "$BASE/log.txt"
fi
