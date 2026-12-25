#!/bin/sh
# Kindle Weather Viewer daemon - power-saving mode A (local clock + suspend + WiFi window).
#
#  * Every minute: redraw HH/MM from pre-rendered 1-bit tiles (FBInk, local, no WiFi)
#    and refresh only the clock region (DU). Between minutes the device is suspended
#    via rtcwake (rtc1) + /sys/power/state=mem.
#  * WiFi window: radio + awake window opens WIFI_PRE_MINUTES (1) minute before each
#    refresh minute (:04/:34), does the full update at :05/:35, and keeps WiFi on for
#    POST_WIFI_SECONDS (60s) after the update completes -> then WiFi off + suspend.
#  * Full update: report battery, wait for the Mac weather version to change, fetch
#    the full 1072x1448 dashboard, paint with GC16, pulse frontlight 15s.
#  * DEBUG: if $BASE/debug_awake exists, stay awake with WiFi on (dev/verification).
#  * USB data host detected -> restore stock UI and exit (no /mnt/us writes).

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
BASE=/mnt/us/weather
LOG="$BASE/log.txt"
PIDFILE="$BASE/daemon.pid"
. "$BASE/config.sh"
UDC_STATE="${UDC_STATE:-/sys/class/udc/ci_hdrc.0/state}"
FL_LEVEL="${FL_LEVEL:-11}"
LIGHT_SECONDS="${LIGHT_SECONDS:-15}"
REFRESH_MINS="${REFRESH_MINS:-05 35}"
POST_WIFI_SECONDS="${POST_WIFI_SECONDS:-60}"
WIFI_PRE_MINUTES="${WIFI_PRE_MINUTES:-1}"
DEBUG_FLAG="$BASE/debug_awake"
TICKLOG="/tmp/weather-ticks.log"
RTCWAKE="/usr/sbin/rtcwake"
RTC_DEV="/dev/rtc1"
RTC_ALARM="/sys/class/rtc/rtc1/wakealarm"

FL_ORIG=$(lipc-get-prop com.lab126.powerd flIntensity 2>/dev/null | tr -d '\r\n')
case "$FL_ORIG" in ''|*[!0-9]*) FL_ORIG=0 ;; esac
DS_ORIG=$(lipc-get-prop com.lab126.powerd disableScreenOff 2>/dev/null | tr -d '\r\n')
case "$DS_ORIG" in ''|*[!0-9]*) DS_ORIG=0 ;; esac

echo $$ > "$PIDFILE"
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }
ticklog() { echo "$(date '+%F %T') $*" >> "$TICKLOG"; }
log "=== daemon start pid=$$ server=$SERVER fl_orig=$FL_ORIG ds_orig=$DS_ORIG mode=power-save-A ==="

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

apply_local_clock() {
  hh=$(date +%H); mm=$(date +%M)
  [ -f "$BASE/clocks/h_$hh.png" ] && [ -f "$BASE/clocks/m_$mm.png" ] || return 1
  [ -f "$BASE/tiles.pos" ] || return 1
  read hx hy mx my < "$BASE/tiles.pos"
  "$FBINK" -q -g "file=$BASE/clocks/h_$hh.png,x=$hx,y=$hy" -b >>"$LOG" 2>&1
  "$FBINK" -q -g "file=$BASE/clocks/m_$mm.png,x=$mx,y=$my" -b >>"$LOG" 2>&1
  read cx cy cw ch < "$BASE/clock.pos"
  [ -n "$cx" ] || return 1
  "$FBINK" -q -s "top=$cy,left=$cx,width=$cw,height=$ch" -W DU -w >>"$LOG" 2>&1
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
is_pre_minute() {
  for u in $REFRESH_MINS; do
    un=${u#0}; [ -z "$un" ] && un=0
    p=$(( (un - WIFI_PRE_MINUTES + 60) % 60 ))
    p2=$(printf '%02d' "$p")
    [ "$1" = "$p2" ] && return 0
  done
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
  fetch "$SERVER/clock.pos" "$BASE/clock.pos" || true
  "$FBINK" -q -g "file=$BASE/latest.png" -f -W GC16 -w >>"$LOG" 2>&1
  rc=$?
  log "full refresh rc=$rc at $(date '+%H:%M:%S')"
  if [ "$rc" = "0" ]; then
    fl_set "$FL_LEVEL"
    sleep "$LIGHT_SECONDS"
    fl_set 0
    log "frontlight pulse ${LIGHT_SECONDS}s done"
  fi
  [ -n "$ver" ] && last_version="$ver"
  [ -f "$BASE/version.new" ] && mv "$BASE/version.new" "$BASE/version" 2>/dev/null
  last_full=$(date +%s)
  return 0
}

sleep_to_next_minute() {
  if [ "$radio_on" = "1" ]; then wifi_off; fi
  s=$(date +%S); s=${s#0}; [ -z "$s" ] && s=0
  slp=$((61 - s))
  [ "$slp" -lt 3 ] && slp=3
  "$RTCWAKE" -d "$RTC_DEV" -m no -s "$slp" >/dev/null 2>&1
  alarm=$(cat "$RTC_ALARM" 2>/dev/null)
  if [ -n "$alarm" ]; then
    echo mem > /sys/power/state
  else
    log "sleep: rtc alarm not set; fallback sleep ${slp}s"
    ticklog "no-alarm fallback ${slp}s"
    sleep "$slp"
  fi
}

# ---- take over the screen from the framework UI
for s in lab126_gui otaupd phd tmd x todo mcsd; do
  stop "$s" >/dev/null 2>&1
done
sleep 2
keep_awake
lipc-set-prop com.lab126.cmd wirelessEnable 1 >/dev/null 2>&1
radio_on=1
fl_set 0
rm -f "$TICKLOG"
ticklog "=== daemon start pid=$$ ==="

last_version=""
[ -f "$BASE/version" ] && last_version=$(tr -d '\r\n' < "$BASE/version" 2>/dev/null)
last_full=0
update_done_key=""
wifi_on_flag=0
wifi_off_at=0
window_start=0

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
  wifi_off
fi
log "startup done at $(date '+%H:%M:%S')"

last_min=""
while true; do
  # USB data host (PC) -> restore stock UI and exit
  if [ -r "$UDC_STATE" ] && [ "$(cat "$UDC_STATE" 2>/dev/null)" = "configured" ]; then
    usb_exit
  fi

  epoch=$(date +%s); hh=$(date +%H); mm=$(date +%M)

  # ------------- debug / development mode: stay awake, WiFi on -------------
  if [ -f "$DEBUG_FLAG" ]; then
    if [ "$mm" != "$last_min" ]; then
      last_min="$mm"
      apply_local_clock || log "local clock failed at $hh:$mm"
      ticklog "$hh:$mm debug"
      keep_awake
      ensure_wifi || true
      if is_update_minute "$mm" && [ "$update_done_key" != "${hh}${mm}" ]; then
        run_update 0 && update_done_key="${hh}${mm}"
      fi
    fi
    sleep 1
    continue
  fi

  # ------------- minute boundary: local clock + window bookkeeping -------------
  if [ "$mm" != "$last_min" ]; then
    last_min="$mm"
    apply_local_clock || log "local clock failed at $hh:$mm"
    ticklog "$hh:$mm"

    # open the WiFi/awake window one minute before the update minute (:04/:34)
    if [ "$wifi_on_flag" = "0" ] && [ "$radio_on" = "0" ] && is_pre_minute "$mm"; then
      keep_awake
      ensure_wifi || true
      wifi_on_flag=1
      window_start=$(date +%s)
      wifi_off_at=0
      log "wifi window open at ${hh}:${mm}:$(date +%S)"
    fi
  fi

  # ------------- WiFi window: stay awake, run the update, then close -------------
  if [ "$wifi_on_flag" = "1" ]; then
    if is_update_minute "$mm" && [ "$update_done_key" != "${hh}${mm}" ]; then
      if run_update 0; then
        update_done_key="${hh}${mm}"
        wifi_off_at=$(( $(date +%s) + POST_WIFI_SECONDS ))
        log "update done at $(date +%H:%M:%S); wifi off scheduled +${POST_WIFI_SECONDS}s"
      else
        now=$(date +%s)
        if [ $((now - window_start)) -gt 240 ]; then
          log "update failed repeatedly; closing wifi window"
          wifi_off; wifi_on_flag=0; wifi_off_at=0
        else
          sleep 8
          continue
        fi
      fi
    fi
    if [ "$wifi_on_flag" = "1" ] && [ "$wifi_off_at" != "0" ] && [ "$(date +%s)" -ge "$wifi_off_at" ]; then
      wifi_off
      wifi_on_flag=0
      wifi_off_at=0
      log "wifi window closed at $(date +%H:%M:%S)"
    fi
    if [ "$wifi_on_flag" = "1" ]; then
      sleep 2
      continue
    fi
  fi

  # ------------- otherwise: suspend until the next minute boundary -------------
  sleep_to_next_minute
done
