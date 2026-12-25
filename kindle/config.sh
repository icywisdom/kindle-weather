# Kindle-side config (sourced by weather-daemon.sh)
# Replace 192.168.1.10 with the LAN IP or hostname of the machine running server/weather.py.
SERVER="${WEATHER_SERVER:-http://192.168.1.10:8085/kindle}"
FBINK="/mnt/us/libkh/bin/fbink"
UDC_STATE="/sys/class/udc/ci_hdrc.0/state"
# Frontlight: on at FL_LEVEL for LIGHT_SECONDS after each full weather refresh, off otherwise.
FL_LEVEL="11"
LIGHT_SECONDS="15"
# Full weather refresh minutes (server fetches at :05/:35).
REFRESH_MINS="05 35"
# Keep WiFi on this many seconds after an update completes.
POST_WIFI_SECONDS="60"
# WiFi/awake window opens this many minutes before the refresh minute (at :04 and :34).
WIFI_PRE_MINUTES="1"
