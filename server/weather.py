#!/usr/bin/env python3
"""Kindle weather dashboard: NMC observation/forecast -> 1-bit landscape PNG + HTTP service.

Run on the LAN host:
    python3 weather.py serve            # HTTP server + scheduled refresh
    python3 weather.py once             # fetch + render once, exit
    python3 weather.py preview --from-json FILE --now ISO   # render from saved NMC JSON
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import math
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
W, H = 1448, 1072
FONT_INDEX_SC = 2  # Noto Sans CJK SC inside the .ttc

# Clock crop box (x, y, w, h) in landscape canvas coordinates. Must stay in sync with draw_layout.
CLOCK_BOX = (1000, 18, 392, 148)

WEEKDAYS_EN = {"MON": "周一", "TUE": "周二", "WED": "周三", "THU": "周四", "FRI": "周五", "SAT": "周六", "SUN": "周日"}

# Windy icons7/svg numbering -> (icon kind, Chinese label)
ICON_MAP = {
    1: ("clear", "晴"),
    2: ("few", "少云"),
    3: ("partly", "多云"),
    4: ("cloudy", "阴"),
    5: ("showers", "小阵雨"),
    6: ("showers", "阵雨"),
    7: ("rain", "雨"),
    8: ("snow_showers", "小阵雪"),
    9: ("snow_showers", "阵雪"),
    10: ("snow", "雪"),
    11: ("sleet", "雨夹雪"),
    12: ("sleet", "雨夹雪"),
    13: ("sleet", "雨夹雪"),
    14: ("thunder", "雷阵雨"),
    15: ("thunder_snow", "雷阵雪"),
    16: ("thunder_sleet", "雷阵雨夹雪"),
    17: ("fog", "雾"),
    18: ("rain", "小雨"),
    19: ("showers", "阵雨"),
    20: ("rain", "雨"),
    21: ("thunder", "雷阵雨"),
    22: ("fog", "雾"),
    23: ("thunder", "雷阵雨"),
    24: ("thunder", "雷阵雨"),
}
ICON_KIND = {k: v[0] for k, v in ICON_MAP.items()}
ICON_TEXT = {k: v[1] for k, v in ICON_MAP.items()}

_font_cache = {}


def load_cfg(path: Path | None = None) -> dict:
    p = path or (ROOT / "config.json")
    cfg = json.loads(p.read_text(encoding="utf-8"))
    cfg.setdefault("timezone", "Asia/Shanghai")
    cfg.setdefault("days", 3)
    cfg.setdefault("model", "ecmwf")
    cfg.setdefault("port", 8085)
    cfg.setdefault("refresh_minute", 5)
    cfg.setdefault("refresh_every_minutes", 60)
    cfg.setdefault("font", "fonts/NotoSansCJK-Bold.ttc")
    cfg.setdefault("state_dir", "state")
    cfg.setdefault("www_dir", "www")
    cfg.setdefault("user_agent", "Mozilla/5.0 (kindle-weather; personal dashboard)")
    cfg.setdefault("kindle_rotation", "cw90")
    return cfg


def font(cfg: dict, size: int):
    key = (cfg["font"], size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(str(ROOT / cfg["font"]), size, index=FONT_INDEX_SC)
    return _font_cache[key]


# --------------------------------------------------------------------------- 中央气象台 NMC


def nmc_url(cfg: dict) -> str:
    return f"{cfg['nmc_base']}?stationid={urllib.parse.quote(str(cfg['nmc_station']))}"


def fetch_nmc(cfg: dict, timeout: int = 25) -> dict:
    req = urllib.request.Request(
        nmc_url(cfg),
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Referer": "https://www.nmc.cn/",
            "Accept": "application/json,text/plain,*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    data = json.loads(raw.decode("utf-8"))
    if data.get("code") != 0 or not isinstance(data.get("data"), dict):
        raise ValueError(f"unexpected NMC payload: code={data.get('code')} msg={data.get('msg')}")
    d = data["data"]
    if not d.get("real") and not d.get("predict"):
        raise ValueError("unexpected NMC payload: empty real/predict")
    return data


def _round_half(x: float) -> int:
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def fmt_temp(x: float) -> str:
    s = f"{float(x):.1f}"
    if s == "-0.0":
        s = "0.0"
    return f"{s}°C"


def dir_zh(deg: float) -> str:
    names = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"]
    return names[int(((deg % 360) + 22.5) // 45) % 8]


BEAUFORT_BOUNDS = [0.3, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2, 20.8, 24.5, 28.5, 32.7]


def beaufort(ms: float) -> int:
    for i, b in enumerate(BEAUFORT_BOUNDS):
        if ms < b:
            return i
    return 12


def _num(v, default=None):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if abs(f) >= 900:  # NMC sentinel 9999
        return default
    return f


def _int_temp(v, default=None):
    n = _num(v)
    if n is None:
        return default
    return _round_half(n)


SOLAR_TERM_NAMES = [
    "小寒", "大寒", "立春", "雨水", "惊蛰", "春分", "清明", "谷雨",
    "立夏", "小满", "芒种", "夏至", "小暑", "大暑", "立秋", "处暑",
    "白露", "秋分", "寒露", "霜降", "立冬", "小雪", "大雪", "冬至",
]

# Beijing-time dates (MMDD) of the 24 solar terms in the order above, 2020-2040.
# Generated from the Shou Xing astronomical calendar (sxtwl) and cross-checked
# against lunar_python (0 mismatches).  Years outside this table show no term.
SOLAR_TERM_DATES = {
    "2020": "0106 0120 0204 0219 0305 0320 0404 0419 0505 0520 0605 0621 0706 0722 0807 0822 0907 0922 1008 1023 1107 1122 1207 1221",
    "2021": "0105 0120 0203 0218 0305 0320 0404 0420 0505 0521 0605 0621 0707 0722 0807 0823 0907 0923 1008 1023 1107 1122 1207 1221",
    "2022": "0105 0120 0204 0219 0305 0320 0405 0420 0505 0521 0606 0621 0707 0723 0807 0823 0907 0923 1008 1023 1107 1122 1207 1222",
    "2023": "0105 0120 0204 0219 0306 0321 0405 0420 0506 0521 0606 0621 0707 0723 0808 0823 0908 0923 1008 1024 1108 1122 1207 1222",
    "2024": "0106 0120 0204 0219 0305 0320 0404 0419 0505 0520 0605 0621 0706 0722 0807 0822 0907 0922 1008 1023 1107 1122 1206 1221",
    "2025": "0105 0120 0203 0218 0305 0320 0404 0420 0505 0521 0605 0621 0707 0722 0807 0823 0907 0923 1008 1023 1107 1122 1207 1221",
    "2026": "0105 0120 0204 0218 0305 0320 0405 0420 0505 0521 0605 0621 0707 0723 0807 0823 0907 0923 1008 1023 1107 1122 1207 1222",
    "2027": "0105 0120 0204 0219 0306 0321 0405 0420 0506 0521 0606 0621 0707 0723 0808 0823 0908 0923 1008 1023 1107 1122 1207 1222",
    "2028": "0106 0120 0204 0219 0305 0320 0404 0419 0505 0520 0605 0621 0706 0722 0807 0822 0907 0922 1008 1023 1107 1122 1206 1221",
    "2029": "0105 0120 0203 0218 0305 0320 0404 0420 0505 0521 0605 0621 0707 0722 0807 0823 0907 0923 1008 1023 1107 1122 1207 1221",
    "2030": "0105 0120 0204 0218 0305 0320 0405 0420 0505 0521 0605 0621 0707 0723 0807 0823 0907 0923 1008 1023 1107 1122 1207 1222",
    "2031": "0105 0120 0204 0219 0306 0321 0405 0420 0506 0521 0606 0621 0707 0723 0808 0823 0908 0923 1008 1023 1107 1122 1207 1222",
    "2032": "0106 0120 0204 0219 0305 0320 0404 0419 0505 0520 0605 0621 0706 0722 0807 0822 0907 0922 1008 1023 1107 1122 1206 1221",
    "2033": "0105 0120 0203 0218 0305 0320 0404 0420 0505 0521 0605 0621 0707 0722 0807 0823 0907 0923 1008 1023 1107 1122 1207 1221",
    "2034": "0105 0120 0204 0218 0305 0320 0405 0420 0505 0521 0605 0621 0707 0723 0807 0823 0907 0923 1008 1023 1107 1122 1207 1222",
    "2035": "0105 0120 0204 0219 0306 0321 0405 0420 0505 0521 0606 0621 0707 0723 0807 0823 0908 0923 1008 1023 1107 1122 1207 1222",
    "2036": "0106 0120 0204 0219 0305 0320 0404 0419 0505 0520 0605 0621 0706 0722 0807 0822 0907 0922 1008 1023 1107 1122 1206 1221",
    "2037": "0105 0120 0203 0218 0305 0320 0404 0420 0505 0521 0605 0621 0707 0722 0807 0823 0907 0923 1008 1023 1107 1122 1207 1221",
    "2038": "0105 0120 0204 0218 0305 0320 0405 0420 0505 0521 0605 0621 0707 0723 0807 0823 0907 0923 1008 1023 1107 1122 1207 1222",
    "2039": "0105 0120 0204 0219 0306 0321 0405 0420 0505 0521 0606 0621 0707 0723 0807 0823 0908 0923 1008 1023 1107 1122 1207 1222",
    "2040": "0106 0120 0204 0219 0305 0320 0404 0419 0505 0520 0605 0621 0706 0722 0807 0822 0907 0922 1008 1023 1107 1122 1206 1221",
}


def solar_term_for(d) -> str:
    """Name of the solar term in effect on local date *d* (empty if unknown)."""
    row = SOLAR_TERM_DATES.get(str(d.year))
    if not row:
        return ""
    md = f"{d.month:02d}{d.day:02d}"
    cur = ""
    for name, term_md in zip(SOLAR_TERM_NAMES, row.split()):
        if term_md <= md:
            cur = name
        else:
            break
    if not cur and str(d.year - 1) in SOLAR_TERM_DATES:
        cur = "冬至"  # early January before 小寒
    return cur


LUNAR_MONTH_NAMES = [
    "正月", "二月", "三月", "四月", "五月", "六月",
    "七月", "八月", "九月", "十月", "十一月", "十二月",
]
LUNAR_DAY_NAMES = [
    "初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
    "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
    "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十",
]
LUNAR_STEMS = "甲乙丙丁戊己庚辛壬癸"
LUNAR_BRANCHES = "子丑寅卯辰巳午未申酉戌亥"

# Lunar year -> (Chinese New Year MMDD, leap month (0 = none), month lengths
# in order starting with 正月; leap month follows its base month; '1' = 30 days,
# '0' = 29 days).  Covers Gregorian dates 2020-01-01 .. 2040-12-31.
# Generated from lunar_python and verified day-by-day against sxtwl
# (7671 days, 0 mismatches).
LUNAR_YEAR_DATA = {
    "2019": ("0205", 0, "101010010011"),
    "2020": ("0125", 4, "0111010010101"),
    "2021": ("0212", 0, "011010101010"),
    "2022": ("0201", 0, "101011010101"),
    "2023": ("0122", 2, "0100110110101"),
    "2024": ("0210", 0, "010010110110"),
    "2025": ("0129", 6, "1010010101110"),
    "2026": ("0217", 0, "101001001110"),
    "2027": ("0206", 0, "110100100110"),
    "2028": ("0126", 5, "1110100100110"),
    "2029": ("0213", 0, "110101010011"),
    "2030": ("0203", 0, "010110101010"),
    "2031": ("0123", 3, "0110101101010"),
    "2032": ("0211", 0, "100101101101"),
    "2033": ("0131", 11, "0100101011101"),
    "2034": ("0219", 0, "010010101101"),
    "2035": ("0208", 0, "101001001101"),
    "2036": ("0128", 6, "1101001001011"),
    "2037": ("0215", 0, "110100100101"),
    "2038": ("0204", 0, "110101010010"),
    "2039": ("0124", 5, "1101101010100"),
    "2040": ("0212", 0, "101101011010"),
}


def _lunar_year_for(d) -> int:
    """Lunar year number in effect on Gregorian date *d* (0 if out of range)."""
    if d.year < 2020 or d.year > 2040:
        return 0
    md = d.month * 100 + d.day
    info = LUNAR_YEAR_DATA.get(str(d.year))
    if info and md >= int(info[0][:2]) * 100 + int(info[0][2:]):
        ly = d.year
    else:
        ly = d.year - 1
    return ly if str(ly) in LUNAR_YEAR_DATA else 0


def lunar_year_for(d) -> str:
    """GanZhi lunar year (e.g. 丙午) for Gregorian date *d* (empty if unknown)."""
    ly = _lunar_year_for(d)
    if not ly:
        return ""
    idx = ly - 4
    return LUNAR_STEMS[idx % 10] + LUNAR_BRANCHES[idx % 12]


def lunar_date_for(d) -> str:
    """Chinese lunar month/day label for Gregorian date *d* (empty if unknown)."""
    ly = _lunar_year_for(d)
    if not ly:
        return ""
    cny, leap, bits = LUNAR_YEAR_DATA[str(ly)]
    start = datetime(ly, int(cny[:2]), int(cny[2:])).date()
    off = (d - start).days
    if off < 0:
        return ""
    seq = []
    i = 0
    for m in range(1, 13):
        seq.append((m, False, 29 + int(bits[i])))
        i += 1
        if leap == m:
            seq.append((m, True, 29 + int(bits[i])))
            i += 1
    for m, is_leap, length in seq:
        if off < length:
            mon = ("闰" if is_leap else "") + LUNAR_MONTH_NAMES[m - 1]
            return f"{mon}{LUNAR_DAY_NAMES[off]}"
        off -= length
    return ""


def _hm(v) -> str:
    """Extract HH:MM from an NMC time string, ignoring missing/sentinel values."""
    s = str(v or "").strip()
    if not s or s == "9999":
        return ""
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(s, fmt).strftime("%H:%M")
        except Exception:
            pass
    m = re.search(r"(\d{1,2}):(\d{2})", s)
    if m and 0 <= int(m.group(1)) < 24:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    return ""


def kind_from_info(info: str) -> str:
    s = info or ""
    if "雷" in s:
        return "thunder"
    if "雪" in s and ("雨" in s or "夹" in s):
        return "sleet"
    if "雪" in s:
        return "snow"
    if "雨" in s or "雹" in s:
        return "rain"
    if "雾" in s or "霾" in s:
        return "fog"
    if "晴" in s:
        return "clear"
    if "多云" in s or "少云" in s:
        return "partly"
    if "阴" in s:
        return "cloudy"
    if "风" in s or "沙" in s or "尘" in s:
        return "cloudy"
    return "partly"


def _clean_wind_direct(value) -> str:
    s = str(value or "").strip()
    if not s or s in ("-", "--") or re.search(r"9{4,}", s):
        return ""
    return s


def _clean_wind_power(value) -> str:
    s = str(value or "").strip()
    if not s or s in ("-", "--"):
        return ""
    nums = [int(x) for x in re.findall(r"\d+", s)]
    if any(n >= 900 for n in nums):  # NMC sentinels: 9999, 99990, ...
        return ""
    s = s.replace("～", "-").replace("~", "-")
    if re.fullmatch(r"\d+(?:-\d+)?", s):
        s += "级"
    return s


def _wind_level(power: str, speed_ms):
    p = _clean_wind_power(power)
    m = re.search(r"(\d+(?:-\d+)?)", p)
    if m:
        return m.group(1)
    if speed_ms is not None:
        return str(beaufort(speed_ms))
    return "-"


def _wind_part_text(w: dict) -> str:
    w = w or {}
    direct = _clean_wind_direct(w.get("direct"))
    power = _clean_wind_power(w.get("power"))
    if direct and power:
        return f"{direct} {power}"
    if power:
        return power
    if direct:
        return direct
    return ""


def daily_wind_parts(item: dict) -> tuple[str, str]:
    day = (item.get("day") or {}).get("wind") or {}
    night = (item.get("night") or {}).get("wind") or {}
    return _wind_part_text(day), _wind_part_text(night)


def daily_wind_text(item: dict) -> str:
    """Daytime wind label for a forecast entry; fall back to night wind."""
    day, night = daily_wind_parts(item)
    return day or night


def wind_text(cur: dict) -> str:
    direct = _clean_wind_direct(cur.get("wind_direct"))
    if not direct:
        direct = f"{dir_zh(cur.get('wind_dir_deg', 0))}风"
    speed = cur.get("wind_speed")
    lvl = _wind_level(cur.get("wind_power", ""), speed)
    if speed is None:
        return f"{direct}{lvl}级"
    return f"{direct}{lvl}级（{float(speed):.1f}m/s）"


def refresh_label(cfg: dict) -> str:
    every = max(1, int(cfg.get("refresh_every_minutes", 60)))
    rmin = int(cfg.get("refresh_minute", 5))
    if every == 60:
        return f"每小时 :{rmin:02d} 自动更新"
    if 60 % every == 0:
        mins = sorted((rmin + k * every) % 60 for k in range(60 // every))
        return "每%d分钟 :%s 自动更新" % (every, ",".join(f"{m:02d}" for m in mins))
    return f"每{every}分钟自动更新"


def _info_text(v) -> str:
    s = str(v or "").strip()
    return "" if s in ("", "-", "9999") else s


def _tempchart_map(d: dict) -> dict:
    """Map ISO date -> (max_temp, min_temp) from NMC data.tempchart."""
    out = {}
    for row in d.get("tempchart") or []:
        s = str(row.get("time") or "").strip()
        try:
            dt = datetime.strptime(s, "%Y/%m/%d").date()
        except Exception:
            continue
        tmax = _num(row.get("max_temp"))
        tmin = _num(row.get("min_temp"))
        if tmax is None or tmin is None:
            continue
        out[dt.isoformat()] = (round(tmax, 1), round(tmin, 1))
    return out


def build_model(raw: dict, cfg: dict, now: datetime) -> dict:
    """Normalize the NMC /rest/weather payload (real observation + 7-day predict)."""
    tz = ZoneInfo(cfg["timezone"])
    d = raw.get("data") or {}
    real = d.get("real") or {}
    predict = d.get("predict") or {}
    rw = real.get("weather") or {}
    rwind = real.get("wind") or {}
    detail = predict.get("detail") or []
    today_date = now.date()
    today_s = today_date.isoformat()
    tmap = _tempchart_map(d)
    weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

    detail_entries = {}
    for item in detail:
        date_s = item.get("date") or ""
        try:
            dt = datetime.strptime(date_s, "%Y-%m-%d").replace(tzinfo=tz)
        except Exception:
            continue
        dayw = ((item.get("day") or {}).get("weather") or {})
        nightw = ((item.get("night") or {}).get("weather") or {})
        info = _info_text(dayw.get("info"))
        tmax = _int_temp(dayw.get("temperature"))
        tmin = _int_temp(nightw.get("temperature"))
        if date_s in tmap:
            tmax, tmin = tmap[date_s]
        dwind, nwind = daily_wind_parts(item)
        detail_entries[date_s] = {
            "dt": dt,
            "date": date_s,
            "text": info,
            "kind": kind_from_info(info) if info else "partly",
            "tmax_c": tmax,
            "tmin_c": tmin,
            "precip_mm": _num(item.get("precipitation"), 0.0) or 0.0,
            "wind": dwind or nwind,
            "wind_day": dwind,
            "wind_night": nwind,
        }

    # Future forecast rows (明天/后天/大后天) used by the compatibility "days" JSON.
    future = []
    for date_s in sorted(detail_entries):
        if date_s <= today_s:
            continue
        e = detail_entries[date_s]
        if not e["text"] or e["tmax_c"] is None or e["tmin_c"] is None:
            continue
        delta = (e["dt"].date() - today_date).days
        label = {1: "明天", 2: "后天", 3: "大后天"}.get(delta, weekdays[e["dt"].weekday()])
        future.append(
            {
                "date": date_s,
                "month": e["dt"].month,
                "day": e["dt"].day,
                "weekday": weekdays[e["dt"].weekday()],
                "label": label,
                "text": e["text"],
                "kind": e["kind"],
                "tmax_c": e["tmax_c"],
                "tmin_c": e["tmin_c"],
                "precip_mm": e["precip_mm"],
                "wind": e["wind"],
                "wind_day": e["wind_day"],
                "wind_night": e["wind_night"],
            }
        )
    days = future[: int(cfg.get("days", 3))]
    base = days[0] if days else None

    rt = _num(rw.get("temperature"))
    rinfo = _info_text(rw.get("info"))
    if not rinfo:
        rinfo = base["text"] if base else "多云"

    today_detail = detail_entries.get(today_s)
    if today_s in tmap:
        today_max, today_min = tmap[today_s]
    elif today_detail and today_detail["tmax_c"] is not None and today_detail["tmin_c"] is not None:
        today_max, today_min = today_detail["tmax_c"], today_detail["tmin_c"]
    elif base:
        today_max, today_min = base["tmax_c"], base["tmin_c"]
    else:
        today_max = rt if rt is not None else 0.0
        today_min = 0.0
    precip_today = (
        today_detail["precip_mm"]
        if today_detail
        else (base["precip_mm"] if base else 0.0)
    )

    trend_days = []
    trend_labels = ["今天", "明天", "后天", "大后天"]
    for i in range(4):
        dt = today_date + timedelta(days=i)
        date_s = dt.isoformat()
        e = detail_entries.get(date_s)
        if i == 0:
            tmax, tmin = today_max, today_min
            text = rinfo
            kind = kind_from_info(rinfo)
        else:
            if date_s in tmap:
                tmax, tmin = tmap[date_s]
            elif e and e["tmax_c"] is not None and e["tmin_c"] is not None:
                tmax, tmin = e["tmax_c"], e["tmin_c"]
            else:
                tmax = tmin = None
            text = e["text"] if e and e["text"] else (base["text"] if base else rinfo)
            kind = kind_from_info(text)
        if tmax is None or tmin is None:
            continue
        wd = e["wind_day"] if e else ""
        wn = e["wind_night"] if e else ""
        trend_days.append(
            {
                "date": date_s,
                "month": dt.month,
                "day": dt.day,
                "weekday": weekdays[dt.weekday()],
                "label": trend_labels[i],
                "text": text,
                "kind": kind,
                "tmax_c": tmax,
                "tmin_c": tmin,
                "wind": wd or wn,
                "wind_day": wd,
                "wind_night": wn,
            }
        )

    warn = real.get("warn") or {}
    warn_text = ""
    def _warn_field(key):
        v = str(warn.get(key) or "").strip()
        return "" if v in ("", "9999") else v
    if _warn_field("alert"):
        st = _warn_field("signaltype")
        sl = _warn_field("signallevel")
        warn_text = f"{st}{sl}预警" if (st or sl) else "气象预警"

    pub = (real.get("publish_time") or "").strip()
    pub_local = ""
    if pub:
        try:
            pub_local = datetime.strptime(pub, "%Y-%m-%d %H:%M").strftime("%m-%d %H:%M")
        except Exception:
            pub_local = pub

    hum = _num(rw.get("humidity"))
    humidity = int(_round_half(hum)) if hum is not None else None
    ss = real.get("sunriseSunset") or {}
    sunrise = _hm(ss.get("sunrise"))
    sunset = _hm(ss.get("sunset"))
    solar_term = solar_term_for(today_date)
    lunar_date = lunar_date_for(today_date)
    lunar_year = lunar_year_for(today_date)

    return {
        "generated_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "location": cfg.get("location_label", ""),
        "source": "NMC",
        "model": "NMC",
        "station": cfg.get("nmc_station", ""),
        "publish_time": pub_local,
        "ref_time": pub_local,
        "current": {
            "temp_c": rt if rt is not None else (base["tmax_c"] if base else 0.0),
            "feels_c": _num(rw.get("feelst")),
            "wind_direct": _clean_wind_direct(rwind.get("direct")),
            "wind_power": _clean_wind_power(rwind.get("power")),
            "wind_speed": _num(rwind.get("speed")),
            "wind_dir_deg": _num(rwind.get("degree"), 0.0) or 0.0,
            "text": rinfo,
            "kind": kind_from_info(rinfo),
        },
        "today": {
            "tmax_c": today_max,
            "tmin_c": today_min,
            "precip_mm": precip_today,
            "text": rinfo,
            "kind": kind_from_info(rinfo),
        },
        "precip_today_mm": round(precip_today, 1),
        "humidity": humidity,
        "sunrise": sunrise,
        "sunset": sunset,
        "solar_term": solar_term,
        "lunar_date": lunar_date,
        "lunar_year": lunar_year,
        "warn_text": warn_text,
        "days": days,
        "trend_days": trend_days,
        "stale": False,
    }


def load_model(path: Path, cfg: dict, now: datetime) -> dict:
    """Load either a normalized model json or a raw NMC payload."""
    m = json.loads(path.read_text(encoding="utf-8"))
    if "current" in m and "days" in m:
        m["generated_at"] = now.isoformat()
        return m
    return build_model(m, cfg, now)


# --------------------------------------------------------------------------- icons


def _sun(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float):
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=0)
    rw = max(2, int(round(r * 0.30)))
    for k in range(8):
        a = math.radians(k * 45)
        p1 = (cx + r * 1.42 * math.cos(a), cy + r * 1.42 * math.sin(a))
        p2 = (cx + r * 1.95 * math.cos(a), cy + r * 1.95 * math.sin(a))
        d.line((p1[0], p1[1], p2[0], p2[1]), fill=0, width=rw)


def _moon(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float):
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=0)
    d.ellipse((cx - r * 0.25, cy - r * 1.15, cx + r * 1.35, cy + r * 0.45), fill=255)


def _cloud(d: ImageDraw.ImageDraw, cx: float, cy: float, w: float):
    h = w * 0.60
    d.rounded_rectangle(
        (cx - w * 0.50, cy - h * 0.10, cx + w * 0.50, cy + h * 0.36), radius=h * 0.24, fill=0
    )
    d.ellipse((cx - w * 0.34, cy - h * 0.50, cx - w * 0.04, cy + h * 0.12), fill=0)
    d.ellipse((cx - w * 0.12, cy - h * 0.82, cx + w * 0.24, cy + h * 0.02), fill=0)
    d.ellipse((cx + w * 0.06, cy - h * 0.46, cx + w * 0.38, cy + h * 0.12), fill=0)


def _drop(d: ImageDraw.ImageDraw, x: float, y: float, r: float):
    d.ellipse((x - r, y - r * 0.6, x + r, y + r * 1.0), fill=0)
    d.polygon([(x, y - r * 2.15), (x - r * 0.86, y + r * 0.05), (x + r * 0.86, y + r * 0.05)], fill=0)


def _flake(d: ImageDraw.ImageDraw, x: float, y: float, r: float):
    rw = max(2, int(round(r * 0.30)))
    for k in range(3):
        a = math.radians(k * 60 + 90)
        dx, dy = r * math.cos(a), r * math.sin(a)
        d.line((x - dx, y - dy, x + dx, y + dy), fill=0, width=rw)
    d.ellipse((x - r * 0.22, y - r * 0.22, x + r * 0.22, y + r * 0.22), fill=0)


def _bolt(d: ImageDraw.ImageDraw, cx: float, cy: float, w: float):
    pts = [
        (cx + w * 0.12, cy - w * 0.62),
        (cx - w * 0.40, cy + w * 0.06),
        (cx - w * 0.02, cy + w * 0.06),
        (cx - w * 0.18, cy + w * 0.66),
        (cx + w * 0.40, cy - w * 0.10),
        (cx + w * 0.04, cy - w * 0.10),
    ]
    d.polygon(pts, fill=0)


def icon_image(kind: str, size: int, is_day: bool = True) -> Image.Image:
    """Draw a bold 1-bit friendly weather icon; returned as L-mode tile (0=black, 255=white)."""
    S = 4
    s = size * S
    tile = Image.new("L", (s, s), 255)
    d = ImageDraw.Draw(tile)

    def sun_moon(cx, cy, r):
        if is_day:
            _sun(d, cx, cy, r)
        else:
            _moon(d, cx, cy, r)

    # Map detailed kinds down to a small set of bold, glanceable shapes.
    simple = {
        "few": "partly",
        "showers": "rain",
        "snow_showers": "snow",
        "thunder_snow": "thunder",
        "thunder_sleet": "thunder",
    }.get(kind, kind)

    if simple == "clear":
        sun_moon(s * 0.5, s * 0.5, s * (0.21 if is_day else 0.24))
    elif simple == "partly":
        sun_moon(s * 0.34, s * 0.33, s * 0.145)
        _cloud(d, s * 0.57, s * 0.53, s * 0.64)
    elif simple == "cloudy":
        _cloud(d, s * 0.5, s * 0.46, s * 0.80)
    elif simple in ("rain", "snow", "sleet", "thunder"):
        _cloud(d, s * 0.5, s * 0.40, s * 0.76)
        if simple == "rain":
            for x in (0.34, 0.50, 0.66):
                _drop(d, s * x, s * 0.72, s * 0.052)
        elif simple == "snow":
            for x in (0.32, 0.50, 0.68):
                _flake(d, s * x, s * 0.75, s * 0.085)
        elif simple == "sleet":
            _drop(d, s * 0.34, s * 0.72, s * 0.050)
            _flake(d, s * 0.50, s * 0.75, s * 0.085)
            _drop(d, s * 0.66, s * 0.72, s * 0.050)
        else:  # thunder
            _bolt(d, s * 0.52, s * 0.72, s * 0.34)
    elif simple == "fog":
        for i, (x0, x1) in enumerate([(0.16, 0.84), (0.24, 0.92), (0.10, 0.76), (0.22, 0.88)]):
            y = s * (0.30 + i * 0.14)
            d.rounded_rectangle((s * x0, y, s * x1, y + s * 0.085), radius=s * 0.042, fill=0)
    else:
        _cloud(d, s * 0.5, s * 0.48, s * 0.74)
    return tile.resize((size, size), Image.LANCZOS)


# --------------------------------------------------------------------------- render


def _fit_font(cfg: dict, text: str, size: int, max_w: int) -> ImageFont.FreeTypeFont:
    f = font(cfg, size)
    while size > 12 and f.getlength(text) > max_w:
        size -= 2
        f = font(cfg, size)
    return f


def _map_temp_y(value: float, values: list[float], top: float, bottom: float) -> float:
    lo, hi = min(values), max(values)
    if hi - lo < 1e-9:
        return (top + bottom) / 2.0
    return bottom - (value - lo) / (hi - lo) * (bottom - top)


def _smooth_curve(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Monotone cubic Hermite curve through *points* (no overshoot)."""
    n = len(points)
    if n < 3:
        return list(points)
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    dx = [xs[i + 1] - xs[i] for i in range(n - 1)]
    slopes = [(ys[i + 1] - ys[i]) / dx[i] for i in range(n - 1)]
    tang = [0.0] * n
    tang[0] = slopes[0]
    tang[-1] = slopes[-1]
    for i in range(1, n - 1):
        if slopes[i - 1] * slopes[i] > 0:
            tang[i] = (slopes[i - 1] + slopes[i]) / 2.0
    for i in range(n - 1):
        if abs(slopes[i]) < 1e-9:
            tang[i] = tang[i + 1] = 0.0
        else:
            a = tang[i] / slopes[i]
            b = tang[i + 1] / slopes[i]
            hyp = math.hypot(a, b)
            if hyp > 3:
                a *= 3 / hyp
                b *= 3 / hyp
                tang[i] = a * slopes[i]
                tang[i + 1] = b * slopes[i]
    out = []
    for i in range(n - 1):
        x0, x1 = xs[i], xs[i + 1]
        y0, y1 = ys[i], ys[i + 1]
        h = x1 - x0
        steps = 16
        for k in range(steps):
            u = k / steps
            u2, u3 = u * u, u * u * u
            h00 = 2 * u3 - 3 * u2 + 1
            h10 = u3 - 2 * u2 + u
            h01 = -2 * u3 + 3 * u2
            h11 = u3 - u2
            y = h00 * y0 + h10 * h * tang[i] + h01 * y1 + h11 * h * tang[i + 1]
            out.append((x0 + u * h, y))
    out.append(points[-1])
    return out


def _draw_curve(d: ImageDraw.ImageDraw, pts: list[tuple[float, float]], width: int = 5, dashed: bool = False, dash: float = 14, gap: float = 9):
    if len(pts) < 2:
        return
    if not dashed:
        d.line(pts, fill=0, width=width, joint="curve")
        return
    on = True
    phase = 0.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg <= 0:
            continue
        pos = 0.0
        while pos < seg:
            limit = dash if on else gap
            step = min(seg - pos, limit - phase)
            t0 = pos / seg
            t1 = (pos + step) / seg
            if on:
                d.line(
                    (
                        x0 + (x1 - x0) * t0,
                        y0 + (y1 - y0) * t0,
                        x0 + (x1 - x0) * t1,
                        y0 + (y1 - y0) * t1,
                    ),
                    fill=0,
                    width=width,
                )
            pos += step
            phase += step
            if phase >= limit - 1e-6:
                phase = 0.0
                on = not on


def _trend_days_for_render(model: dict, now: datetime) -> list[dict]:
    td = [x for x in (model.get("trend_days") or []) if isinstance(x, dict)][:4]
    if td:
        return td
    # Backward compatibility for older normalized model JSON without trend_days.
    out = []
    today = model.get("today") or {}
    if today.get("tmax_c") is not None and today.get("tmin_c") is not None:
        out.append(
            {
                "label": "今天",
                "month": now.month,
                "day": now.day,
                "text": today.get("text") or "",
                "kind": today.get("kind") or "partly",
                "tmax_c": today["tmax_c"],
                "tmin_c": today["tmin_c"],
                "wind_day": "",
                "wind_night": "",
            }
        )
    for day in model.get("days") or []:
        if len(out) >= 4:
            break
        out.append(day)
    return out


def render(model: dict, cfg: dict, now: datetime, stale: bool = False, stale_since: str = "", battery: dict | None = None) -> tuple[Image.Image, Image.Image]:
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)

    L = 64
    R = W - 64  # 1384

    # ---- header
    loc = model.get("location") or ""
    d.text((L, 34), loc, font=font(cfg, 58), fill=0, anchor="lt")
    weekday = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][now.weekday()]
    batt = battery or {}
    lvl = batt.get("level")
    level = -1
    if lvl is not None:
        try:
            level = int(lvl)
        except (TypeError, ValueError):
            level = -1
    charging = bool(batt.get("charging"))
    low_warning = (0 <= level < 20) and not charging
    if level < 0:
        btxt = "电量 --"
    elif charging:
        btxt = f"电量 {level}%（充电中）"
    elif low_warning:
        btxt = f"电量 {level}% 请充电！"
    else:
        btxt = f"电量 {level}%"
    date_txt = f"{now.year}年{now.month}月{now.day}日 {weekday}"
    # clock (kept inside CLOCK_BOX for legacy partial-update mode)
    clock_txt = f"{now.hour:02d}:{now.minute:02d}"
    if cfg.get("clock_updates", True):
        d.text((R, 34), clock_txt, font=font(cfg, 140), fill=0, anchor="rt")
    else:
        d.text((R, 34), date_txt, font=_fit_font(cfg, date_txt, 58, 600), fill=0, anchor="rt")

    # battery on the left, second line
    d.text((L, 104), btxt, font=_fit_font(cfg, btxt, 46, 420), fill=0, anchor="lt")

    # lunar + solar term on the right, second line
    lunar = model.get("lunar_date") or ""
    lunar_year = model.get("lunar_year") or ""
    term = model.get("solar_term") or ""
    lunar_txt = ""
    if lunar:
        lunar_txt = f"农历{lunar_year}年{lunar}" if lunar_year else f"农历{lunar}"
    if lunar_txt and term:
        right2 = f"{lunar_txt} · {term}"
    elif lunar_txt:
        right2 = lunar_txt
    elif term:
        right2 = term
    else:
        right2 = ""
    if right2:
        d.text((R, 104), right2, font=_fit_font(cfg, right2, 46, 680), fill=0, anchor="rt")

    d.rectangle((L, 174, R, 180), fill=0)

    # ---- big current temperature
    cur = model["current"]
    temp_txt = fmt_temp(cur["temp_c"])
    tf = font(cfg, 280)
    while tf.getlength(temp_txt) > 790 and tf.size > 220:
        tf = font(cfg, tf.size - 10)
    d.text((56, 190), temp_txt, font=tf, fill=0, anchor="lt")

    # ---- condition block (right of temperature)
    kind = cur.get("kind") or "partly"
    cond_txt = cur.get("text") or "多云"
    tile = icon_image(kind, 160, True)
    img.paste(tile, (890, 200))
    d = ImageDraw.Draw(img)
    cond_f = _fit_font(cfg, cond_txt, 110, 300)
    d.text((1084, 204), cond_txt, font=cond_f, fill=0, anchor="lt")
    feel = cur.get("feels_c")
    feel_txt = f"体感 {fmt_temp(feel)}" if feel is not None else "体感 --"
    d.text((1084, 350), feel_txt, font=_fit_font(cfg, feel_txt, 52, 300), fill=0, anchor="lt")
    hum = model.get("humidity")
    if hum is not None:
        hum_txt = f"湿度 {int(hum)}%"
        d.text((1084, 408), hum_txt, font=_fit_font(cfg, hum_txt, 48, 300), fill=0, anchor="lt")

    # ---- info rows
    today = model["today"]
    hi_lo = f"今日 最高 {fmt_temp(today['tmax_c'])}   最低 {fmt_temp(today['tmin_c'])}"
    d.text((L, 462), hi_lo, font=_fit_font(cfg, hi_lo, 64, 1280), fill=0, anchor="lt")

    wind_txt = wind_text(cur)
    sun_parts = []
    if model.get("sunrise"):
        sun_parts.append(f"日出 {model['sunrise']}")
    if model.get("sunset"):
        sun_parts.append(f"日落 {model['sunset']}")
    if sun_parts:
        wind_txt += "    " + "  ".join(sun_parts)
    d.text((L, 534), wind_txt, font=_fit_font(cfg, wind_txt, 50, 1280), fill=0, anchor="lt")

    rain_txt = f"今日降水 {float(model.get('precip_today_mm', 0.0)):.1f} mm"
    if model.get("warn_text"):
        rain_txt += f"    {model['warn_text']}"
    d.text((L, 596), rain_txt, font=_fit_font(cfg, rain_txt, 50, 1280), fill=0, anchor="lt")

    d.rectangle((L, 656, R, 662), fill=0)

    # ---- 4-day temperature trend chart (今天/明天/后天/大后天)
    trend = _trend_days_for_render(model, now)
    n = len(trend)
    if n:
        col_w = (R - L) // n
        centers = [L + int((i + 0.5) * col_w) for i in range(n)]
        max_day_w = col_w - 28
        for i, day in enumerate(trend):
            x0 = L + i * col_w
            if i:
                d.rectangle((x0 - 14, 668, x0 - 8, 772), fill=0)
            head = f"{day.get('label', '')} {day.get('month', 0)}/{day.get('day', 0)}"
            d.text((centers[i], 668), head, font=_fit_font(cfg, head, 42, max_day_w), fill=0, anchor="mt")
            dtxt = day.get("text") or "多云"
            dkind = day.get("kind") or "partly"
            icon_sz = 54
            cfont = _fit_font(cfg, dtxt, 44, max_day_w - icon_sz - 8)
            tw = cfont.getlength(dtxt)
            total = icon_sz + 8 + tw
            sx = int(round(centers[i] - total / 2))
            dtile = icon_image(dkind, icon_sz, True)
            img.paste(dtile, (sx, 716))
            d = ImageDraw.Draw(img)
            d.text((sx + icon_sz + 8, 722), dtxt, font=cfont, fill=0, anchor="lt")

        highs = [float(day["tmax_c"]) for day in trend]
        lows = [float(day["tmin_c"]) for day in trend]
        high_pts = [(centers[i], _map_temp_y(highs[i], highs, 820, 848)) for i in range(n)]
        low_pts = [(centers[i], _map_temp_y(lows[i], lows, 864, 892)) for i in range(n)]
        if n >= 2:
            _draw_curve(d, _smooth_curve(high_pts), width=5, dashed=False)
            _draw_curve(d, _smooth_curve(low_pts), width=5, dashed=True, dash=14, gap=9)

        for i, day in enumerate(trend):
            hi = f"高 {fmt_temp(day['tmax_c'])}"
            d.text((centers[i], 776), hi, font=_fit_font(cfg, hi, 36, max_day_w), fill=0, anchor="mt")
            x, y = high_pts[i]
            r = 6
            d.ellipse((x - r, y - r, x + r, y + r), fill=0)
            lo = f"低 {fmt_temp(day['tmin_c'])}"
            d.text((centers[i], 900), lo, font=_fit_font(cfg, lo, 36, max_day_w), fill=0, anchor="mt")
            x, y = low_pts[i]
            s = 5
            d.rectangle((x - s, y - s, x + s, y + s), fill=0)

        for i, day in enumerate(trend):
            x0 = L + i * col_w
            if i:
                d.rectangle((x0 - 14, 940, x0 - 8, 1022), fill=0)
            wd = day.get("wind_day")
            wn = day.get("wind_night")
            if wd is None and wn is None:
                legacy = day.get("wind") or ""
                if legacy:
                    d.text((centers[i], 944), legacy, font=_fit_font(cfg, legacy, 36, max_day_w), fill=0, anchor="mt")
            else:
                if wd:
                    line = f"白天 {wd}"
                    d.text((centers[i], 944), line, font=_fit_font(cfg, line, 36, max_day_w), fill=0, anchor="mt")
                if wn:
                    line = f"夜间 {wn}"
                    d.text((centers[i], 982), line, font=_fit_font(cfg, line, 36, max_day_w), fill=0, anchor="mt")

    # ---- footer
    if low_warning:
        # High-visibility inverted bar when battery is below 20% and not charging.
        d.rectangle((L, 1030, R, 1068), fill=0)
        warn = f"电量低（{level}%）请立即充电"
        d.text((W // 2, 1049), warn, font=font(cfg, 30), fill=255, anchor="mm")
    else:
        if stale:
            msg = f"⚠ 更新失败 ｜ 显示 {stale_since or ''} 缓存"
            d.text((L, 1038), msg, font=_fit_font(cfg, msg, 24, 900), fill=0, anchor="lt")
        else:
            src = f"中央气象台 nmc.cn ｜ {refresh_label(cfg)}"
            d.text((L, 1038), src, font=font(cfg, 24), fill=0, anchor="lt")
        if model.get("publish_time"):
            gen = f"观测 {model['publish_time']}"
        else:
            gen = f"生成 {now.month:02d}-{now.day:02d} {now.hour:02d}:{now.minute:02d}"
        d.text((R, 1038), gen, font=font(cfg, 24), fill=0, anchor="rt")

    bit = img.convert("1", dither=Image.Dither.NONE if hasattr(Image, "Dither") else 0)
    clock = bit.crop((CLOCK_BOX[0], CLOCK_BOX[1], CLOCK_BOX[0] + CLOCK_BOX[2], CLOCK_BOX[1] + CLOCK_BOX[3]))
    return bit, clock


def kindle_variant(img: Image.Image, clock: Image.Image, cfg: dict):
    """Return (framebuffer image, clock crop, (x, y, w, h)) for the Kindle FBInk viewport.

    The dashboard is authored in 1448x1072 landscape; the Kindle framebuffer/FBInk
    default viewport is portrait 1072x1448, so the image is rotated and the clock
    crop's position is transformed with it.
    """
    rot = str(cfg.get("kindle_rotation", "cw90")).lower()
    x0, y0, w, h = CLOCK_BOX
    if rot in ("cw90", "90cw", "270"):
        out = img.transpose(Image.ROTATE_270)
        ck = clock.transpose(Image.ROTATE_270)
        pos = (H - (y0 + h), x0, h, w)
    elif rot in ("ccw90", "90ccw", "90"):
        out = img.transpose(Image.ROTATE_90)
        ck = clock.transpose(Image.ROTATE_90)
        pos = (y0, W - (x0 + w), h, w)
    elif rot == "180":
        out = img.transpose(Image.ROTATE_180)
        ck = clock.transpose(Image.ROTATE_180)
        pos = (W - (x0 + w), H - (y0 + h), w, h)
    else:
        out, ck, pos = img, clock, (x0, y0, w, h)
    return out, ck, pos


# --------------------------------------------------------------------------- state + service


def save_atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def atomic_save_png(path: Path, img: Image.Image):
    tmp = path.with_suffix(path.suffix + ".tmp")
    img.save(tmp, format="PNG", optimize=True)
    os.replace(tmp, path)


class Service:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.tz = ZoneInfo(cfg["timezone"])
        self.state_dir = ROOT / cfg["state_dir"]
        self.www_dir = ROOT / cfg["www_dir"]
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.www_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.model = None
        self.battery = {"level": None, "charging": False, "at": None}
        self.meta = {
            "status": "starting",
            "last_attempt": None,
            "last_success": None,
            "last_error": None,
            "stale_show": None,
            "generated": None,
            "model": cfg["model"],
        }
        self.last_fetch_at = None
        self.log = logging.getLogger("kindle-weather")
        self._load_cached()

    # ---- persistence
    def _meta_path(self):
        return self.state_dir / "meta.json"

    def _model_path(self):
        return self.state_dir / "last_data.json"

    def _load_cached(self):
        try:
            if self._meta_path().exists():
                self.meta = json.loads(self._meta_path().read_text())
            if self._model_path().exists():
                self.model = json.loads(self._model_path().read_text())
            if (self.state_dir / "battery.json").exists():
                self.battery = json.loads((self.state_dir / "battery.json").read_text())
        except Exception as e:
            self.log.warning("failed loading cache: %s", e)

    def _save_meta(self):
        save_atomic(self._meta_path(), json.dumps(self.meta, ensure_ascii=False, indent=2).encode())

    def _save_model(self, model: dict):
        save_atomic(self._model_path(), json.dumps(model, ensure_ascii=False).encode())

    def _publish(self, img: Image.Image, clock: Image.Image, generated: str | None = None, version=None):
        atomic_save_png(self.www_dir / "latest.png", img)
        atomic_save_png(self.www_dir / "clock.png", clock)
        kimg, kclock, pos = kindle_variant(img, clock, self.cfg)
        kdir = self.www_dir / "kindle"
        kdir.mkdir(parents=True, exist_ok=True)
        atomic_save_png(kdir / "latest.png", kimg)
        atomic_save_png(kdir / "clock.png", kclock)
        save_atomic(kdir / "clock.pos", ("%d %d %d %d\n" % pos).encode())
        if version is not None:
            self.meta["version"] = int(version)
        ver = self.meta.get("version")
        if ver is not None:
            save_atomic(kdir / "version.txt", (str(ver) + "\n").encode())
        save_atomic(
            kdir / "info.json",
            json.dumps(
                {
                    "rotation": self.cfg.get("kindle_rotation", "cw90"),
                    "size": list(kimg.size),
                    "clock_box": list(pos),
                    "generated": generated or self.meta.get("generated"),
                    "stale": self.meta.get("status") == "stale",
                    "version": ver,
                    "battery": self.battery,
                    "refresh_label": refresh_label(self.cfg),
                },
                ensure_ascii=False,
                indent=2,
            ).encode(),
        )

    # ---- refresh paths
    def fetch_and_render(self):
        now = datetime.now(self.tz)
        self.meta["last_attempt"] = now.isoformat(timespec="seconds")
        try:
            raw = fetch_nmc(self.cfg)
            model = build_model(raw, self.cfg, now)
            img, clock = render(model, self.cfg, now, battery=self.battery)
            self._publish(img, clock, now.isoformat(timespec="seconds"), version=int(now.timestamp()))
            self._save_model(model)
            self.model = model
            self.last_fetch_at = now
            self.meta.update(
                status="ok",
                last_success=now.isoformat(timespec="seconds"),
                last_error=None,
                stale_show=None,
                generated=now.isoformat(timespec="seconds"),
                model=model.get("model"),
                ref_time=model.get("ref_time"),
            )
            self.log.info("refresh ok: temp=%.1fC cond=%s obs=%s", model["current"]["temp_c"], model["current"]["text"], model.get("publish_time"))
        except Exception as e:
            self.meta["last_error"] = f"{type(e).__name__}: {e}"
            self.log.exception("refresh failed: %s", e)
            if self.model is not None:
                self.meta["status"] = "stale"
                self.meta["stale_show"] = (self.model.get("updated_at") or "")[:16]
                try:
                    img, clock = render(
                        self.model, self.cfg, now, stale=True, stale_since=self._friendly(self.model.get("updated_at")),
                        battery=self.battery,
                    )
                    self._publish(img, clock, now.isoformat(timespec="seconds"), version=int(now.timestamp()))
                    self.meta["generated"] = now.isoformat(timespec="seconds")
                except Exception as e2:
                    self.log.exception("stale render failed: %s", e2)
                    self.meta["last_error"] += f" | stale render: {e2}"
            else:
                self.meta["status"] = "error"
                self._render_placeholder(now)
        self._save_meta()

    def _friendly(self, iso: str) -> str:
        try:
            dt = datetime.fromisoformat(iso)
            return dt.strftime("%m-%d %H:%M")
        except Exception:
            return (iso or "")[:16]

    def _render_placeholder(self, now: datetime):
        img = Image.new("L", (W, H), 255)
        d = ImageDraw.Draw(img)
        d.text((W // 2, H // 2 - 80), "天气数据暂不可用", font=font(self.cfg, 110), fill=0, anchor="mm")
        d.text((W // 2, H // 2 + 60), "将自动重试", font=font(self.cfg, 64), fill=0, anchor="mm")
        bit = img.convert("1", dither=Image.Dither.NONE if hasattr(Image, "Dither") else 0)
        clock = bit.crop((CLOCK_BOX[0], CLOCK_BOX[1], CLOCK_BOX[0] + CLOCK_BOX[2], CLOCK_BOX[1] + CLOCK_BOX[3]))
        self.meta["generated"] = now.isoformat(timespec="seconds")
        self._publish(bit, clock, now.isoformat(timespec="seconds"), version=int(now.timestamp()))

    def tick_clock(self):
        """Re-render the current model with the latest minute (no network fetch)."""
        with self.lock:
            now = datetime.now(self.tz)
            model = self.model
            if model is None:
                return
            stale = self.meta.get("status") == "stale"
            try:
                img, clock = render(
                    model,
                    self.cfg,
                    now,
                    stale=stale,
                    stale_since=self._friendly(model.get("updated_at")) if stale else "",
                    battery=self.battery,
                )
                self._publish(img, clock, now.isoformat(timespec="seconds"))
                self.meta["generated"] = now.isoformat(timespec="seconds")
            except Exception as e:
                self.log.exception("clock tick failed: %s", e)

    def set_battery(self, level: int, charging: bool):
        """Kindle reported its battery level; re-render now (no version bump)."""
        with self.lock:
            now = datetime.now(self.tz)
            self.battery = {"level": int(level), "charging": bool(charging), "at": now.isoformat(timespec="seconds")}
            save_atomic(self.state_dir / "battery.json", json.dumps(self.battery).encode())
            if self.model is None:
                return
            stale = self.meta.get("status") == "stale"
            try:
                img, clock = render(
                    self.model,
                    self.cfg,
                    now,
                    stale=stale,
                    stale_since=self._friendly(self.model.get("updated_at")) if stale else "",
                    battery=self.battery,
                )
                self._publish(img, clock, now.isoformat(timespec="seconds"))
                self.meta["generated"] = now.isoformat(timespec="seconds")
                self._save_meta()
            except Exception as e:
                self.log.exception("battery re-render failed: %s", e)

    def should_fetch(self, now: datetime) -> bool:
        # The loop ticks once per minute, so this fires exactly once at each aligned minute.
        every = max(1, int(self.cfg["refresh_every_minutes"]))
        return (now.minute % every) == (int(self.cfg["refresh_minute"]) % every)

    def run_scheduler(self):
        # initial fetch at startup
        with self.lock:
            self.fetch_and_render()
        while True:
            now = datetime.now(self.tz)
            nxt = (now.replace(second=0, microsecond=0) + timedelta(minutes=1))
            sleep_s = max(0.2, (nxt - now).total_seconds())
            time.sleep(sleep_s)
            now = datetime.now(self.tz)
            try:
                if self.should_fetch(now):
                    with self.lock:
                        self.fetch_and_render()
                elif self.cfg.get("clock_updates", True):
                    self.tick_clock()
            except Exception as e:
                self.log.exception("scheduler error: %s", e)


class Handler(BaseHTTPRequestHandler):
    service: Service = None  # type: ignore

    def log_message(self, fmt, *args):
        logging.getLogger("http").debug("%s - %s", self.address_string(), fmt % args)

    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        svc = self.service
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            html = (
                "<!doctype html><meta charset='utf-8'><title>Kindle Weather</title>"
                "<style>body{margin:0;background:#111;color:#eee;font-family:sans-serif;text-align:center}"
                "img{width:100%;max-width:1448px;height:auto}pre{text-align:left;display:inline-block;padding:8px}</style>"
                f"<h3>Kindle Weather · {svc.cfg.get('location_label','')}</h3>"
                "<img src='/latest.png' alt='weather'><pre id='h'></pre>"
                "<script>fetch('/health').then(r=>r.json()).then(j=>document.getElementById('h').textContent=JSON.stringify(j,null,2))</script>"
            ).encode("utf-8")
            return self._send(200, html, "text/html; charset=utf-8")
        if path == "/latest.png":
            try:
                return self._send(200, (svc.www_dir / "latest.png").read_bytes(), "image/png")
            except FileNotFoundError:
                return self._send(503, b"not ready", "text/plain")
        if path == "/clock.png":
            try:
                return self._send(200, (svc.www_dir / "clock.png").read_bytes(), "image/png")
            except FileNotFoundError:
                return self._send(503, b"not ready", "text/plain")
        if path == "/kindle/latest.png":
            try:
                return self._send(200, (svc.www_dir / "kindle" / "latest.png").read_bytes(), "image/png")
            except FileNotFoundError:
                return self._send(503, b"not ready", "text/plain")
        if path == "/kindle/clock.png":
            try:
                return self._send(200, (svc.www_dir / "kindle" / "clock.png").read_bytes(), "image/png")
            except FileNotFoundError:
                return self._send(503, b"not ready", "text/plain")
        if path == "/kindle/clock.pos":
            try:
                return self._send(200, (svc.www_dir / "kindle" / "clock.pos").read_bytes(), "text/plain")
            except FileNotFoundError:
                return self._send(503, b"not ready", "text/plain")
        if path == "/kindle/battery":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try:
                lvl = int(q.get("level", ["-1"])[0])
            except ValueError:
                lvl = -1
            chg = q.get("charging", ["0"])[0] in ("1", "true", "True")
            svc.set_battery(lvl, chg)
            return self._send(200, json.dumps(svc.battery, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        if path == "/kindle/version.txt":
            try:
                return self._send(200, (svc.www_dir / "kindle" / "version.txt").read_bytes(), "text/plain")
            except FileNotFoundError:
                return self._send(503, b"not ready", "text/plain")
        if path == "/kindle/info.json":
            try:
                return self._send(200, (svc.www_dir / "kindle" / "info.json").read_bytes(), "application/json; charset=utf-8")
            except FileNotFoundError:
                return self._send(503, b"{}", "application/json")
        if path == "/health":
            with svc.lock:
                meta = dict(svc.meta)
            meta["config"] = {
                "location": svc.cfg.get("location_label"),
                "lat": svc.cfg["lat"],
                "lon": svc.cfg["lon"],
                "model": svc.cfg["model"],
                "refresh_minute": svc.cfg["refresh_minute"],
                "refresh_every_minutes": svc.cfg["refresh_every_minutes"],
                "clock_updates": svc.cfg.get("clock_updates", True),
            }
            meta["png_bytes"] = (svc.www_dir / "latest.png").stat().st_size if (svc.www_dir / "latest.png").exists() else 0
            return self._send(200, json.dumps(meta, ensure_ascii=False, indent=2).encode(), "application/json; charset=utf-8")
        if path == "/latest.json":
            return self._send(200, (svc.state_dir / "last_data.json").read_bytes(), "application/json; charset=utf-8")
        return self._send(404, b"not found", "text/plain")


def setup_logging(cfg: dict):
    state_dir = ROOT / cfg["state_dir"]
    state_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)
    fh = logging.handlers.RotatingFileHandler(state_dir / "service.log", maxBytes=1_000_000, backupCount=3)
    fh.setFormatter(fmt)
    root.addHandler(fh)


def cmd_preview(args, cfg: dict):
    tz = ZoneInfo(cfg["timezone"])
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    if args.from_json:
        model = load_model(Path(args.from_json), cfg, now)
    else:
        raw = fetch_nmc(cfg)
        model = build_model(raw, cfg, now)
    batt = {"level": args.battery, "charging": args.charging} if args.battery is not None else None
    img, clock = render(model, cfg, now, stale=args.stale, stale_since="12-24 21:05" if args.stale else "", battery=batt)
    out = Path(args.out) if args.out else ROOT.parent / "preview" / "sample.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG", optimize=True)
    cout = out.with_name(out.stem + "_clock.png")
    clock.save(cout, format="PNG", optimize=True)
    data_out = out.with_suffix(".json")
    save_atomic(data_out, json.dumps(model, ensure_ascii=False, indent=2).encode())
    print(f"wrote {out} ({out.stat().st_size} bytes), clock={clock.size}, model={data_out}")
    print(json.dumps(
        {
            "now": now.isoformat(timespec="seconds"),
            "temp": fmt_temp(model["current"]["temp_c"]),
            "condition": model["current"].get("text"),
            "high": fmt_temp(model["today"]["tmax_c"]),
            "low": fmt_temp(model["today"]["tmin_c"]),
            "wind": wind_text(model["current"]),
            "precip_today": model.get("precip_today_mm"),
            "warning": model.get("warn_text"),
            "humidity": model.get("humidity"),
            "sunrise": model.get("sunrise"),
            "sunset": model.get("sunset"),
            "solar_term": model.get("solar_term"),
            "lunar_date": model.get("lunar_date"),
            "lunar_year": model.get("lunar_year"),
            "publish": model.get("publish_time"),
            "days": [
                (x["label"], x["text"], fmt_temp(x["tmax_c"]), fmt_temp(x["tmin_c"]), x.get("wind_day", ""), x.get("wind_night", ""))
                for x in model["days"]
            ],
            "trend_days": [
                (x["label"], x["date"], x["text"], fmt_temp(x["tmax_c"]), fmt_temp(x["tmin_c"]), x.get("wind_day", ""), x.get("wind_night", ""))
                for x in model.get("trend_days", [])
            ],
        },
        ensure_ascii=False,
        indent=2,
    ))


def cmd_once(cfg: dict):
    setup_logging(cfg)
    svc = Service(cfg)
    svc.fetch_and_render()
    return 0 if svc.meta.get("status") == "ok" else 1


def cmd_serve(args, cfg: dict):
    setup_logging(cfg)
    if args.port:
        cfg["port"] = args.port
    svc = Service(cfg)
    Handler.service = svc
    httpd = ThreadingHTTPServer(("0.0.0.0", int(cfg["port"])), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True, name="http")
    t.start()
    logging.getLogger("kindle-weather").info(
        "serving on 0.0.0.0:%s (location=%s, lat=%s lon=%s, refresh minute=%s every %s min, clock_updates=%s)",
        cfg["port"], cfg.get("location_label"), cfg["lat"], cfg["lon"], cfg["refresh_minute"], cfg["refresh_every_minutes"], cfg.get("clock_updates", True),
    )
    try:
        svc.run_scheduler()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_preview = sub.add_parser("preview")
    p_preview.add_argument("--from-json")
    p_preview.add_argument("--now")
    p_preview.add_argument("--out")
    p_preview.add_argument("--stale", action="store_true")
    p_preview.add_argument("--battery", type=int, default=None)
    p_preview.add_argument("--charging", action="store_true")
    sub.add_parser("once")
    p_serve = sub.add_parser("serve")
    p_serve.add_argument("--port", type=int, default=0)
    args = ap.parse_args()
    cfg = load_cfg(Path(args.config))
    if args.cmd == "preview":
        cmd_preview(args, cfg)
    elif args.cmd == "once":
        sys.exit(cmd_once(cfg))
    elif args.cmd == "serve":
        sys.exit(cmd_serve(args, cfg))


if __name__ == "__main__":
    main()
