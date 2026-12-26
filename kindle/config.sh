# Kindle-side config (sourced by weather-daemon.sh)
# Replace 192.168.1.10 with the LAN IP or hostname of the machine running server/weather.py.
SERVER="${WEATHER_SERVER:-http://192.168.1.10:8085/kindle}"
FBINK="/mnt/us/libkh/bin/fbink"
UDC_STATE="/sys/class/udc/ci_hdrc.0/state"
# Frontlight stays off (0) while the dashboard runs; exiting restores the original level.
# Full weather refresh minutes (server fetches at :05/:35).
REFRESH_MINS="05 35"
# Open WiFi this many seconds before the refresh minute (e.g. :04:30 for :05).
WIFI_PRE_SECONDS="30"
# Keep WiFi on this many seconds after an update completes, then turn it off.
POST_WIFI_SECONDS="10"
