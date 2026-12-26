#!/bin/sh
# Kindle Weather Viewer daemon - max power saving (no clock, no frontlight).
#
#  * No per-minute wakeups: the device sleeps (rtc1 + mem) between WiFi windows.
#  * WiFi window: opens WIFI_PRE_SECONDS (30s) before each refresh minute
#    (at :04:30/:34:30), waits for the server update at :05/:35, fetches the full
#    1072x1448 dashboard, paints with GC16, then closes WiFi POST_WIFI_SECONDS
#    (10s) after the update completes.
#  * Frontlight stays off (0) while the dashboard runs; exiting restores the
#    saved brightness and the stock Kindle UI.
#  * DEBUG: if $BASE/debug_awake exists, stay awake with WiFi on (dev/verification).
#  * USB data host detected -> restore stock UI and exit (no /mnt/us writes).

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
BASE=/mnt/us/weather
LOG="$BASE/log.txt"
PIDFILE="$BASE/daemon.pid"
. "$BASE/config.sh"
UDC_STATE="${UDC_STATE:-/sys/class/udc/ci_hdrc.0/state}"
REFRESH_MINS="${REFRESH_MINS:-05 35}"
POST_WIFI_SECONDS="${POST_WIFI_SECONDS:-10}"
WIFI_PRE_SECONDS="${WIFI_PRE_SECONDS:-30}"
DEBUG_FLAG="$BASE/debug_awake"
RTCWAKE="/usr/sbin/rtcwake"
RTC_DEV="/dev/rtc1"
RTC_ALARM="/sys/class/rtc/rtc1/wakealarm"

FL_ORIG=$(lipc-get-prop com.lab126.powerd flIntensity 2>/dev/null | tr -d '\r\n')
case "$FL_ORIG" in ''|*[!0-9]*) FL_ORIG=0 ;; esac
DS_ORIG=$(lipc-get-prop com.lab126.powerd disableScreenOff 2>/dev/null | tr -d '\r\n')
case "$DS_ORIG" in ''|*[!0-9]*) DS_ORIG=0 ;; esac

echo $$ > "$PIDFILE"
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }
log "=== daemon start pid=$$ server=$SERVER fl_orig=$FL_ORIG ds_orig=$DS_ORIG mode=max-save ==="

fl_set() { lipc-set-prop com.lab126.powerd flIntensity "$1" >/dev/null 2>&1; }
radio_on=0

restore_ui() {
  fl_set "$FL_ORIG"
  lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1
  lipc-set-prop com.lab126.powerd disableScreenOff "$DS_ORIG" >/dev/null 2>&1
  start lab126_gui >/dev/null 2>&1
}
cleanup() {
  log "cleanup: restoring GUI (reason: $1)"
  rm -f "$PIDFILE"
  restore_ui
  exit 0
}
trap 'cleanup TERM' TERM INT HUP

usb_exit() {
  # Do NOT touch /mnt/us here (USB host may hold the vfat); record in /tmp only.
  echo "$(date '+%F %T') usb data host detected -> restoring GUI, viewer exit" >> /tmp/weather-usb-exit.log
  restore_ui
  exit 0
}

usb_connected() {
  [ -r "$UDC_STATE" ] && [ "$(cat "$UDC_STATE" 2>/dev/null)" = "configured" ]
}

ensure_wifi() {
  st=$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)
  case "$st" in *CONNECTED*) radio_on=1; return 0 ;; esac
  log "wifi: enabling (cmState=$st)"
  lipc-set-prop com.lab126.cmd wirelessEnable 1 >/dev/null 2>&1
  radio_on=1
  i=0
  while [ "$i" -lt 30 ]; do
    sleep 1
    i=$((i + 1))
    st=$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)
    case "$st" in *CONNECTED*) log "wifi: connected after ${i}s"; return 0 ;; esac
    if [ "$i" = "8" ] || [ "$i" = "16" ] || [ "$i" = "24" ]; then
      wpa_cli -i wlan0 reassociate >/dev/null 2>&1 || true
    fi
  done
  log "wifi: connect timeout (cmState=$st)"
  return 1
}
wifi_off() {
  lipc-set-prop com.lab126.cmd wirelessEnable 0 >/dev/null 2>&1
  radio_on=0
  log "wifi: radio off"
}
keep_awake() {
  lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1
  lipc-set-prop com.lab126.powerd disableScreenOff 1 >/dev/null 2>&1
}

fetch() { # $1=url $2=dest
  curl -s -m 25 -o "$2.tmp" "$1" 2>/dev/null && [ -s "$2.tmp" ] && mv "$2.tmp" "$2"
}

report_battery() {
  bat=$(lipc-get-prop com.lab126.powerd battLevel 2>/dev/null | tr -d '\r\n')
  case "$bat" in ''|*[!0-9]*) bat=-1 ;; esac
  chg=$(lipc-get-prop com.lab126.powerd isCharging 2>/dev/null | tr -d '\r\n')
  case "$chg" in 1) chg=1 ;; *) chg=0 ;; esac
  curl -s -m 8 "$SERVER/battery?level=$bat&charging=$chg" >/dev/null 2>&1
  log "battery reported level=$bat charging=$chg"
}

is_update_minute() {
  for u in $REFRESH_MINS; do [ "$1" = "$u" ] && return 0; done
  return 1
}

run_update() { # $1=1 -> forced (startup; do not wait for version change)
  ensure_wifi || { log "update: wifi unavailable"; return 1; }
  keep_awake
  report_battery
  ver=""
  if [ "$1" = "1" ]; then
    fetch "$SERVER/version.txt" "$BASE/version.new" || true
    ver=$(tr -d '\r\n' < "$BASE/version.new" 2>/dev/null)
  else
    i=0
    while [ "$i" -lt 6 ]; do
      if fetch "$SERVER/version.txt" "$BASE/version.new"; then
        ver=$(tr -d '\r\n' < "$BASE/version.new" 2>/dev/null)
        [ -n "$ver" ] && [ "$ver" != "$last_version" ] && break
      fi
      sleep 4
      i=$((i + 1))
    done
    if [ -z "$ver" ] || [ "$ver" = "$last_version" ]; then
      log "update: version not changed after wait (ver=$ver last=$last_version)"
    fi
  fi
  if ! fetch "$SERVER/latest.png" "$BASE/latest.png"; then
    log "update: latest fetch failed"
    return 1
  fi
  "$FBINK" -q -g "file=$BASE/latest.png" -f -W GC16 -w >>"$LOG" 2>&1
  rc=$?
  log "full refresh rc=$rc at $(date '+%H:%M:%S')"
  fl_set 0
  [ -n "$ver" ] && last_version="$ver"
  [ -f "$BASE/version.new" ] && mv "$BASE/version.new" "$BASE/version" 2>/dev/null
  return 0
}

# Seconds from now until the next WiFi pre-window (HH:MM:SS of open time).
seconds_to_next_window() {
  hcur=$(date +%H); hcur=${hcur#0}; [ -z "$hcur" ] && hcur=0
  mcur=$(date +%M); mcur=${mcur#0}; [ -z "$mcur" ] && mcur=0
  s=$(date +%S); s=${s#0}; [ -z "$s" ] && s=0
  now_sec=$(( hcur * 3600 + mcur * 60 + s ))
  best=86400
  h=0
  while [ "$h" -lt 24 ]; do
    for u in $REFRESH_MINS; do
      un=${u#0}; [ -z "$un" ] && un=0
      target=$(( h * 3600 + un * 60 - WIFI_PRE_SECONDS ))
      [ "$target" -lt 0 ] && target=$(( target + 86400 ))
      if [ "$target" -ge "$now_sec" ]; then
        w=$(( target - now_sec ))
      else
        w=$(( 86400 - now_sec + target ))
      fi
      [ "$w" -lt "$best" ] && best=$w
    done
    h=$((h + 1))
  done
  echo "$best"
}

# True when now is within [-5s, +30s] of a scheduled pre-window.
# Used to distinguish the scheduled RTC wake from an early wake (power button,
# USB, ...), so an early wake never opens the WiFi window prematurely.
window_due() {
  hcur=$(date +%H); hcur=${hcur#0}; [ -z "$hcur" ] && hcur=0
  mcur=$(date +%M); mcur=${mcur#0}; [ -z "$mcur" ] && mcur=0
  s=$(date +%S); s=${s#0}; [ -z "$s" ] && s=0
  now_sec=$(( hcur * 3600 + mcur * 60 + s ))
  h=0
  while [ "$h" -lt 24 ]; do
    for u in $REFRESH_MINS; do
      un=${u#0}; [ -z "$un" ] && un=0
      target=$(( h * 3600 + un * 60 - WIFI_PRE_SECONDS ))
      [ "$target" -lt 0 ] && target=$(( target + 86400 ))
      delta=$(( now_sec - target ))
      if [ "$delta" -ge -5 ] && [ "$delta" -le 30 ]; then return 0; fi
    done
    h=$((h + 1))
  done
  return 1
}

sleep_to_next_window() {
  if [ "$radio_on" = "1" ]; then wifi_off; fi
  w=$(seconds_to_next_window)
  [ "$w" -lt 3 ] && w=3
  "$RTCWAKE" -d "$RTC_DEV" -m no -s "$w" >/dev/null 2>&1
  alarm=$(cat "$RTC_ALARM" 2>/dev/null)
  if [ -n "$alarm" ]; then
    echo mem > /sys/power/state
  else
    log "sleep: rtc alarm not set; fallback sleep ${w}s"
    sleep "$w"
  fi
}

# ---- take over the screen from the framework UI
for s in lab126_gui otaupd phd tmd x todo mcsd; do
  stop "$s" >/dev/null 2>&1
done
sleep 2
keep_awake
fl_set 0
lipc-set-prop com.lab126.cmd wirelessEnable 1 >/dev/null 2>&1
radio_on=1

last_version=""
[ -f "$BASE/version" ] && last_version=$(tr -d '\r\n' < "$BASE/version" 2>/dev/null)
update_done_key=""

# ---- startup update (show current dashboard + battery); then close WiFi unless DEBUG
start_mm=$(date +%M)
if ensure_wifi; then
  if is_update_minute "$start_mm"; then
    run_update 0 || log "startup update failed (update minute)"
  else
    run_update 1 || log "startup update failed"
  fi
fi
if [ -f "$DEBUG_FLAG" ]; then
  log "debug_awake present: keeping WiFi on and device awake"
else
  sleep "$POST_WIFI_SECONDS"
  wifi_off
fi
log "startup done at $(date '+%H:%M:%S')"

while true; do
  # USB data host (PC) -> restore stock UI and exit
  if usb_connected; then usb_exit; fi

  # ------------- debug / development mode: stay awake, WiFi on -------------
  if [ -f "$DEBUG_FLAG" ]; then
    keep_awake
    ensure_wifi || true
    hh=$(date +%H); mm=$(date +%M)
    if is_update_minute "$mm" && [ "$update_done_key" != "${hh}${mm}" ]; then
      log "debug update at ${hh}:${mm}"
      run_update 0 && update_done_key="${hh}${mm}"
    fi
    sleep 1
    continue
  fi

  # ------------- sleep until the next pre-window, then open WiFi -------------
  sleep_to_next_window
  if ! window_due; then
    # Woken early (power button etc.). Give a USB data host a moment to
    # enumerate, then go back to sleep without touching WiFi.
    i=0
    while [ "$i" -lt 5 ]; do
      if usb_connected; then usb_exit; fi
      sleep 1
      i=$((i + 1))
    done
    continue
  fi
  if usb_connected; then usb_exit; fi
  log "wifi window open at $(date '+%H:%M:%S')"
  keep_awake
  ensure_wifi || true
  window_start=$(date +%s)
  update_started=0
  update_done=0
  wifi_off_at=0
  retry_deadline=0

  while true; do
    if usb_connected; then usb_exit; fi
    now=$(date +%s)
    hh=$(date +%H); mm=$(date +%M)

    if [ "$update_done" = "0" ]; then
      if [ "$update_started" = "0" ] && is_update_minute "$mm"; then
        update_started=1
        update_done_key="${hh}${mm}"
      fi
      if [ "$update_started" = "1" ]; then
        if run_update 0; then
          update_done=1
          wifi_off_at=$(( $(date +%s) + POST_WIFI_SECONDS ))
          log "update done at $(date '+%H:%M:%S'); wifi off scheduled +${POST_WIFI_SECONDS}s"
        else
          [ "$retry_deadline" = "0" ] && retry_deadline=$(( now + 240 ))
          if [ "$now" -ge "$retry_deadline" ]; then
            log "update failed repeatedly; closing wifi window"
            break
          fi
          sleep 8
          continue
        fi
      elif [ $(( now - window_start )) -gt 300 ]; then
        log "update minute missed; closing wifi window"
        break
      fi
    fi

    if [ "$update_done" = "1" ] && [ "$(date +%s)" -ge "$wifi_off_at" ]; then
      break
    fi
    sleep 1
  done

  wifi_off
  log "wifi window closed at $(date '+%H:%M:%S')"
  sleep 1
done
