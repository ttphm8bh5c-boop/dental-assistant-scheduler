from __future__ import annotations

import calendar
import colorsys
import copy
import datetime as dt
import hashlib
import json
import os
import random
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional, Union

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

YEAR = 2027
MONTH = 1
PERIODS = ["AM", "PM", "EVE"]
PERIOD_LABELS = {"AM": "早診", "PM": "午診", "EVE": "晚診"}
DEFAULT_PERIOD_TIMES = {
    "AM": ("09:00", "12:00"),
    "PM": ("14:00", "17:00"),
    "EVE": ("18:00", "21:00"),
}
K_PM_START_PRESETS = ["15:00", "15:30", "16:00", "16:30"]
DOCTOR_ORDER = ["K", "C", "N", "I", "P", "X"]
DOCTORS = list(DOCTOR_ORDER)
MAIN_DOCTOR_ORDER = ["K", "C", "N", "I", "P"]
DOCTOR_PALETTE: dict[str, dict[str, str]] = {
    "K": {
        "solid": "#15803D",
        "fg": "#FFFFFF",
        "tint": "#DCFCE7",
        "text": "#166534",
        "border": "#86EFAC",
        "primary": "#15803D",
        "bg": "#DCFCE7",
    },
    "C": {
        "solid": "#DB2777",
        "fg": "#FFFFFF",
        "tint": "#FCE7F3",
        "text": "#9D174D",
        "border": "#F9A8D4",
        "primary": "#DB2777",
        "bg": "#FCE7F3",
    },
    "N": {
        "solid": "#EA580C",
        "fg": "#FFFFFF",
        "tint": "#FFEDD5",
        "text": "#9A3412",
        "border": "#FDBA74",
        "primary": "#EA580C",
        "bg": "#FFEDD5",
    },
    "I": {
        "solid": "#7E22CE",
        "fg": "#FFFFFF",
        "tint": "#F3E8FF",
        "text": "#6B21A8",
        "border": "#D8B4FE",
        "primary": "#7E22CE",
        "bg": "#F3E8FF",
    },
    "P": {
        "solid": "#0284C7",
        "fg": "#FFFFFF",
        "tint": "#E0F2FE",
        "text": "#075985",
        "border": "#7DD3FC",
        "primary": "#0284C7",
        "bg": "#E0F2FE",
    },
    "X": {
        "solid": "#0F766E",
        "fg": "#FFFFFF",
        "tint": "#CCFBF1",
        "text": "#115E59",
        "border": "#5EEAD4",
        "primary": "#0F766E",
        "bg": "#CCFBF1",
    },
}
_LEGACY_DEFAULT_DOCTOR_COLORS = frozenset(
    {"#018B00", "#CE3178", "#CD8500", "#EE7500", "#8EE5EE", "#7C3AED"}
)
BACKUP_DOCTOR_COLORS: list[str] = ["#4F46E5", "#DC2626", "#0D9488"]


def pick_unique_doctor_color(used_colors: set[str]) -> str:
    """Pick a non-duplicate doctor color: 3 preset backup colors first, then random high-contrast."""
    used_upper = {c.strip().upper() for c in used_colors if c}
    for preset in BACKUP_DOCTOR_COLORS:
        if preset.upper() not in used_upper:
            return preset
    rng = random.Random()
    for _ in range(64):
        h = rng.random()
        s = rng.uniform(0.65, 0.85)
        l = rng.uniform(0.34, 0.46)
        r, g, b = colorsys.hls_to_rgb(h, l, s)
        cand = f"#{int(round(r * 255)):02X}{int(round(g * 255)):02X}{int(round(b * 255)):02X}"
        if cand not in used_upper:
            return cand
    return "#334155"
DOCTOR_CODE_ALIASES = {
    "Dr.L": "I",
    "DR.L": "I",
    "dr.l": "I",
    "L": "I",
    "l": "I",
    "Dr.I": "I",
    "DR.I": "I",
    "dr.i": "I",
    "I": "I",
    "i": "I",
}

CYCLE_ANCHOR_DATE = dt.date(2026, 12, 27)  # Sunday start of Cycle 1 Week 1

WEEK_RANGES = {
    1: ("2027-01-01", "2027-01-03"),
    2: ("2027-01-04", "2027-01-10"),
    3: ("2027-01-11", "2027-01-17"),
    4: ("2027-01-18", "2027-01-24"),
    5: ("2027-01-25", "2027-01-31"),
}
WEEK_LABELS = {
    1: "第1週 (1/1-1/3)",
    2: "第2週 (1/4-1/10)",
    3: "第3週 (1/11-1/17)",
    4: "第4週 (1/18-1/24)",
    5: "第5週 (1/25-1/31)",
}
WEEKDAY_ZH = ["一", "二", "三", "四", "五", "六", "日"]

ACTIVE_ROLE_TYPES: tuple[str, ...] = ()
ROLE_TYPE_LABELS = {
    "duty": "值日生",
}
_LEGACY_ROLE_TYPE_LABELS = {
    "counter": "櫃台",
    "duty": "值日生",
}
ROLE_STATUS_LABELS = {
    "unset": "未設定",
    "disabled": "不需要",
    "enabled": "需要",
}

SCHEMA_VERSION = 4
HARD_WEEKLY_CLINIC_CAP = 12
HARD_DAILY_CLINIC_CAP = 3
HARD_HOLIDAY_WEEKLY_CLINIC_CAP = 10
ANNUAL_LEAVE_CLINIC_CREDIT = 2
HARD_DAILY_MAX_HOURS = 9.0
HARD_WEEKLY_MAX_HOURS = 40.0
HOLIDAY_WEEKLY_CLINIC_CAP = HARD_HOLIDAY_WEEKLY_CLINIC_CAP
SUPPORTED_HOLIDAY_YEARS = frozenset({2026, 2027})
DEFAULT_NO_EVENING_ASSISTANTS = frozenset({"Ruby", "Lily"})
DEFAULT_ASSISTANT_PIN = "0000"
DEFAULT_LEADER_PIN = "00000000"


def validate_pin(raw: Any, expected_len: int, field_name: str = "密碼") -> str:
    """Validate that `raw` is an ASCII numeric string of exact length `expected_len`."""
    if isinstance(raw, bool) or not isinstance(raw, str):
        raise ValueError(f"{field_name} 必須為 {expected_len} 位數字字串。")
    s = raw.strip()
    if len(s) != expected_len or not s.isascii() or not s.isdigit():
        raise ValueError(f"{field_name} 必須為 {expected_len} 位數字（例如 {'0' * expected_len}）。")
    return s


def _migrate_loaded_leader_pin(raw: Any) -> str:
    """Migrate legacy 6-digit leader_pin values from disk to 8-digit Boss PINs."""
    if raw in (None, "", "000000"):
        return DEFAULT_LEADER_PIN
    if isinstance(raw, str):
        s = raw.strip()
        if len(s) == 6 and s.isascii() and s.isdigit():
            return s + "00"
    return validate_pin(raw, 8, "老闆密碼 leader_pin")
DEFAULT_PENDING_ROSTER_NOTES: dict[str, str] = {
    "Lily": "週六不上班（預設不排晚診，週上限 10 診）",
    "Ruby": "只上早、午班（預設不排晚診，週上限 10 診）",
    "Linda": "值日生／見習（暫不進入自動排班，之後再啟用）",
}

# Clinic scheduling holiday credit basis (診所排班折抵口徑):
# 2026-2027 Taiwan clinic holiday baseline; excludes Teachers' Day (9/28) and Xiaonianye per clinic policy,
# labels Lunar New Year as 除夕～初五, and can be adjusted against DGPA official calendars via Holiday Manager.
TAIWAN_NATIONAL_HOLIDAYS: dict[str, str] = {
    # 2026 (農曆新年 除夕～初五共 6 天)
    "2026-01-01": "元旦",
    "2026-02-16": "農曆除夕",
    "2026-02-17": "春節初一",
    "2026-02-18": "春節初二",
    "2026-02-19": "春節初三",
    "2026-02-20": "春節初四",
    "2026-02-21": "春節初五",
    "2026-02-27": "228和平紀念日補假",
    "2026-02-28": "228和平紀念日",
    "2026-04-03": "兒童節補假",
    "2026-04-04": "兒童節",
    "2026-04-05": "清明節",
    "2026-04-06": "清明節補假",
    "2026-05-01": "勞動節",
    "2026-06-19": "端午節",
    "2026-09-25": "中秋節",
    "2026-10-09": "國慶日補假",
    "2026-10-10": "國慶日",
    "2026-10-25": "臺灣光復節",
    "2026-10-26": "光復節補假",
    "2026-12-25": "行憲紀念日",
    # 2027 (農曆新年 除夕～初五共 6 天，2/11 初六開始上班)
    "2027-01-01": "元旦",
    "2027-02-05": "農曆除夕",
    "2027-02-06": "春節初一",
    "2027-02-07": "春節初二",
    "2027-02-08": "春節初三",
    "2027-02-09": "春節初四",
    "2027-02-10": "春節初五",
    "2027-02-28": "228和平紀念日",
    "2027-03-01": "228和平紀念日補假",
    "2027-04-04": "兒童節",
    "2027-04-05": "清明節",
    "2027-04-06": "兒童節補假",
    "2027-04-30": "勞動節補假",
    "2027-05-01": "勞動節",
    "2027-06-09": "端午節",
    "2027-09-15": "中秋節",
    "2027-10-10": "國慶日",
    "2027-10-11": "國慶日補假",
    "2027-10-25": "臺灣光復節",
    "2027-12-24": "行憲紀念日補假",
    "2027-12-25": "行憲紀念日",
    "2027-12-31": "元旦補假",
}

FIXED_SOLAR_HOLIDAYS_MMDD: dict[str, str] = {
    "01-01": "元旦",
    "02-28": "228和平紀念日",
    "04-04": "兒童節",
    "04-05": "清明節",
    "05-01": "勞動節",
    "10-10": "國慶日",
    "10-25": "臺灣光復節",
    "12-25": "行憲紀念日",
}


def is_holiday_calendar_supported(year: int) -> bool:
    """Return True iff full official Taiwan holidays (incl. lunar holidays) are built in for `year`."""
    return int(year) in SUPPORTED_HOLIDAY_YEARS


def default_holidays_for_month(year: int, month: int) -> dict[str, str]:
    """Return official Taiwan national holidays for (year, month) for supported years, else solar-only placeholders."""
    prefix = f"{year:04d}-{month:02d}-"
    if is_holiday_calendar_supported(year):
        hits = {
            d: name
            for d, name in TAIWAN_NATIONAL_HOLIDAYS.items()
            if d.startswith(prefix)
        }
        return dict(sorted(hits.items()))
    # Unsupported year (e.g. 2028+): fixed solar dates only; caller marks holidays_confirmed=False
    hits: dict[str, str] = {}
    for mmdd, name in FIXED_SOLAR_HOLIDAYS_MMDD.items():
        if mmdd.startswith(f"{month:02d}-"):
            hits[f"{year:04d}-{mmdd}"] = f"{name}(暫)"
    return dict(sorted(hits.items()))


def default_holidays_for_cycle(cycle_idx: int) -> dict[str, str]:
    """Return built-in national holidays falling inside 4-week `cycle_idx` (cross-month aware)."""
    cs, ce = cycle_date_range(max(1, int(cycle_idx)))
    hits: dict[str, str] = {}
    cur = cs
    while cur <= ce:
        iso = cur.isoformat()
        if is_holiday_calendar_supported(cur.year):
            if iso in TAIWAN_NATIONAL_HOLIDAYS:
                hits[iso] = TAIWAN_NATIONAL_HOLIDAYS[iso]
        else:
            mmdd = iso[5:]
            if mmdd in FIXED_SOLAR_HOLIDAYS_MMDD:
                hits[iso] = f"{FIXED_SOLAR_HOLIDAYS_MMDD[mmdd]}(暫)"
        cur += dt.timedelta(days=1)
    return dict(sorted(hits.items()))


def short_holiday_label(name: str) -> str:
    """Return a compact display label for national/Lunar New Year holidays in calendar cells."""
    s = str(name or "").strip()
    if not s:
        return ""
    if "除夕" in s:
        return "除夕"
    for k in ("初一", "初二", "初三", "初四", "初五"):
        if k in s:
            return k
    compact_map = {
        "228和平紀念日補假": "228補假",
        "228和平紀念日": "228紀念日",
        "臺灣光復節": "光復節",
        "行憲紀念日補假": "行憲補假",
        "行憲紀念日": "行憲日",
    }
    if s in compact_map:
        return compact_map[s]
    return s if len(s) <= 5 else s[:5]

# Preloaded Cycle 1 (4 weeks, 24 workdays: 2026-12-28 .. 2027-01-23, total = 135 clinics)
PRELOAD_DEC_2026_W1: dict[str, dict[str, list[int]]] = {
    "K": {
        "AM": [],
        "AM+PM": [],
        "PM+EVE": [29, 31],
        "FULL": [],
    },
    "C": {
        "AM": [],
        "AM+PM": [28, 31],
        "PM+EVE": [30],
        "FULL": [],
    },
    "N": {
        "AM": [31],
        "AM+PM": [30],
        "PM+EVE": [],
        "FULL": [28, 29],
    },
    "I": {
        "AM": [30],
        "AM+PM": [28, 29, 31],
        "PM+EVE": [],
        "FULL": [],
    },
    "P": {
        "AM": [],
        "AM+PM": [30],
        "PM+EVE": [31],
        "FULL": [],
    },
}

# Preloaded Jan 2027 Clinic Schedule (Cycle 1 uses day <= 23 = 105 clinics; total Cycle 1 = 135 clinics)
PRELOAD_JAN_2027: dict[str, dict[str, list[int]]] = {
    "K": {
        "AM": [],
        "AM+PM": [2, 15, 23, 26],
        "PM+EVE": [1, 4, 5, 7, 8, 12, 14, 21, 25, 28, 29],
        "FULL": [22],
    },
    "C": {
        "AM": [],
        "AM+PM": [4, 7, 8, 9, 11, 14, 16, 18, 21, 25, 28, 29, 30],
        "PM+EVE": [1, 6, 13, 15, 20, 27],
        "FULL": [],
    },
    "N": {
        "AM": [14, 21, 28],
        "AM+PM": [13, 20, 27],
        "PM+EVE": [],
        "FULL": [11, 12, 18, 19, 25, 26],
    },
    "I": {
        "AM": [1, 6, 13, 20],
        "AM+PM": [4, 5, 7, 8, 11, 12, 14, 18, 19],
        "PM+EVE": [],
        "FULL": [],
    },
    "P": {
        "AM": [],
        "AM+PM": [13, 27],
        "PM+EVE": [5, 6, 14, 19, 20, 28],
        "FULL": [],
    },
}

DEFAULT_STATE_PATH = Path("data") / "state.json"
DEFAULT_DOCTOR_TEMPLATE_FILENAME = "default_doctor_schedule.json"
DEFAULT_LEAVE_TEMPLATE_FILENAME = "default_assistant_leave.json"


# ---------------------------------------------------------------------------
# Time & Normalization Helpers
# ---------------------------------------------------------------------------

def normalize_doctor_code(code: str) -> str:
    """Normalize doctor codes, migrating legacy L / Dr.L aliases -> I."""
    cleaned = (code or "").strip()
    if cleaned in DOCTOR_CODE_ALIASES:
        return DOCTOR_CODE_ALIASES[cleaned]
    upper = cleaned.upper()
    if upper in DOCTOR_CODE_ALIASES:
        return DOCTOR_CODE_ALIASES[upper]
    if upper.startswith("DR."):
        suffix = upper[3:].strip()
        if suffix in DOCTOR_CODE_ALIASES:
            return DOCTOR_CODE_ALIASES[suffix]
        return suffix
    return upper


def format_doctor_display(code: str, name: str = "") -> str:
    """Format doctor display label as 'Dr.I' or 'Dr.I 林依靜' (always prefixed with Dr.)."""
    norm = normalize_doctor_code(code) if code else ""
    prefix = f"Dr.{norm}" if norm else "Dr."
    clean_name = (name or "").strip()
    if clean_name:
        return f"{prefix} {clean_name}"
    return prefix


def format_clinic_staff_requirement(
    min_staff: int,
    desired_staff: int,
    designated_min_count: int = 0,
    doctor_code: str = "",
) -> str:
    """Format clinic staffing requirement text (e.g. '需至少 4 位（可加派），指定名單至少 2 位' or '需 2～3 位（可加派）')."""
    min_s = int(min_staff)
    des_s = max(min_s, int(desired_staff))
    if min_s == des_s:
        base = f"需至少 {min_s} 位（可加派）"
    else:
        base = f"需 {min_s}～{des_s} 位（可加派）"
    if int(designated_min_count) > 0:
        base += f"，指定名單至少 {int(designated_min_count)} 位"
    return base


def hhmm_to_min(s: str) -> int:
    """Convert 'HH:MM' to minutes since 00:00."""
    text = (s or "").strip()
    parts = text.split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid time format (expected HH:MM): {s!r}")
    hour = int(parts[0])
    minute = int(parts[1])
    if hour == 24 and minute == 0:
        return 1440
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Time out of range: {s!r}")
    return hour * 60 + minute


def min_to_hhmm(m: int) -> str:
    """Convert minutes since 00:00 to 'HH:MM'."""
    if m < 0 or m > 1440:
        raise ValueError(f"Minutes out of range: {m}")
    return f"{m // 60:02d}:{m % 60:02d}"


def intervals_overlap(
    s1: Union[int, str],
    e1: Union[int, str],
    s2: Union[int, str],
    e2: Union[int, str],
) -> bool:
    """Return True iff [s1, e1) and [s2, e2) strictly overlap.

    Uses `s1 < e2 and s2 < e1`, so touching endpoints (e.g. 16:30 end and
    16:30 start) do NOT overlap and allow seamless handoff.
    """
    a1 = hhmm_to_min(s1) if isinstance(s1, str) else int(s1)
    b1 = hhmm_to_min(e1) if isinstance(e1, str) else int(e1)
    a2 = hhmm_to_min(s2) if isinstance(s2, str) else int(s2)
    b2 = hhmm_to_min(e2) if isinstance(e2, str) else int(e2)
    return a1 < b2 and a2 < b1


def duration_minutes(start_time: str, end_time: str) -> int:
    """Return non-negative duration in minutes between start_time and end_time."""
    return max(0, hhmm_to_min(end_time) - hhmm_to_min(start_time))


def union_duration_minutes(intervals: list[tuple[int, int]]) -> int:
    """Return total merged minutes across a list of (start_min, end_min) intervals."""
    valid = sorted((s, e) for s, e in intervals if e > s)
    if not valid:
        return 0
    total = 0
    cur_s, cur_e = valid[0]
    for s, e in valid[1:]:
        if s <= cur_e:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return total


def _coerce_date(d: Union[dt.date, str]) -> dt.date:
    """Coerce a date, datetime, or ISO 'YYYY-MM-DD' string into a datetime.date."""
    if isinstance(d, dt.datetime):
        return d.date()
    if isinstance(d, dt.date):
        return d
    return dt.date.fromisoformat(str(d).strip())


def week_start_sunday(d: Union[dt.date, str]) -> dt.date:
    """Return the Sunday date starting the Sun-Sat week containing `d`."""
    d_obj = _coerce_date(d)
    days_since_sunday = (d_obj.weekday() + 1) % 7
    return d_obj - dt.timedelta(days=days_since_sunday)


def week_end_saturday(d: Union[dt.date, str]) -> dt.date:
    """Return the Saturday date ending the Sun-Sat week containing `d`."""
    return week_start_sunday(d) + dt.timedelta(days=6)


def week_key_for_date(d: Union[dt.date, str]) -> str:
    """Return canonical Sun-Sat week key ('YYYY-MM-DD' of Sunday) containing `d`."""
    return week_start_sunday(d).isoformat()


def week_dates_sun_sat(week_key: Union[dt.date, str]) -> list[str]:
    """Return the 7 ISO dates [Sun..Sat] for the week containing `week_key`."""
    ws = week_start_sunday(week_key)
    return [(ws + dt.timedelta(days=i)).isoformat() for i in range(7)]


def week_workdates_mon_sat(week_key: Union[dt.date, str]) -> list[str]:
    """Return the 6 Mon-Sat ISO dates in the Sun-Sat week containing `week_key`."""
    ws = week_start_sunday(week_key)
    return [(ws + dt.timedelta(days=i)).isoformat() for i in range(1, 7)]


def cycle_index_for_date(d: Union[dt.date, str]) -> int:
    """Return 1-based 28-day (4-week) cycle index anchored at CYCLE_ANCHOR_DATE (2026-12-27).

    Cycle 1 = 2026-12-27..2027-01-23, Cycle 2 = 2027-01-24..2027-02-20, etc.
    """
    week_offset = (week_start_sunday(d) - CYCLE_ANCHOR_DATE).days // 7
    return (week_offset // 4) + 1


def week_in_cycle_for_date(d: Union[dt.date, str]) -> int:
    """Return 1..4 week position inside the 4-week cycle for `d`."""
    week_offset = (week_start_sunday(d) - CYCLE_ANCHOR_DATE).days // 7
    return (week_offset % 4) + 1


def cycle_date_range(cycle_idx: int) -> tuple[dt.date, dt.date]:
    """Return inclusive (start_sunday, end_saturday) dates for 4-week cycle `cycle_idx`."""
    start = CYCLE_ANCHOR_DATE + dt.timedelta(days=28 * (int(cycle_idx) - 1))
    return (start, start + dt.timedelta(days=27))


def format_cycle_date_range(cycle_idx: int) -> str:
    """Format 4-week cycle range as `YYYY/M/D–YYYY/M/D` (with end year when cross-year)."""
    cs, ce = cycle_date_range(cycle_idx)
    if cs.year != ce.year:
        return f"{cs.year}/{cs.month}/{cs.day}–{ce.year}/{ce.month}/{ce.day}"
    return f"{cs.year}/{cs.month}/{cs.day}–{ce.month}/{ce.day}"


def format_week_date_range(wk: Union[dt.date, str]) -> str:
    """Format Sun-Sat week range as `YYYY/M/D–YYYY/M/D` (with end year when cross-year)."""
    ws = week_start_sunday(wk)
    we = week_end_saturday(ws)
    if ws.year != we.year:
        return f"{ws.year}/{ws.month}/{ws.day}–{we.year}/{we.month}/{we.day}"
    return f"{ws.year}/{ws.month}/{ws.day}–{we.month}/{we.day}"


def weeks_in_cycle(cycle_idx: int) -> list[str]:
    """Return the 4 canonical Sunday `week_key` strings belonging to `cycle_idx`."""
    start, _ = cycle_date_range(cycle_idx)
    return [(start + dt.timedelta(days=7 * i)).isoformat() for i in range(4)]


def weeks_covering_range(start: Union[dt.date, str], end: Union[dt.date, str]) -> list[str]:
    """Return ordered Sunday `week_key` strings covering all dates in [start, end]."""
    s_sun = week_start_sunday(start)
    e_sun = week_start_sunday(end)
    if s_sun > e_sun:
        return []
    out: list[str] = []
    cur = s_sun
    while cur <= e_sun:
        out.append(cur.isoformat())
        cur += dt.timedelta(days=7)
    return out


def format_week_label(week_key: Union[dt.date, str], include_cycle: bool = True) -> str:
    """Format a Sun-Sat week label like '第1期 第1週 (12/27–1/2)'."""
    ws = week_start_sunday(week_key)
    we = week_end_saturday(ws)
    c_idx = cycle_index_for_date(ws)
    w_in_c = week_in_cycle_for_date(ws)
    span = f"{ws.month}/{ws.day}–{we.month}/{we.day}"
    if include_cycle:
        return f"第{c_idx}期 第{w_in_c}週 ({span})"
    return f"第{w_in_c}週 ({span})"


def week_index_for_date(date_str: str) -> int:
    """Return Mon-Sun week index (1..6) for a YYYY-MM-DD date within its month.

    For Jan 2027 (2027-01-01 is Friday):
    W1 = 1/1-1/3, W2 = 1/4-1/10, W3 = 1/11-1/17, W4 = 1/18-1/24, W5 = 1/25-1/31.
    """
    d = dt.date.fromisoformat(date_str)
    first_weekday = dt.date(d.year, d.month, 1).weekday()  # Mon=0 .. Sun=6
    return ((d.day + first_weekday - 1) // 7) + 1


def real_week_start(date_str: str) -> str:
    """Return the Monday ISO date ('YYYY-MM-DD') of the actual Mon-Sun calendar week containing date_str."""
    d = dt.date.fromisoformat(date_str)
    monday = d - dt.timedelta(days=d.weekday())
    return monday.isoformat()


def real_week_dates(week_start_str: str) -> list[str]:
    """Return the 7 ISO dates [Mon..Sun] starting at Monday week_start_str."""
    mon = dt.date.fromisoformat(week_start_str)
    return [(mon + dt.timedelta(days=i)).isoformat() for i in range(7)]


def month_real_weeks(year: int, month: int) -> list[str]:
    """Return ordered unique Monday ISO week-start strings covering all days in (year, month)."""
    seen: list[str] = []
    seen_set: set[str] = set()
    for d_str in month_days(year, month):
        ws = real_week_start(d_str)
        if ws not in seen_set:
            seen_set.add(ws)
            seen.append(ws)
    return seen


def real_week_start_for_month_week(year: int, month: int, week_idx: int) -> str:
    """Return canonical Monday ISO date ('YYYY-MM-DD') for 1-based month week index `week_idx`."""
    for d_str in month_days(year, month):
        if week_index_for_date(d_str) == week_idx:
            return real_week_start(d_str)
    # Fallback by week offset from month week 1
    first_mon = dt.date.fromisoformat(real_week_start(f"{year:04d}-{month:02d}-01"))
    return (first_mon + dt.timedelta(days=7 * max(0, week_idx - 1))).isoformat()


def weekday_zh_for_date(date_str: str) -> str:
    """Return Chinese weekday character ('一'..'日') for YYYY-MM-DD."""
    d = dt.date.fromisoformat(date_str)
    return WEEKDAY_ZH[d.weekday()]


def scope_to_time_bounds(scope: str) -> tuple[str, str]:
    """Return default (start_time, end_time) for an unavailability scope."""
    if scope == "ALL_DAY":
        return ("00:00", "23:59")
    if scope in DEFAULT_PERIOD_TIMES:
        return DEFAULT_PERIOD_TIMES[scope]
    return ("09:00", "12:00")


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    """Return (year, month) shifted by delta months."""
    total = year * 12 + (month - 1) + delta
    new_year, new_m0 = divmod(total, 12)
    return new_year, new_m0 + 1


def month_days(year: int, month: int) -> list[str]:
    """Return sorted YYYY-MM-DD strings for all days in (year, month)."""
    _, num_days = calendar.monthrange(year, month)
    return [f"{year:04d}-{month:02d}-{d:02d}" for d in range(1, num_days + 1)]


def month_weeks_mon_sat(year: int, month: int) -> list[list[int]]:
    """Return Monday-first 6-column (Mon..Sat) week rows for (year, month), skipping empty rows."""
    cal = calendar.Calendar(firstweekday=0)
    return [w[:6] for w in cal.monthdayscalendar(year, month) if any(w[:6])]


def month_week_ranges(year: int, month: int) -> dict[int, tuple[str, str]]:
    """Return 1-based Mon-Sun week index -> (start_date_iso, end_date_iso) for any month."""
    ranges: dict[int, tuple[str, str]] = {}
    for date_str in month_days(year, month):
        w_idx = week_index_for_date(date_str)
        if w_idx not in ranges:
            ranges[w_idx] = (date_str, date_str)
        else:
            ranges[w_idx] = (ranges[w_idx][0], date_str)
    return ranges


def month_week_labels(year: int, month: int, exclude_sunday: bool = True) -> dict[int, str]:
    """Return 1-based week labels like '第1週 (2/1–2/6)' for any month."""
    by_week: dict[int, list[dt.date]] = {}
    for date_str in month_days(year, month):
        d = dt.date.fromisoformat(date_str)
        if exclude_sunday and d.weekday() == 6:
            continue
        w_idx = week_index_for_date(date_str)
        by_week.setdefault(w_idx, []).append(d)

    labels: dict[int, str] = {}
    for w_idx, d_list in sorted(by_week.items()):
        s, e = d_list[0], d_list[-1]
        if s == e:
            labels[w_idx] = f"第{w_idx}週 ({s.month}/{s.day})"
        else:
            labels[w_idx] = f"第{w_idx}週 ({s.month}/{s.day}–{e.month}/{e.day})"
    return labels


def month_week_indices(
    year: int,
    month: int,
    extra_weeks: Optional[set[int]] = None,
) -> list[int]:
    """Return sorted 1-based week indices present in (year, month) plus any extra_weeks."""
    weeks = {week_index_for_date(d_str) for d_str in month_days(year, month)}
    if extra_weeks:
        weeks.update(int(w) for w in extra_weeks if int(w) >= 1)
    return sorted(weeks) or [1]


def month_week_workday_counts(year: int, month: int) -> dict[int, int]:
    """Return Mon-Sat working day count per 1-based week index in (year, month)."""
    counts: dict[int, int] = {}
    for d_str in month_days(year, month):
        d = dt.date.fromisoformat(d_str)
        w_idx = week_index_for_date(d_str)
        counts.setdefault(w_idx, 0)
        if d.weekday() < 6:
            counts[w_idx] += 1
    return counts


def state_path_for_month(base_dir: Union[str, Path], year: int, month: int) -> Path:
    """Return canonical state JSON path for a given (year, month) inside base_dir."""
    root = Path(base_dir)
    if year == YEAR and month == MONTH:
        return root / "state.json"
    return root / f"state_{year:04d}_{month:02d}.json"


def default_doctor_template_path(base_dir: Union[str, Path]) -> Path:
    """Return canonical path for the saved default 4-week doctor schedule template."""
    return Path(base_dir) / DEFAULT_DOCTOR_TEMPLATE_FILENAME


def default_leave_template_path(base_dir: Union[str, Path]) -> Path:
    """Return canonical path for the saved default 4-week assistant leave template."""
    return Path(base_dir) / DEFAULT_LEAVE_TEMPLATE_FILENAME


def list_saved_months(base_dir: Union[str, Path]) -> list[tuple[int, int]]:
    """List saved (year, month) pairs in base_dir, always including (2027, 1)."""
    root = Path(base_dir)
    months: set[tuple[int, int]] = {(YEAR, MONTH)}
    if root.exists():
        for p in root.glob("state_*.json"):
            m = re.match(r"^state_(\d{4})_(\d{2})\.json$", p.name)
            if m:
                y, mo = int(m.group(1)), int(m.group(2))
                if 1 <= mo <= 12:
                    months.add((y, mo))
    return sorted(months)


# ---------------------------------------------------------------------------
# Core Dataclasses
# ---------------------------------------------------------------------------

def _require_dict(val: Any, ctx: str) -> dict[str, Any]:
    if not isinstance(val, dict):
        raise ValueError(f"{ctx} 必須為 JSON 物件 (dict)")
    return val


def _require_list(val: Any, ctx: str) -> list[Any]:
    if not isinstance(val, list):
        raise ValueError(f"{ctx} 必須為陣列 (list)")
    return val


def _require_strict_int(val: Any, ctx: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{ctx} 必須為整數")
    return val


def _require_strict_bool(val: Any, ctx: str) -> bool:
    if not isinstance(val, bool):
        raise ValueError(f"{ctx} 必須為布林值 (true/false)")
    return val


def _opt_strict_bool(data: dict[str, Any], key: str, default: bool, ctx: str) -> bool:
    if key not in data:
        return default
    return _require_strict_bool(data[key], ctx)


SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2, 3, 4})


def _dedupe_preserve_order(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _dedupe_sorted_iso_dates(dates: Iterable[Any], ctx: str = "日期") -> list[str]:
    cleaned: set[str] = set()
    for raw in dates:
        cleaned.add(_require_iso_date(raw, ctx))
    return sorted(cleaned)


def _migrate_clinic_id_str(cid: str, doc_code_hint: str = "") -> str:
    """Rewrite legacy '_L' clinic IDs (e.g. '2027-01-04_AM_L') to '_I'."""
    text = str(cid or "").strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2}_(?:AM|PM|EVE))_L((?:_\d+)?)$", text)
    if m:
        return f"{m.group(1)}_I{m.group(2)}"
    if doc_code_hint.upper() == "L" and text.endswith("_L"):
        return text[:-2] + "_I"
    return text


def _is_counter_slot_or_role(key: str, data: Any = None) -> bool:
    if str(key or "").endswith("_counter"):
        return True
    if isinstance(data, dict) and str(data.get("role_type", "")).strip() == "counter":
        return True
    return False


def default_counting_rules() -> dict[str, Any]:
    """Return default counting rules with pending-confirmation metadata."""
    return {
        "handoff_1630_count_mode": "combined",  # "separate" | "combined"
        "handoff_1630_confirmed": True,
        "duty_counts_as_clinic": False,
        "duty_counts_as_clinic_confirmed": True,
        "require_min_one_clinic_on_available_day": True,
        "require_min_one_clinic_on_available_day_confirmed": True,
        "holiday_open_policy_confirmed": True,
        "whole_week_leave_policy_confirmed": True,
        "allow_surplus_11_proviso": True,
    }


def _normalize_counting_rules(raw: Any) -> dict[str, Any]:
    base = default_counting_rules()
    if not isinstance(raw, dict):
        return base
    mode = str(raw.get("handoff_1630_count_mode", base["handoff_1630_count_mode"])).strip()
    base["handoff_1630_count_mode"] = mode if mode in ("separate", "combined") else "combined"
    for bkey in (
        "handoff_1630_confirmed",
        "require_min_one_clinic_on_available_day",
        "require_min_one_clinic_on_available_day_confirmed",
        "holiday_open_policy_confirmed",
        "whole_week_leave_policy_confirmed",
    ):
        if bkey in raw and isinstance(raw[bkey], bool):
            base[bkey] = raw[bkey]
    # 值日生已排除於自動排班外（僅留給完全無法跟診人員），強制不計診且不阻擋確認
    base["duty_counts_as_clinic"] = False
    base["duty_counts_as_clinic_confirmed"] = True
    if "allow_surplus_11_proviso" in raw:
        base["allow_surplus_11_proviso"] = _require_strict_bool(
            raw["allow_surplus_11_proviso"], "counting_rules.allow_surplus_11_proviso"
        )
    return base


def is_clinic_slot_allowed(date_str: str, period: str) -> tuple[bool, str]:
    """Enforce clinic operating slot rules (Sundays & Saturday evenings fixed closed)."""
    if period not in PERIODS:
        return (False, f"無效診別：{period!r}")
    try:
        d = dt.date.fromisoformat(date_str)
    except ValueError:
        return (False, f"無效日期格式：{date_str!r}")
    if d.weekday() == 6:
        return (False, f"{date_str}（週日）為診所固定休診日，不開放門診")
    if d.weekday() == 5 and period == "EVE":
        return (False, f"{date_str}（週六晚診）為診所固定休診時段，不開放門診")
    return (True, "")


def validate_clinic_slot(date_str: str, period: str) -> None:
    ok, reason = is_clinic_slot_allowed(date_str, period)
    if not ok:
        raise ValueError(reason)


def _require_nonempty_str(val: Any, ctx: str) -> str:
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{ctx} 必須為非空白文字")
    return val.strip()


def _require_iso_date(val: Any, ctx: str) -> str:
    s = _require_nonempty_str(val, ctx)
    dt.date.fromisoformat(s)
    return s


@dataclass
class DoctorRule:
    code: str
    name: str
    color: str
    active: bool = True
    archived: bool = False
    min_staff: int = 2
    desired_staff: int = 2
    min_independent: int = 1
    designated_candidates: list[str] = field(default_factory=list)
    designated_min_count: int = 0
    preferred_assistants: list[str] = field(default_factory=list)
    default_times: dict[str, list[str]] = field(
        default_factory=lambda: {
            "AM": ["09:00", "12:00"],
            "PM": ["14:00", "17:00"],
            "EVE": ["18:00", "21:00"],
        }
    )
    weekday_times: dict[str, dict[str, list[str]]] = field(default_factory=dict)

    def get_period_times(self, date_str: Optional[str], period: str) -> tuple[str, str]:
        """Return (start_time, end_time) for this doctor on a given date and period."""
        if date_str:
            try:
                wd_key = str(dt.date.fromisoformat(date_str).weekday())
                wd_map = self.weekday_times.get(wd_key)
                if wd_map and period in wd_map and len(wd_map[period]) == 2:
                    return str(wd_map[period][0]), str(wd_map[period][1])
            except ValueError:
                pass
        times = self.default_times.get(period, list(DEFAULT_PERIOD_TIMES[period]))
        return str(times[0]), str(times[1])

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DoctorRule":
        _require_dict(data, "醫師規則")
        code = normalize_doctor_code(_require_nonempty_str(data.get("code"), "醫師代號 code"))
        name = _require_nonempty_str(data.get("name"), f"醫師 {code} 姓名")
        default_times = data.get("default_times") or {
            p: list(DEFAULT_PERIOD_TIMES[p]) for p in PERIODS
        }
        _require_dict(default_times, f"醫師 {code} default_times")
        for p_k, t_pair in default_times.items():
            if not isinstance(t_pair, (list, tuple)) or len(t_pair) != 2:
                raise ValueError(f"醫師 {code} 時段 {p_k} 時間格式錯誤")
            hhmm_to_min(str(t_pair[0]))
            hhmm_to_min(str(t_pair[1]))
        raw_wt = data.get("weekday_times") or {}
        _require_dict(raw_wt, f"醫師 {code} weekday_times")
        weekday_times = {
            str(wd): {str(p): list(t) for p, t in pmap.items()}
            for wd, pmap in raw_wt.items()
            if isinstance(pmap, dict)
        }
        return cls(
            code=code,
            name=name,
            color=str(data.get("color", "#2563EB")),
            active=_opt_strict_bool(data, "active", True, f"醫師 {code} active"),
            archived=_opt_strict_bool(data, "archived", False, f"醫師 {code} archived"),
            min_staff=int(data.get("min_staff", 2)),
            desired_staff=int(data.get("desired_staff", 2)),
            min_independent=int(data.get("min_independent", 1)),
            designated_candidates=list(data.get("designated_candidates", [])),
            designated_min_count=int(data.get("designated_min_count", 0)),
            preferred_assistants=list(data.get("preferred_assistants", [])),
            default_times={k: [str(v[0]), str(v[1])] for k, v in default_times.items()},
            weekday_times=weekday_times,
        )


@dataclass
class ClinicSession:
    id: str
    date: str
    period: str
    doctor_code: str
    start_time: str
    end_time: str
    min_staff: int = 2
    desired_staff: int = 2
    min_independent: int = 1
    designated_candidates: list[str] = field(default_factory=list)
    designated_min_count: int = 0
    preferred_assistants: list[str] = field(default_factory=list)
    extra_support: int = 0
    is_high_load: bool = False
    cancelled: bool = False
    custom_rule: bool = False
    note: str = ""
    locked_assistants: list[str] = field(default_factory=list)
    ik_shared: bool = False

    @property
    def duration_min(self) -> int:
        return duration_minutes(self.start_time, self.end_time)

    @property
    def effective_desired_staff(self) -> int:
        return max(self.min_staff, self.desired_staff) + max(0, self.extra_support)

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ClinicSession":
        _require_dict(data, "門診資料")
        raw_cid = _require_nonempty_str(data.get("id"), "門診 id")
        date_str = _require_iso_date(data.get("date"), f"門診 {raw_cid} date")
        period = _require_nonempty_str(data.get("period"), f"門診 {raw_cid} period")
        if period not in PERIODS:
            raise ValueError(f"門診 {raw_cid} 時段無效：{period!r}")
        raw_doc = _require_nonempty_str(data.get("doctor_code"), f"門診 {raw_cid} doctor_code")
        doc_code = normalize_doctor_code(raw_doc)
        cid = _migrate_clinic_id_str(raw_cid, raw_doc)
        s_t = _require_nonempty_str(data.get("start_time"), f"門診 {cid} start_time")
        e_t = _require_nonempty_str(data.get("end_time"), f"門診 {cid} end_time")
        hhmm_to_min(s_t)
        hhmm_to_min(e_t)
        is_high_load = _opt_strict_bool(data, "is_high_load", False, f"門診 {cid} is_high_load")
        cancelled = _opt_strict_bool(data, "cancelled", False, f"門診 {cid} cancelled")
        custom_rule = _opt_strict_bool(data, "custom_rule", False, f"門診 {cid} custom_rule")
        ik_shared = _opt_strict_bool(data, "ik_shared", False, f"門診 {cid} ik_shared")
        if not cancelled:
            validate_clinic_slot(date_str, period)
        return cls(
            id=cid,
            date=date_str,
            period=period,
            doctor_code=doc_code,
            start_time=s_t,
            end_time=e_t,
            min_staff=int(data.get("min_staff", 2)),
            desired_staff=int(data.get("desired_staff", 2)),
            min_independent=int(data.get("min_independent", 1)),
            designated_candidates=_dedupe_preserve_order(
                str(x).strip() for x in data.get("designated_candidates", []) if str(x).strip()
            ),
            designated_min_count=int(data.get("designated_min_count", 0)),
            preferred_assistants=_dedupe_preserve_order(
                str(x).strip() for x in data.get("preferred_assistants", []) if str(x).strip()
            ),
            extra_support=int(data.get("extra_support", 0)),
            is_high_load=is_high_load,
            cancelled=cancelled,
            custom_rule=custom_rule,
            note=str(data.get("note", "")),
            locked_assistants=_dedupe_preserve_order(
                str(x).strip() for x in data.get("locked_assistants", []) if str(x).strip()
            ),
            ik_shared=ik_shared,
        )


@dataclass
class RoleRule:
    role_type: str  # "counter" or "duty"
    label: str  # "櫃台" or "值日生"
    period: str  # "AM", "PM", "EVE"
    status: str = "unset"  # "unset" | "disabled" | "enabled"
    required_count: int = 1
    allow_concurrent_chairside: bool = False
    start_time: str = "09:00"
    end_time: str = "12:00"

    @property
    def key(self) -> str:
        return f"{self.period}_{self.role_type}"

    @property
    def duration_min(self) -> int:
        return duration_minutes(self.start_time, self.end_time)

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RoleRule":
        period = str(data["period"])
        role_type = str(data["role_type"])
        default_start, default_end = DEFAULT_PERIOD_TIMES.get(period, ("09:00", "12:00"))
        return cls(
            role_type=role_type,
            label=str(data.get("label", _LEGACY_ROLE_TYPE_LABELS.get(role_type, role_type))),
            period=period,
            status=str(data.get("status", "unset")),
            required_count=int(data.get("required_count", 1)),
            allow_concurrent_chairside=_opt_strict_bool(
                data, "allow_concurrent_chairside", False, f"職務 {role_type} allow_concurrent_chairside"
            ),
            start_time=str(data.get("start_time", default_start)),
            end_time=str(data.get("end_time", default_end)),
        )


@dataclass
class RoleSlotOverride:
    id: str  # "{date}_{period}_{role_type}"
    date: str
    period: str
    role_type: str
    required_count: Optional[int] = None
    locked_assistants: list[str] = field(default_factory=list)

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RoleSlotOverride":
        req = data.get("required_count")
        return cls(
            id=str(data["id"]),
            date=str(data["date"]),
            period=str(data["period"]),
            role_type=str(data["role_type"]),
            required_count=int(req) if req is not None else None,
            locked_assistants=list(data.get("locked_assistants", [])),
        )


def _normalize_pairing_entry(val: Any) -> str:
    """Normalize doctor-code entries in preferred_pairings (L/Dr.L -> I) while preserving assistant names."""
    s = str(val or "").strip()
    if not s:
        return ""
    upper = s.upper()
    if s in DOCTOR_CODE_ALIASES or upper in DOCTOR_CODE_ALIASES:
        return normalize_doctor_code(s)
    if upper.startswith("DR."):
        return normalize_doctor_code(s)
    if len(s) == 1 and upper in set(DOCTOR_ORDER):
        return upper
    return s


@dataclass
class Assistant:
    name: str
    active: bool = True
    qualified_doctors: list[str] = field(default_factory=lambda: list(DOCTOR_ORDER))
    is_independent: bool = True
    can_counter: bool = False
    can_duty: bool = False
    can_morning: bool = True
    can_afternoon: bool = True
    can_evening: bool = True
    weekly_target_clinics: int = 12
    daily_max_hours: float = 9.0
    weekly_max_hours: float = 40.0
    leave_locked: bool = False
    is_demo_profile: bool = True
    archived: bool = False
    scheduled_off_dates: list[str] = field(default_factory=list)  # Purple 排休 (0 credit, whole-day off)
    annual_leave_dates: list[str] = field(default_factory=list)   # Red 特休 (2 credits/day, whole-day off)
    preferred_doctors: list[str] = field(default_factory=list)
    preferred_pairings: list[str] = field(default_factory=list)
    pending_note: str = ""
    is_trainee: bool = False
    pin: str = DEFAULT_ASSISTANT_PIN

    def __post_init__(self) -> None:
        self.pin = validate_pin(self.pin, 4, f"助理 {self.name} pin")
        self.qualified_doctors = _dedupe_preserve_order(
            normalize_doctor_code(c) for c in self.qualified_doctors if str(c).strip()
        )
        self.preferred_doctors = _dedupe_preserve_order(
            normalize_doctor_code(c) for c in self.preferred_doctors if str(c).strip()
        )
        self.preferred_pairings = _dedupe_preserve_order(
            norm for norm in (_normalize_pairing_entry(p) for p in self.preferred_pairings) if norm
        )
        self.scheduled_off_dates = _dedupe_sorted_iso_dates(
            self.scheduled_off_dates, f"助理 {self.name} scheduled_off_dates"
        )
        self.annual_leave_dates = _dedupe_sorted_iso_dates(
            self.annual_leave_dates, f"助理 {self.name} annual_leave_dates"
        )

    def can_work_period(self, period: str) -> bool:
        if period == "AM":
            return bool(self.can_morning)
        if period == "PM":
            return bool(self.can_afternoon)
        if period == "EVE":
            return bool(self.can_evening)
        return True

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any], schema_version: int = 1) -> "Assistant":
        _require_dict(data, "助理資料")
        name = _require_nonempty_str(data.get("name"), "助理姓名 name")
        default_eve = (name not in DEFAULT_NO_EVENING_ASSISTANTS) if schema_version < 2 else True
        can_evening = _opt_strict_bool(data, "can_evening", default_eve, f"助理 {name} can_evening")
        quals_raw = data.get("qualified_doctors", list(DOCTOR_ORDER))
        _require_list(quals_raw, f"助理 {name} qualified_doctors")
        pref_docs_raw = data.get("preferred_doctors", [])
        _require_list(pref_docs_raw, f"助理 {name} preferred_doctors")
        pref_pairs_raw = data.get("preferred_pairings", [])
        _require_list(pref_pairs_raw, f"助理 {name} preferred_pairings")
        sched_off_raw = data.get("scheduled_off_dates", [])
        _require_list(sched_off_raw, f"助理 {name} scheduled_off_dates")
        annual_raw = data.get("annual_leave_dates", [])
        _require_list(annual_raw, f"助理 {name} annual_leave_dates")
        raw_pin = data.get("pin", DEFAULT_ASSISTANT_PIN)
        pin_val = DEFAULT_ASSISTANT_PIN if raw_pin in (None, "") else validate_pin(raw_pin, 4, f"助理 {name} pin")
        return cls(
            name=name,
            active=_opt_strict_bool(data, "active", True, f"助理 {name} active"),
            qualified_doctors=[normalize_doctor_code(c) for c in quals_raw],
            is_independent=_opt_strict_bool(data, "is_independent", True, f"助理 {name} is_independent"),
            can_counter=_opt_strict_bool(data, "can_counter", False, f"助理 {name} can_counter"),
            can_duty=_opt_strict_bool(data, "can_duty", False, f"助理 {name} can_duty"),
            can_morning=_opt_strict_bool(data, "can_morning", True, f"助理 {name} can_morning"),
            can_afternoon=_opt_strict_bool(data, "can_afternoon", True, f"助理 {name} can_afternoon"),
            can_evening=can_evening,
            weekly_target_clinics=int(data.get("weekly_target_clinics", 12)),
            daily_max_hours=float(data.get("daily_max_hours", 9.0)),
            weekly_max_hours=float(data.get("weekly_max_hours", 40.0)),
            leave_locked=_opt_strict_bool(data, "leave_locked", False, f"助理 {name} leave_locked"),
            is_demo_profile=_opt_strict_bool(data, "is_demo_profile", True, f"助理 {name} is_demo_profile"),
            archived=_opt_strict_bool(data, "archived", False, f"助理 {name} archived"),
            scheduled_off_dates=list(sched_off_raw),
            annual_leave_dates=list(annual_raw),
            preferred_doctors=[normalize_doctor_code(c) for c in pref_docs_raw],
            preferred_pairings=[
                norm for norm in (_normalize_pairing_entry(p) for p in pref_pairs_raw) if norm
            ],
            pending_note=str(data.get("pending_note", "")),
            is_trainee=_opt_strict_bool(data, "is_trainee", False, f"助理 {name} is_trainee"),
            pin=pin_val,
        )


@dataclass
class Unavailability:
    id: str
    assistant_name: str
    date: str
    scope: str = "ALL_DAY"  # "ALL_DAY" | "AM" | "PM" | "EVE" | "CUSTOM"
    start_time: str = "00:00"
    end_time: str = "23:59"
    is_test_preset: bool = False
    note: str = ""

    def overlaps_interval(self, start_time: str, end_time: str) -> bool:
        if self.scope == "ALL_DAY":
            return True
        return intervals_overlap(self.start_time, self.end_time, start_time, end_time)

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Unavailability":
        _require_dict(data, "請假紀錄")
        scope = str(data.get("scope", "ALL_DAY"))
        def_s, def_e = scope_to_time_bounds(scope)
        asst_name = _require_nonempty_str(data.get("assistant_name"), "請假助理姓名")
        date_str = _require_iso_date(data.get("date"), f"請假 {asst_name} date")
        s_t = str(data.get("start_time", def_s))
        e_t = str(data.get("end_time", def_e))
        hhmm_to_min(s_t)
        hhmm_to_min(e_t)
        return cls(
            id=str(data.get("id") or f"unavail_{uuid.uuid4().hex[:8]}"),
            assistant_name=asst_name,
            date=date_str,
            scope=scope,
            start_time=s_t,
            end_time=e_t,
            is_test_preset=_opt_strict_bool(data, "is_test_preset", False, "請假 is_test_preset"),
            note=str(data.get("note", "")),
        )


def _migrate_result_dict(
    res_raw: dict[str, Any],
    source_name: str,
    clinic_id_remap: dict[str, str],
    legacy_counter_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Migrate a serialized ScheduleResult dict: L->I and archive/strip counter entries."""
    res = copy.deepcopy(res_raw)

    def _remap_tid(tid: str) -> str:
        s = str(tid or "")
        if s in clinic_id_remap:
            return clinic_id_remap[s]
        return _migrate_clinic_id_str(s)

    def _replace_dr_l_text(txt: Any) -> str:
        s = str(txt or "")
        s = re.sub(r"\b(?:Dr|DR)\.\s*L\b", "Dr.I", s)
        s = re.sub(r"(?<![A-Za-z0-9_.])L(?=\s*林依靜)", "Dr.I", s)
        return s

    if isinstance(res.get("clinic_assignments"), dict):
        migrated_ca: dict[str, list[str]] = {}
        for cid, names in res["clinic_assignments"].items():
            new_cid = _remap_tid(str(cid))
            existing = migrated_ca.get(new_cid, [])
            for n in (names or []):
                ns = str(n)
                if ns not in existing:
                    existing.append(ns)
            migrated_ca[new_cid] = existing
        res["clinic_assignments"] = migrated_ca

    if isinstance(res.get("role_assignments"), dict):
        kept_ra: dict[str, list[str]] = {}
        for sid, names in res["role_assignments"].items():
            sid_s = str(sid)
            if _is_counter_slot_or_role(sid_s):
                legacy_counter_records.append(
                    {
                        "kind": "role_assignment",
                        "source": source_name,
                        "slot_id": sid_s,
                        "assistants": list(names or []),
                    }
                )
            else:
                kept_ra[sid_s] = list(names or [])
        res["role_assignments"] = kept_ra

    if isinstance(res.get("gaps"), list):
        kept_gaps: list[Any] = []
        for g in res["gaps"]:
            if not isinstance(g, dict):
                kept_gaps.append(g)
                continue
            tid = str(g.get("task_id", ""))
            if _is_counter_slot_or_role(tid, g):
                legacy_counter_records.append(
                    {"kind": "result_gap", "source": source_name, "data": copy.deepcopy(g)}
                )
                continue
            g["task_id"] = _remap_tid(tid)
            if "doctor_code" in g and g["doctor_code"]:
                g["doctor_code"] = normalize_doctor_code(str(g["doctor_code"]))
            if "target_label" in g:
                g["target_label"] = _replace_dr_l_text(g["target_label"])
            if "summary" in g:
                g["summary"] = _replace_dr_l_text(g["summary"])
            kept_gaps.append(g)
        res["gaps"] = kept_gaps

    if isinstance(res.get("conflicts"), list):
        kept_conflicts: list[Any] = []
        for cf in res["conflicts"]:
            if not isinstance(cf, dict):
                kept_conflicts.append(cf)
                continue
            tid = str(cf.get("task_id", ""))
            if _is_counter_slot_or_role(tid, cf):
                legacy_counter_records.append(
                    {"kind": "result_conflict", "source": source_name, "data": copy.deepcopy(cf)}
                )
                continue
            cf["task_id"] = _remap_tid(tid)
            if "target_label" in cf:
                cf["target_label"] = _replace_dr_l_text(cf["target_label"])
            kept_conflicts.append(cf)
        res["conflicts"] = kept_conflicts

    if isinstance(res.get("diff"), dict) and isinstance(res["diff"].get("entries"), list):
        kept_entries: list[Any] = []
        for ent in res["diff"]["entries"]:
            if not isinstance(ent, dict):
                kept_entries.append(ent)
                continue
            tid = str(ent.get("task_id", ""))
            if _is_counter_slot_or_role(tid, ent):
                legacy_counter_records.append(
                    {"kind": "result_diff", "source": source_name, "data": copy.deepcopy(ent)}
                )
                continue
            ent["task_id"] = _remap_tid(tid)
            if "target_label" in ent:
                ent["target_label"] = _replace_dr_l_text(ent["target_label"])
            kept_entries.append(ent)
        res["diff"]["entries"] = kept_entries

    if isinstance(res.get("assistant_stats"), dict):
        for asst_name, st_val in res["assistant_stats"].items():
            if isinstance(st_val, dict):
                for map_key in ("doctor_counts", "by_doctor"):
                    dmap = st_val.get(map_key)
                    if isinstance(dmap, dict) and "L" in dmap:
                        l_cnt = dmap.pop("L")
                        if isinstance(l_cnt, (int, float)) and isinstance(dmap.get("I", 0), (int, float)):
                            dmap["I"] = dmap.get("I", 0) + l_cnt
                        else:
                            dmap.setdefault("I", l_cnt)
                if isinstance(st_val.get("shifts"), list):
                    kept_shifts: list[Any] = []
                    for sh in st_val["shifts"]:
                        if not isinstance(sh, dict):
                            kept_shifts.append(sh)
                            continue
                        sh_tid = str(sh.get("task_id", ""))
                        is_ctr = (
                            _is_counter_slot_or_role(sh_tid, sh)
                            or str(sh.get("task_type", "")).strip() == "counter"
                        )
                        if is_ctr:
                            legacy_counter_records.append(
                                {
                                    "kind": "assistant_shift",
                                    "source": source_name,
                                    "assistant_name": str(asst_name),
                                    "data": copy.deepcopy(sh),
                                }
                            )
                            continue
                        if sh_tid:
                            sh["task_id"] = _remap_tid(sh_tid)
                        if "target_label" in sh:
                            sh["target_label"] = _replace_dr_l_text(sh["target_label"])
                        if "handoff_note" in sh and sh["handoff_note"]:
                            sh["handoff_note"] = _replace_dr_l_text(sh["handoff_note"])
                        kept_shifts.append(sh)
                    st_val["shifts"] = kept_shifts

    return res


def _dedupe_legacy_counter_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        sig = json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if sig not in seen:
            seen.add(sig)
            out.append(rec)
    return out


def _normalize_imported_duty_slots(raw: Any) -> dict[str, dict[str, Any]]:
    """Normalize imported cross-month duty slots (active duty only, never counter)."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for sid, item in raw.items():
        sid_s = str(sid or "").strip()
        if not sid_s or _is_counter_slot_or_role(sid_s, item) or not isinstance(item, dict):
            continue
        date_str = str(item.get("date", "")).strip()
        period = str(item.get("period", "")).strip()
        if not date_str or period not in PERIODS:
            parts = sid_s.split("_")
            if len(parts) >= 3 and parts[1] in PERIODS:
                date_str = date_str or parts[0]
                period = period or parts[1]
        if not date_str or period not in PERIODS:
            continue
        dt.date.fromisoformat(date_str)
        def_s, def_e = DEFAULT_PERIOD_TIMES.get(period, ("09:00", "12:00"))
        s_t = str(item.get("start_time") or def_s).strip()
        e_t = str(item.get("end_time") or def_e).strip()
        hhmm_to_min(s_t)
        hhmm_to_min(e_t)
        assts = _dedupe_preserve_order(
            str(n).strip() for n in (item.get("assistants") or []) if str(n).strip()
        )
        out[sid_s] = {
            "id": sid_s,
            "date": date_str,
            "period": period,
            "role_type": "duty",
            "start_time": s_t,
            "end_time": e_t,
            "assistants": assts,
        }
    return {k: out[k] for k in sorted(out)}


@dataclass
class AppState:
    year: int = YEAR
    month: int = MONTH
    is_demo_data: bool = True
    is_trial_demo_data: bool = True
    pending_dates: list[str] = field(default_factory=list)
    doctor_rules: dict[str, DoctorRule] = field(default_factory=dict)
    clinics: list[ClinicSession] = field(default_factory=list)
    role_rules: dict[str, RoleRule] = field(default_factory=dict)
    role_locks: dict[str, list[str]] = field(default_factory=dict)
    role_overrides: dict[str, RoleSlotOverride] = field(default_factory=dict)
    assistants: dict[str, Assistant] = field(default_factory=dict)
    unavailabilities: list[Unavailability] = field(default_factory=list)
    last_result: Optional[dict[str, Any]] = None
    prev_result: Optional[dict[str, Any]] = None
    cycle_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    finalized: bool = False
    finalized_at: str = ""
    carryover_balance: dict[str, float] = field(default_factory=dict)
    carryover_source_ym: str = ""
    carryover_source_fp: str = ""
    holiday_dates: dict[str, str] = field(default_factory=dict)
    national_holidays: list[str] = field(default_factory=list)
    confirmed_closed_dates: list[str] = field(default_factory=list)
    weekly_off_locks: dict[str, bool] = field(default_factory=dict)
    assistant_cycle_locks: dict[str, list[int]] = field(default_factory=dict)
    counting_rules: dict[str, Any] = field(default_factory=default_counting_rules)
    legacy_counter_records: list[dict[str, Any]] = field(default_factory=list)
    imported_duty_slots: dict[str, dict[str, Any]] = field(default_factory=dict)
    snapshots: list[dict[str, Any]] = field(default_factory=list)
    holiday_weekly_clinic_cap: int = HARD_HOLIDAY_WEEKLY_CLINIC_CAP
    holidays_confirmed: bool = True
    schema_version: int = SCHEMA_VERSION
    approved_overtime_exceptions: dict[str, dict[str, Any]] = field(default_factory=dict)
    weekly_no_off_overrides: dict[str, list[str]] = field(default_factory=dict)
    leader_pin: str = DEFAULT_LEADER_PIN

    def __post_init__(self) -> None:
        self.leader_pin = validate_pin(self.leader_pin, 8, "老闆密碼 leader_pin")
        self.counting_rules = _normalize_counting_rules(self.counting_rules)
        self.confirmed_closed_dates = _dedupe_sorted_iso_dates(
            self.confirmed_closed_dates, "confirmed_closed_dates"
        )
        closed_set = set(self.confirmed_closed_dates)
        self.pending_dates = [
            d for d in _dedupe_sorted_iso_dates(self.pending_dates, "pending_dates")
            if d not in closed_set
        ]
        # Sync national_holidays <-> holiday_dates
        merged_dates = sorted(
            {_require_iso_date(str(d), "holiday_dates") for d in self.holiday_dates.keys()}
            | {_require_iso_date(str(d), "national_holidays") for d in self.national_holidays}
        )
        synced_map: dict[str, str] = {}
        for d in merged_dates:
            lbl = self.holiday_dates.get(d)
            if lbl is None or not str(lbl).strip():
                lbl = TAIWAN_NATIONAL_HOLIDAYS.get(d, "國定假日")
            synced_map[d] = str(lbl)
        self.holiday_dates = synced_map
        self.national_holidays = list(merged_dates)
        # Normalize weekly_off_locks keys to canonical Sunday ISO dates
        norm_locks: dict[str, bool] = {}
        for k, v in (self.weekly_off_locks or {}).items():
            wk = week_key_for_date(str(k))
            norm_locks[wk] = bool(v)
        self.weekly_off_locks = norm_locks
        # Normalize assistant_cycle_locks keys -> sorted unique positive cycle indices
        norm_cyc_locks: dict[str, list[int]] = {}
        for a_name, cycs in (self.assistant_cycle_locks or {}).items():
            nm = str(a_name or "").strip()
            if not nm:
                continue
            vals = sorted({int(c) for c in (cycs or []) if int(c) >= 1})
            if vals:
                norm_cyc_locks[nm] = vals
        self.assistant_cycle_locks = norm_cyc_locks
        # Normalize weekly_no_off_overrides -> sorted unique canonical Sunday ISO week keys per assistant
        norm_no_off: dict[str, list[str]] = {}
        for a_name, wks in (self.weekly_no_off_overrides or {}).items():
            nm = str(a_name or "").strip()
            if not nm:
                continue
            vals = sorted({week_key_for_date(str(w)) for w in (wks or []) if str(w).strip()})
            if vals:
                norm_no_off[nm] = vals
        self.weekly_no_off_overrides = norm_no_off
        # Normalize imported_duty_slots (active duty only, never counter)
        self.imported_duty_slots = _normalize_imported_duty_slots(self.imported_duty_slots)

    def get_clinic(self, clinic_id: str) -> Optional[ClinicSession]:
        for c in self.clinics:
            if c.id == clinic_id:
                return c
        return None

    def holiday_real_weeks(
        self,
        adjacent_states: Optional[list["AppState"]] = None,
    ) -> dict[str, list[str]]:
        """Return real week Monday ISO -> ['M/D holiday', ...] across complete Mon-Sun weeks (cross-month aware)."""
        adj_by_ym: dict[tuple[int, int], AppState] = {}
        for adj in (adjacent_states or []):
            adj_by_ym[(adj.year, adj.month)] = adj

        by_real_week: dict[str, list[str]] = {}
        for ws in month_real_weeks(self.year, self.month):
            items: list[str] = []
            for d_str in real_week_dates(ws):
                d_obj = dt.date.fromisoformat(d_str)
                ym = (d_obj.year, d_obj.month)
                hol_lbl: Optional[str] = None
                if ym == (self.year, self.month):
                    hol_lbl = self.holiday_dates.get(d_str)
                elif ym in adj_by_ym:
                    hol_lbl = adj_by_ym[ym].holiday_dates.get(d_str)
                elif d_str in self.holiday_dates:
                    hol_lbl = self.holiday_dates[d_str]
                elif is_holiday_calendar_supported(d_obj.year):
                    hol_lbl = TAIWAN_NATIONAL_HOLIDAYS.get(d_str)
                if hol_lbl is not None:
                    items.append(f"{d_obj.month}/{d_obj.day} {str(hol_lbl or '國定假日').strip()}")
            if items:
                by_real_week[ws] = items
        return by_real_week

    def holiday_weeks(
        self,
        adjacent_states: Optional[list["AppState"]] = None,
    ) -> dict[int, list[str]]:
        """Return 1-based month week index -> ['M/D 假日名稱', ...] including cross-month boundary holidays."""
        by_rw = self.holiday_real_weeks(adjacent_states=adjacent_states)
        by_week: dict[int, list[str]] = {}
        for w_idx in month_week_indices(self.year, self.month):
            ws = real_week_start_for_month_week(self.year, self.month, w_idx)
            if ws in by_rw:
                by_week[w_idx] = list(by_rw[ws])
        return by_week

    def effective_daily_max_hours(self, assistant: Assistant) -> float:
        """Enforce global hard daily ceiling (9.0h) and assistant personal lower ceiling."""
        return min(HARD_DAILY_MAX_HOURS, max(0.0, float(assistant.daily_max_hours)))

    def effective_weekly_max_hours(self, assistant: Assistant) -> float:
        """Enforce global hard weekly ceiling (40.0h) and assistant personal lower ceiling."""
        return min(HARD_WEEKLY_MAX_HOURS, max(0.0, float(assistant.weekly_max_hours)))

    def real_week_clinic_cap(
        self,
        assistant: Assistant,
        week_start_str: str,
        adjacent_states: Optional[list["AppState"]] = None,
    ) -> int:
        """Hard weekly clinic cap for Mon-Sun week `week_start_str`: <= 12 (or <= 10 if holiday week)."""
        base_cap = min(HARD_WEEKLY_CLINIC_CAP, max(0, int(assistant.weekly_target_clinics)))
        if week_start_str in self.holiday_real_weeks(adjacent_states=adjacent_states):
            cfg_hol = max(0, int(self.holiday_weekly_clinic_cap))
            return min(base_cap, HARD_HOLIDAY_WEEKLY_CLINIC_CAP, cfg_hol)
        return base_cap

    def week_clinic_cap(
        self,
        assistant: Assistant,
        week_idx: int,
        adjacent_states: Optional[list["AppState"]] = None,
    ) -> int:
        """Return hard weekly clinic cap for 1-based month week index `week_idx`."""
        ws = real_week_start_for_month_week(self.year, self.month, week_idx)
        return self.real_week_clinic_cap(assistant, ws, adjacent_states=adjacent_states)

    def visible_assistants(self) -> list[Assistant]:
        return [a for a in self.assistants.values() if not a.archived]

    def active_assistants(self) -> list[Assistant]:
        return [a for a in self.assistants.values() if a.active and not a.archived]

    def all_doctor_codes(self) -> list[str]:
        return list(self.doctor_rules.keys())

    def visible_doctor_codes(self) -> list[str]:
        return [code for code, r in self.doctor_rules.items() if not r.archived]

    def active_doctor_codes(self) -> list[str]:
        return [code for code, r in self.doctor_rules.items() if r.active and not r.archived]

    def active_clinics(self, include_disallowed: bool = False) -> list[ClinicSession]:
        return [
            c
            for c in self.clinics
            if not c.cancelled
            and (include_disallowed or is_clinic_slot_allowed(c.date, c.period)[0])
            and (
                c.doctor_code not in self.doctor_rules
                or (self.doctor_rules[c.doctor_code].active and not self.doctor_rules[c.doctor_code].archived)
            )
        ]

    def get_role_locks(self, slot_id: str) -> list[str]:
        locks = list(self.role_locks.get(slot_id, []))
        override = self.role_overrides.get(slot_id)
        if override:
            for name in override.locked_assistants:
                if name not in locks:
                    locks.append(name)
        return locks

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        sync_national_holidays(self)
        return {
            "schema_version": int(self.schema_version),
            "year": self.year,
            "month": self.month,
            "is_demo_data": self.is_demo_data,
            "is_trial_demo_data": bool(self.is_trial_demo_data),
            "pending_dates": list(self.pending_dates),
            "confirmed_closed_dates": list(self.confirmed_closed_dates),
            "doctor_rules": {k: v.to_dict() for k, v in self.doctor_rules.items()},
            "clinics": [c.to_dict() for c in self.clinics],
            "role_rules": {
                k: v.to_dict()
                for k, v in self.role_rules.items()
                if not _is_counter_slot_or_role(k, v.to_dict())
            },
            "role_locks": {
                k: list(v)
                for k, v in self.role_locks.items()
                if not _is_counter_slot_or_role(k)
            },
            "role_overrides": {
                k: v.to_dict()
                for k, v in self.role_overrides.items()
                if not _is_counter_slot_or_role(k, v.to_dict())
            },
            "assistants": {k: v.to_dict() for k, v in self.assistants.items()},
            "unavailabilities": [u.to_dict() for u in self.unavailabilities],
            "weekly_off_locks": {str(k): bool(v) for k, v in sorted(self.weekly_off_locks.items())},
            "assistant_cycle_locks": {
                str(k): sorted({int(c) for c in v if int(c) >= 1})
                for k, v in sorted(self.assistant_cycle_locks.items())
                if v
            },
            "counting_rules": _normalize_counting_rules(self.counting_rules),
            "legacy_counter_records": copy.deepcopy(self.legacy_counter_records) if copy_nested else self.legacy_counter_records,
            "imported_duty_slots": copy.deepcopy(self.imported_duty_slots) if copy_nested else self.imported_duty_slots,
            "snapshots": copy.deepcopy(self.snapshots) if copy_nested else self.snapshots,
            "last_result": copy.deepcopy(self.last_result) if copy_nested else self.last_result,
            "prev_result": copy.deepcopy(self.prev_result) if copy_nested else self.prev_result,
            "cycle_results": copy.deepcopy(self.cycle_results) if copy_nested else self.cycle_results,
            "finalized": self.finalized,
            "finalized_at": self.finalized_at,
            "carryover_balance": {str(k): float(v) for k, v in self.carryover_balance.items()},
            "carryover_source_ym": self.carryover_source_ym,
            "carryover_source_fp": self.carryover_source_fp,
            "holiday_dates": {str(k): str(v) for k, v in sorted(self.holiday_dates.items())},
            "national_holidays": list(self.national_holidays),
            "holiday_weekly_clinic_cap": int(self.holiday_weekly_clinic_cap),
            "holidays_confirmed": bool(self.holidays_confirmed),
            "approved_overtime_exceptions": (
                copy.deepcopy(self.approved_overtime_exceptions)
                if copy_nested
                else self.approved_overtime_exceptions
            ),
            "weekly_no_off_overrides": {k: list(v) for k, v in self.weekly_no_off_overrides.items() if v},
            "leader_pin": self.leader_pin,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppState":
        _require_dict(data, "排班狀態檔")
        required_keys = {"year", "month", "doctor_rules", "clinics", "assistants"}
        missing = sorted(k for k in required_keys if k not in data)
        if missing:
            raise ValueError(f"缺少必要排班欄位：{', '.join(missing)}")

        year_val = _require_strict_int(data["year"], "year")
        month_val = _require_strict_int(data["month"], "month")
        if not (2000 <= year_val <= 2100):
            raise ValueError(f"year 超出有效範圍：{year_val}")
        if not (1 <= month_val <= 12):
            raise ValueError(f"month 超出有效範圍：{month_val}")

        schema_raw = data.get("schema_version", 1)
        schema_ver = _require_strict_int(schema_raw, "schema_version")
        if schema_ver not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError(
                f"不支援的排班檔版本 schema_version={schema_ver}（僅支援 {sorted(SUPPORTED_SCHEMA_VERSIONS)}），已保留原檔不覆寫。"
            )

        # 1. Doctor rules (with L -> I migration & paper-sheet color upgrade for schema < 3)
        raw_docs = _require_dict(data["doctor_rules"], "doctor_rules")
        doctor_rules: dict[str, DoctorRule] = {}
        for k, v in raw_docs.items():
            key_norm = normalize_doctor_code(_require_nonempty_str(k, "doctor_rules key"))
            rule = DoctorRule.from_dict(v)
            if rule.code != key_norm:
                raise ValueError(f"doctor_rules key {k!r} 與代號 {rule.code!r} 不一致")
            if schema_ver < 3 and rule.code in DOCTOR_PALETTE:
                if rule.color.strip().upper() in _LEGACY_DEFAULT_DOCTOR_COLORS:
                    rule.color = DOCTOR_PALETTE[rule.code]["solid"]
            if key_norm in doctor_rules:
                # Merge duplicate identity (e.g. both L and I existed in raw data)
                prev_rule = doctor_rules[key_norm]
                prev_rule.active = prev_rule.active or rule.active
                prev_rule.archived = prev_rule.archived and rule.archived
                prev_rule.designated_candidates = _dedupe_preserve_order(
                    prev_rule.designated_candidates + rule.designated_candidates
                )
                prev_rule.preferred_assistants = _dedupe_preserve_order(
                    prev_rule.preferred_assistants + rule.preferred_assistants
                )
            else:
                doctor_rules[key_norm] = rule

        # Reorder doctor_rules so canonical DOCTOR_ORDER stays ["K", "C", "N", "I", "P", "X", ...]
        doc_rank = {code: idx for idx, code in enumerate(DOCTOR_ORDER)}
        doctor_rules = {
            k: doctor_rules[k]
            for k in sorted(doctor_rules.keys(), key=lambda c: (doc_rank.get(c, 999), c))
        }

        # 2. Clinics (with L -> I doctor_code & clinic id migration)
        raw_clinics = _require_list(data["clinics"], "clinics")
        clinic_id_remap: dict[str, str] = {}
        clinics_by_id: dict[str, ClinicSession] = {}
        clinics: list[ClinicSession] = []
        for raw_c in raw_clinics:
            old_id = str(raw_c.get("id", "")).strip() if isinstance(raw_c, dict) else ""
            c_obj = ClinicSession.from_dict(raw_c)
            if old_id:
                clinic_id_remap[old_id] = c_obj.id
            if c_obj.id in clinics_by_id:
                existing_c = clinics_by_id[c_obj.id]
                existing_c.locked_assistants = _dedupe_preserve_order(
                    existing_c.locked_assistants + c_obj.locked_assistants
                )
                existing_c.preferred_assistants = _dedupe_preserve_order(
                    existing_c.preferred_assistants + c_obj.preferred_assistants
                )
                existing_c.designated_candidates = _dedupe_preserve_order(
                    existing_c.designated_candidates + c_obj.designated_candidates
                )
            else:
                clinics_by_id[c_obj.id] = c_obj
                clinics.append(c_obj)

        # 3. Legacy counter archive initialization
        legacy_raw = data.get("legacy_counter_records", [])
        _require_list(legacy_raw, "legacy_counter_records")
        legacy_counter_records: list[dict[str, Any]] = [
            copy.deepcopy(r) for r in legacy_raw if isinstance(r, dict)
        ]

        # 4. Role rules, locks, overrides (archive & strip counter items)
        raw_roles = data.get("role_rules", {})
        _require_dict(raw_roles, "role_rules")
        role_rules: dict[str, RoleRule] = {}
        for k, v in raw_roles.items():
            k_str = str(k)
            if _is_counter_slot_or_role(k_str, v):
                legacy_counter_records.append(
                    {"kind": "role_rule", "key": k_str, "data": copy.deepcopy(v)}
                )
            else:
                role_rules[k_str] = RoleRule.from_dict(v)
        for k, default_rule in _default_role_rules().items():
            role_rules.setdefault(k, default_rule)

        raw_locks = data.get("role_locks", {})
        _require_dict(raw_locks, "role_locks")
        role_locks: dict[str, list[str]] = {}
        for k, v in raw_locks.items():
            k_str = str(k)
            val_list = list(_require_list(v, f"role_locks[{k}]"))
            if _is_counter_slot_or_role(k_str):
                if val_list:
                    legacy_counter_records.append(
                        {"kind": "role_lock", "key": k_str, "assistants": val_list}
                    )
            else:
                if val_list:
                    m_rl = re.match(r"^(\d{4}-\d{2}-\d{2})_(AM|PM|EVE)_[A-Za-z0-9_]+$", k_str)
                    if m_rl:
                        dt.date.fromisoformat(m_rl.group(1))
                role_locks[k_str] = val_list

        raw_overrides = data.get("role_overrides", {})
        _require_dict(raw_overrides, "role_overrides")
        role_overrides: dict[str, RoleSlotOverride] = {}
        for k, v in raw_overrides.items():
            k_str = str(k)
            if _is_counter_slot_or_role(k_str, v):
                legacy_counter_records.append(
                    {"kind": "role_override", "key": k_str, "data": copy.deepcopy(v)}
                )
            else:
                ov_obj = RoleSlotOverride.from_dict(v)
                role_overrides[k_str] = ov_obj

        # Support migrating optional top-level legacy "locks" / "overrides" maps if present
        if isinstance(data.get("locks"), dict):
            for lk, lv in data["locks"].items():
                lk_str = str(lk)
                if _is_counter_slot_or_role(lk_str):
                    if lv:
                        legacy_counter_records.append(
                            {"kind": "legacy_lock", "key": lk_str, "data": copy.deepcopy(lv)}
                        )
                else:
                    remapped_cid = clinic_id_remap.get(lk_str, _migrate_clinic_id_str(lk_str))
                    if remapped_cid in clinics_by_id and isinstance(lv, list):
                        clinics_by_id[remapped_cid].locked_assistants = _dedupe_preserve_order(
                            clinics_by_id[remapped_cid].locked_assistants + [str(x) for x in lv]
                        )

        if isinstance(data.get("overrides"), dict):
            for ok, ov in data["overrides"].items():
                ok_str = str(ok)
                if _is_counter_slot_or_role(ok_str, ov):
                    legacy_counter_records.append(
                        {"kind": "legacy_override", "key": ok_str, "data": copy.deepcopy(ov)}
                    )

        # 5. Assistants (normalizes L->I in qualified_doctors / preferred_doctors and dedupes leaves)
        raw_assts = _require_dict(data["assistants"], "assistants")
        assistants: dict[str, Assistant] = {}
        for k, v in raw_assts.items():
            key_name = _require_nonempty_str(k, "assistants key")
            asst = Assistant.from_dict(v, schema_version=schema_ver)
            if asst.name != key_name:
                raise ValueError(f"assistants key {key_name!r} 與姓名 {asst.name!r} 不一致")
            assistants[key_name] = asst

        raw_unavails = data.get("unavailabilities", [])
        _require_list(raw_unavails, "unavailabilities")
        unavailabilities = [Unavailability.from_dict(u) for u in raw_unavails]

        pending_raw = data.get("pending_dates", [])
        _require_list(pending_raw, "pending_dates")

        confirmed_closed_raw = data.get("confirmed_closed_dates", [])
        _require_list(confirmed_closed_raw, "confirmed_closed_dates")

        last_res = data.get("last_result")
        if last_res is not None:
            _require_dict(last_res, "last_result")
            last_res = _migrate_result_dict(last_res, "last_result", clinic_id_remap, legacy_counter_records)
        prev_res = data.get("prev_result")
        if prev_res is not None:
            _require_dict(prev_res, "prev_result")
            prev_res = _migrate_result_dict(prev_res, "prev_result", clinic_id_remap, legacy_counter_records)

        raw_cycle_results = data.get("cycle_results", {})
        _require_dict(raw_cycle_results, "cycle_results")
        cycle_results = {
            key: _migrate_result_dict(
                item, f"cycle_results[{key}]", clinic_id_remap, legacy_counter_records
            )
            for key, item in raw_cycle_results.items()
        }

        raw_snapshots = data.get("snapshots", [])
        _require_list(raw_snapshots, "snapshots")
        snapshots: list[dict[str, Any]] = []
        for idx, snap in enumerate(raw_snapshots):
            if isinstance(snap, dict):
                snapshots.append(
                    _migrate_result_dict(snap, f"snapshot[{idx}]", clinic_id_remap, legacy_counter_records)
                )

        if "finalized" in data and data["finalized"] is not None and not isinstance(data["finalized"], bool):
            raise ValueError("finalized 必須為布林值")

        carry_raw = data.get("carryover_balance", {})
        _require_dict(carry_raw, "carryover_balance")

        # 6. Holidays (keep holiday_dates & national_holidays synced)
        nat_hol_raw = data.get("national_holidays")
        if nat_hol_raw is not None:
            _require_list(nat_hol_raw, "national_holidays")
            nat_holidays_in = [_require_iso_date(d, "national_holidays") for d in nat_hol_raw]
        else:
            nat_holidays_in = []

        if "holiday_dates" in data and data["holiday_dates"] is not None:
            _require_dict(data["holiday_dates"], "holiday_dates")
            holiday_dates = {
                _require_iso_date(str(k), "holiday_dates key"): str(v)
                for k, v in data["holiday_dates"].items()
            }
            holidays_confirmed = _opt_strict_bool(data, "holidays_confirmed", True, "holidays_confirmed")
        elif nat_hol_raw is not None:
            holiday_dates = {
                d: TAIWAN_NATIONAL_HOLIDAYS.get(d, "國定假日")
                for d in nat_holidays_in
            }
            holidays_confirmed = _opt_strict_bool(data, "holidays_confirmed", True, "holidays_confirmed")
        else:
            holiday_dates = default_holidays_for_month(year_val, month_val)
            holidays_confirmed = _opt_strict_bool(
                data,
                "holidays_confirmed",
                is_holiday_calendar_supported(year_val),
                "holidays_confirmed",
            )

        raw_weekly_locks = data.get("weekly_off_locks", {})
        _require_dict(raw_weekly_locks, "weekly_off_locks")
        weekly_off_locks = {
            week_key_for_date(str(wk)): bool(val)
            for wk, val in raw_weekly_locks.items()
        }

        raw_cyc_locks = data.get("assistant_cycle_locks", {})
        _require_dict(raw_cyc_locks, "assistant_cycle_locks")
        assistant_cycle_locks: dict[str, list[int]] = {}
        for a_k, cyc_list in raw_cyc_locks.items():
            a_nm = str(a_k or "").strip()
            if not a_nm:
                continue
            vals = sorted({int(c) for c in _require_list(cyc_list, f"assistant_cycle_locks[{a_k}]") if int(c) >= 1})
            if vals:
                assistant_cycle_locks[a_nm] = vals

        exc_raw = data.get("approved_overtime_exceptions") or {}
        _require_dict(exc_raw, "approved_overtime_exceptions")
        migrated_exc: dict[str, dict[str, Any]] = {}
        for ek, ev in exc_raw.items():
            new_ek = clinic_id_remap.get(str(ek), _migrate_clinic_id_str(str(ek)))
            migrated_exc[new_ek] = copy.deepcopy(ev) if isinstance(ev, dict) else {"value": ev}

        no_off_raw = data.get("weekly_no_off_overrides") or {}
        _require_dict(no_off_raw, "weekly_no_off_overrides")
        weekly_no_off_overrides: dict[str, list[str]] = {}
        for a_nm, wk_list in no_off_raw.items():
            nm = str(a_nm or "").strip()
            if not nm:
                continue
            _require_list(wk_list or [], f"weekly_no_off_overrides[{nm}]")
            vals = sorted({week_key_for_date(str(w)) for w in (wk_list or []) if str(w).strip()})
            if vals:
                weekly_no_off_overrides[nm] = vals

        raw_imported_duty = data.get("imported_duty_slots", {})
        _require_dict(raw_imported_duty, "imported_duty_slots")
        for dk, dv in raw_imported_duty.items():
            if _is_counter_slot_or_role(str(dk), dv):
                legacy_counter_records.append(
                    {"kind": "imported_role_slot", "key": str(dk), "data": copy.deepcopy(dv)}
                )
        imported_duty_slots = _normalize_imported_duty_slots(raw_imported_duty)

        is_demo = _opt_strict_bool(data, "is_demo_data", True, "is_demo_data")
        is_trial_demo = _opt_strict_bool(data, "is_trial_demo_data", is_demo, "is_trial_demo_data")
        counting_rules = _normalize_counting_rules(data.get("counting_rules"))
        legacy_counter_records = _dedupe_legacy_counter_records(legacy_counter_records)

        # 7. Schema < 4 upgrade: Dr.K fixed 4 (designated_min_count >= 2 & 4-person list), Dr.C/N 2~3, pending roster notes
        if schema_ver < 4:
            k_cands = ["Emily", "Zoey", "Anny", "Ruby"]
            if "K" in doctor_rules:
                rk = doctor_rules["K"]
                rk.min_staff = 4
                rk.desired_staff = 4
                rk.designated_min_count = max(2, int(rk.designated_min_count or 0))
                rk.designated_candidates = list(k_cands)
                rk.preferred_assistants = list(k_cands)
            for code_cn, def_prefs in (("C", ["Aria", "Mia"]), ("N", ["Oreo", "Nora"])):
                if code_cn in doctor_rules:
                    rcn = doctor_rules[code_cn]
                    if rcn.min_staff <= 2 and rcn.desired_staff < 3:
                        rcn.desired_staff = 3
                    if not rcn.preferred_assistants:
                        rcn.preferred_assistants = list(def_prefs)

            for c_obj in clinics:
                if c_obj.doctor_code == "K":
                    c_obj.min_staff = 4
                    c_obj.desired_staff = 4
                    c_obj.designated_min_count = max(2, int(c_obj.designated_min_count or 0))
                    c_obj.designated_candidates = list(k_cands)
                    c_obj.preferred_assistants = list(k_cands)
                elif c_obj.doctor_code in ("C", "N"):
                    if not c_obj.custom_rule and c_obj.min_staff <= 2 and c_obj.desired_staff < 3:
                        c_obj.desired_staff = 3

            for a_name, a_obj in assistants.items():
                if a_obj.is_demo_profile:
                    if a_name == "Linda":
                        a_obj.active = False
                        a_obj.is_trainee = True
                        if (
                            not a_obj.pending_note.strip()
                            or a_obj.pending_note == "待確認備註：註記為值日生（由既有值日生角色設定處理）"
                        ):
                            a_obj.pending_note = DEFAULT_PENDING_ROSTER_NOTES["Linda"]
                    elif not a_obj.pending_note.strip() and a_name in DEFAULT_PENDING_ROSTER_NOTES:
                        a_obj.pending_note = DEFAULT_PENDING_ROSTER_NOTES[a_name]

        return cls(
            year=year_val,
            month=month_val,
            is_demo_data=is_demo,
            is_trial_demo_data=is_trial_demo,
            pending_dates=[str(d) for d in pending_raw],
            confirmed_closed_dates=[str(d) for d in confirmed_closed_raw],
            doctor_rules=doctor_rules,
            clinics=clinics,
            role_rules=role_rules,
            role_locks=role_locks,
            role_overrides=role_overrides,
            assistants=assistants,
            unavailabilities=unavailabilities,
            weekly_off_locks=weekly_off_locks,
            assistant_cycle_locks=assistant_cycle_locks,
            counting_rules=counting_rules,
            legacy_counter_records=legacy_counter_records,
            imported_duty_slots=imported_duty_slots,
            snapshots=snapshots,
            last_result=last_res,
            prev_result=prev_res,
            cycle_results=cycle_results,
            finalized=bool(data.get("finalized") or False),
            finalized_at=str(data.get("finalized_at", "")),
            carryover_balance={str(k): float(v) for k, v in carry_raw.items()},
            carryover_source_ym=str(data.get("carryover_source_ym", "")),
            carryover_source_fp=str(data.get("carryover_source_fp", "")),
            holiday_dates=holiday_dates,
            national_holidays=nat_holidays_in,
            holiday_weekly_clinic_cap=int(data.get("holiday_weekly_clinic_cap", HARD_HOLIDAY_WEEKLY_CLINIC_CAP)),
            holidays_confirmed=holidays_confirmed,
            schema_version=SCHEMA_VERSION,
            approved_overtime_exceptions=migrated_exc,
            weekly_no_off_overrides=weekly_no_off_overrides,
            leader_pin=_migrate_loaded_leader_pin(data.get("leader_pin", DEFAULT_LEADER_PIN)),
        )


# ---------------------------------------------------------------------------
# Seed Data Factory
# ---------------------------------------------------------------------------

def _default_doctor_rules() -> dict[str, DoctorRule]:
    std_times = lambda: {
        "AM": ["09:00", "12:00"],
        "PM": ["14:00", "17:00"],
        "EVE": ["18:00", "21:00"],
    }
    return {
        "K": DoctorRule(
            code="K",
            name="郭俊良",
            color=DOCTOR_PALETTE["K"]["solid"],
            min_staff=4,
            desired_staff=4,
            min_independent=1,
            designated_candidates=["Emily", "Zoey", "Anny", "Ruby"],
            designated_min_count=2,
            preferred_assistants=["Emily", "Zoey", "Anny", "Ruby"],
            default_times=std_times(),
            weekday_times={
                "0": {"PM": ["16:30", "18:00"]},  # 週一
                "1": {"PM": ["16:30", "18:00"]},  # 週二
                "3": {"PM": ["16:30", "18:00"]},  # 週四
            },
        ),
        "C": DoctorRule(
            code="C",
            name="張齡之",
            color=DOCTOR_PALETTE["C"]["solid"],
            min_staff=2,
            desired_staff=3,
            min_independent=1,
            designated_candidates=[],
            designated_min_count=0,
            preferred_assistants=["Aria", "Mia"],
            default_times=std_times(),
        ),
        "N": DoctorRule(
            code="N",
            name="鈕憶華",
            color=DOCTOR_PALETTE["N"]["solid"],
            min_staff=2,
            desired_staff=3,
            min_independent=1,
            designated_candidates=[],
            designated_min_count=0,
            preferred_assistants=["Oreo", "Nora"],
            default_times=std_times(),
        ),
        "I": DoctorRule(
            code="I",
            name="林依靜",
            color=DOCTOR_PALETTE["I"]["solid"],
            min_staff=2,
            desired_staff=2,
            min_independent=1,
            designated_candidates=[],
            designated_min_count=0,
            preferred_assistants=["Lily", "Anny", "Ruby"],
            default_times={
                "AM": ["09:00", "12:00"],
                "PM": ["14:00", "16:30"],
                "EVE": ["18:00", "21:00"],
            },
        ),
        "P": DoctorRule(
            code="P",
            name="張沛縈",
            color=DOCTOR_PALETTE["P"]["solid"],
            min_staff=2,
            desired_staff=2,
            min_independent=1,
            designated_candidates=[],
            designated_min_count=0,
            preferred_assistants=[],
            default_times=std_times(),
        ),
        "X": DoctorRule(
            code="X",
            name="林宜萱",
            color=DOCTOR_PALETTE["X"]["solid"],
            min_staff=2,
            desired_staff=2,
            min_independent=1,
            designated_candidates=[],
            designated_min_count=0,
            preferred_assistants=[],
            default_times=std_times(),
        ),
    }


def _default_role_rules() -> dict[str, RoleRule]:
    """Active role scheduling (duty/counter) is retired; return empty mapping."""
    return {}


default_role_rules = _default_role_rules


def _default_assistants() -> dict[str, Assistant]:
    # 10 active regular chairside assistants + Linda (trainee/duty only, inactive by default)
    # Demo profile defaults: 9 independent + 1 active non-independent (Tina) + Linda (trainee)
    specs = [
        ("Aria", True, True, 12, False),
        ("Emily", True, True, 12, False),
        ("Oreo", True, True, 12, False),
        ("Anny", True, True, 12, False),
        ("Mia", True, True, 12, False),
        ("Linda", False, False, 12, True),
        ("Ruby", True, True, 10, False),
        ("Lily", True, True, 10, False),
        ("Nora", True, True, 12, False),
        ("Zoey", True, True, 12, False),
        ("Tina", True, False, 12, False),
    ]
    no_evening_names = {"Ruby", "Lily"}
    assistants: dict[str, Assistant] = {}
    for name, active, is_indep, target, trainee in specs:
        assistants[name] = Assistant(
            name=name,
            active=active,
            qualified_doctors=list(DOCTOR_ORDER),
            is_independent=is_indep,
            can_counter=False,
            can_duty=False,
            can_evening=(name not in no_evening_names),
            weekly_target_clinics=target,
            daily_max_hours=9.0,
            weekly_max_hours=40.0,
            leave_locked=False,
            is_demo_profile=True,
            pending_note=DEFAULT_PENDING_ROSTER_NOTES.get(name, ""),
            is_trainee=trainee,
        )
    return assistants


def _build_preloaded_clinics(doctor_rules: dict[str, DoctorRule]) -> list[ClinicSession]:
    pattern_periods = {
        "AM": ["AM"],
        "AM+PM": ["AM", "PM"],
        "PM+EVE": ["PM", "EVE"],
        "FULL": ["AM", "PM", "EVE"],
    }
    clinics: list[ClinicSession] = []
    counts: dict[str, int] = {d: 0 for d in DOCTOR_ORDER}

    preload_sources = [
        (2026, 12, PRELOAD_DEC_2026_W1, None),
        (YEAR, MONTH, PRELOAD_JAN_2027, 23),
    ]
    for src_year, src_month, src_map, max_day in preload_sources:
        for doc_code in DOCTOR_ORDER:
            rule = doctor_rules[doc_code]
            schedule_map = src_map.get(doc_code, {})
            for pattern, days in schedule_map.items():
                for day in days:
                    if max_day is not None and day > max_day:
                        continue
                    date_str = f"{src_year:04d}-{src_month:02d}-{day:02d}"
                    for period in pattern_periods[pattern]:
                        start_t, end_t = rule.get_period_times(date_str, period)
                        clinic_id = f"{date_str}_{period}_{doc_code}"
                        clinics.append(
                            ClinicSession(
                                id=clinic_id,
                                date=date_str,
                                period=period,
                                doctor_code=doc_code,
                                start_time=start_t,
                                end_time=end_t,
                                min_staff=rule.min_staff,
                                desired_staff=rule.desired_staff,
                                min_independent=rule.min_independent,
                                designated_candidates=list(rule.designated_candidates),
                                designated_min_count=rule.designated_min_count,
                                preferred_assistants=list(rule.preferred_assistants),
                                extra_support=0,
                                is_high_load=False,
                                cancelled=False,
                                custom_rule=False,
                                note="",
                                locked_assistants=[],
                            )
                        )
                        counts[doc_code] += 1

    # Programmatic integrity verification: Cycle 1 exact 4 weeks / 24 workdays (2026-12-28..2027-01-23)
    expected = {"K": 29, "C": 34, "N": 27, "I": 29, "P": 16, "X": 0}
    distinct_dates = sorted({c.date for c in clinics})
    assert len(clinics) == 135, f"Expected 135 preloaded Cycle 1 clinics, got {len(clinics)}"
    assert counts == expected, f"Expected doctor counts {expected}, got {counts}"
    assert len(distinct_dates) == 24, f"Expected 24 distinct workdays, got {len(distinct_dates)}"
    assert all(
        "2026-12-28" <= d <= "2027-01-23" and dt.date.fromisoformat(d).weekday() < 6
        for d in distinct_dates
    ), f"Out-of-cycle dates found: {distinct_dates}"

    period_rank = {p: idx for idx, p in enumerate(PERIODS)}
    doc_rank = {d: idx for idx, d in enumerate(DOCTOR_ORDER)}
    clinics.sort(
        key=lambda c: (c.date, period_rank.get(c.period, 9), doc_rank.get(c.doctor_code, 9), c.id)
    )
    return clinics


def create_demo_state() -> AppState:
    """Create a fresh Cycle 1 (2026-12-28..2027-01-23) demo AppState with 135 clinics across 24 workdays and 11 assistants."""
    doctor_rules = _default_doctor_rules()
    clinics = _build_preloaded_clinics(doctor_rules)
    holidays = default_holidays_for_month(YEAR, MONTH)
    return AppState(
        year=YEAR,
        month=MONTH,
        is_demo_data=True,
        is_trial_demo_data=True,
        pending_dates=[],
        confirmed_closed_dates=[],
        doctor_rules=doctor_rules,
        clinics=clinics,
        role_rules=_default_role_rules(),
        role_locks={},
        role_overrides={},
        assistants=_default_assistants(),
        unavailabilities=[],
        weekly_off_locks={},
        counting_rules=default_counting_rules(),
        legacy_counter_records=[],
        last_result=None,
        prev_result=None,
        holiday_dates=holidays,
        national_holidays=sorted(holidays.keys()),
        holiday_weekly_clinic_cap=HOLIDAY_WEEKLY_CLINIC_CAP,
    )


def reset_demo_data() -> AppState:
    """Return a clean restored demo AppState (136 clinics, zero leaves/locks)."""
    return create_demo_state()


# ---------------------------------------------------------------------------
# Persistence Helpers
# ---------------------------------------------------------------------------

def compute_state_fingerprint(
    state: AppState,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> str:
    """Compute a deterministic SHA-256 fingerprint of all schedule-affecting inputs (excluding retired counter data)."""
    active_duty_keys = {f"{p}_{rt}" for p in PERIODS for rt in ACTIVE_ROLE_TYPES}
    active_duty_suffixes = tuple(f"_{rt}" for rt in ACTIVE_ROLE_TYPES)
    sync_national_holidays(state)
    cr = _normalize_counting_rules(state.counting_rules)

    payload = {
        "year": state.year,
        "month": state.month,
        "doctor_rules": {
            k: state.doctor_rules[k].to_dict() for k in sorted(state.doctor_rules)
        },
        "clinics": [
            {ck: cv for ck, cv in c.to_dict().items() if ck != "ik_shared"}
            for c in sorted(state.clinics, key=lambda x: x.id)
        ],
        "role_rules": {
            k: state.role_rules[k].to_dict()
            for k in sorted(state.role_rules)
            if k in active_duty_keys and not _is_counter_slot_or_role(k, state.role_rules[k].to_dict())
        },
        "role_locks": {
            k: list(state.role_locks[k])
            for k in sorted(state.role_locks)
            if k.endswith(active_duty_suffixes) and not _is_counter_slot_or_role(k) and state.role_locks[k]
        },
        "role_overrides": {
            k: state.role_overrides[k].to_dict()
            for k in sorted(state.role_overrides)
            if k.endswith(active_duty_suffixes) and not _is_counter_slot_or_role(k, state.role_overrides[k].to_dict())
        },
        "assistants": {
            k: {
                ak: av
                for ak, av in state.assistants[k].to_dict().items()
                if ak not in ("leave_locked", "is_demo_profile", "can_counter", "can_duty", "pending_note", "pin")
            }
            for k in sorted(state.assistants)
        },
        "unavailabilities": [
            u.to_dict()
            for u in sorted(
                state.unavailabilities,
                key=lambda x: (x.date, x.assistant_name, x.scope, x.start_time, x.end_time, x.id),
            )
        ],
        "carryover_balance": {
            str(k): round(float(v), 2) for k, v in sorted(state.carryover_balance.items()) if abs(float(v)) >= 0.01
        },
        "holiday_dates": {str(k): str(v) for k, v in sorted(state.holiday_dates.items())},
        "national_holidays": list(state.national_holidays),
        "confirmed_closed_dates": list(state.confirmed_closed_dates),
        "counting_rules": {
            "handoff_1630_count_mode": cr["handoff_1630_count_mode"],
            "duty_counts_as_clinic": cr["duty_counts_as_clinic"],
            "require_min_one_clinic_on_available_day": cr["require_min_one_clinic_on_available_day"],
            "allow_surplus_11_proviso": cr["allow_surplus_11_proviso"],
        },
        "imported_duty_slots": (
            _normalize_imported_duty_slots(state.imported_duty_slots)
            if "duty" in ACTIVE_ROLE_TYPES
            else {}
        ),
        "holiday_weekly_clinic_cap": int(state.holiday_weekly_clinic_cap),
        "assistant_cycle_locks": {
            str(k): sorted({int(c) for c in state.assistant_cycle_locks[k] if int(c) >= 1})
            for k in sorted(state.assistant_cycle_locks)
            if state.assistant_cycle_locks[k]
        },
        "approved_overtime_exceptions": state.approved_overtime_exceptions,
        "weekly_no_off_overrides": {
            k: sorted(v) for k, v in sorted(state.weekly_no_off_overrides.items()) if v
        },
        "scheduling_rule_revision": "v1.3_cumulative_holiday",
    }
    prefix = ""
    if target_week_keys is not None:
        weeks = sorted({week_key_for_date(wk) for wk in target_week_keys})
        dates = {d for wk in weeks for d in week_dates_sun_sat(wk)}
        cycles = {cycle_index_for_date(wk) for wk in weeks}
        wk_set = set(weeks)
        prefix = "weeks:"
        payload["target_week_keys"] = weeks
        payload["pending_dates"] = sorted(dates.intersection(state.pending_dates))
        payload["week_locks"] = [wk for wk in weeks if is_week_locked(state, wk)]
        payload["counting_confirmed"] = {
            key: value for key, value in cr.items() if key.endswith("_confirmed")
        }
        for key in ("clinics", "unavailabilities"):
            payload[key] = [item for item in payload[key] if item["date"] in dates]
        for key in ("national_holidays", "confirmed_closed_dates"):
            payload[key] = [d for d in payload[key] if d in dates]
        payload["holiday_dates"] = {d: v for d, v in payload["holiday_dates"].items() if d in dates}
        payload["assistant_cycle_locks"] = {
            name: sorted(cycles.intersection(locks))
            for name, locks in payload["assistant_cycle_locks"].items()
            if cycles.intersection(locks)
        }
        payload["weekly_no_off_overrides"] = {
            name: sorted(wk_set.intersection(wks))
            for name, wks in payload["weekly_no_off_overrides"].items()
            if wk_set.intersection(wks)
        }
        for assistant in payload["assistants"].values():
            for key in ("scheduled_off_dates", "annual_leave_dates"):
                assistant[key] = [d for d in assistant[key] if d in dates]
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return prefix + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _collect_external_records(
    state: AppState,
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Collect deduplicated external clinic and duty records from `adjacent_states`."""
    if not adjacent_states:
        return ([], [])
    resolved_sun_weeks = (
        sorted({week_key_for_date(k) for k in target_week_keys if str(k).strip()})
        if target_week_keys is not None
        else default_target_week_keys(state)
    )
    target_sun_weeks = set(resolved_sun_weeks)
    target_real_weeks = {
        real_week_start(d)
        for wk in resolved_sun_weeks
        for d in week_workdates_mon_sat(wk)
    }
    if target_week_keys is None:
        for c in state.clinics:
            if not c.cancelled and dt.date.fromisoformat(c.date).weekday() < 6:
                target_real_weeks.add(real_week_start(c.date))
                target_sun_weeks.add(week_key_for_date(c.date))

    local_clinic_ids = {c.id for c in state.clinics}
    local_clinic_keys = {
        (c.date, c.period, normalize_doctor_code(c.doctor_code), c.start_time, c.end_time)
        for c in state.clinics
    }

    ext_clinics: list[dict[str, Any]] = []
    seen_clinic_sigs: set[tuple[str, str, str, str, str]] = set()

    for adj in adjacent_states:
        if (adj.year, adj.month) == (state.year, state.month):
            continue
        res = adj.last_result if isinstance(adj.last_result, dict) else None
        clinic_asgn = (res.get("clinic_assignments") or {}) if res else {}

        for c in adj.active_clinics():
            doc_code = normalize_doctor_code(c.doctor_code)
            ckey = (c.date, c.period, doc_code, c.start_time, c.end_time)
            if c.id in local_clinic_ids or ckey in local_clinic_keys or ckey in seen_clinic_sigs:
                continue
            ws_mon = real_week_start(c.date)
            ws_sun = week_key_for_date(c.date)
            if ws_mon not in target_real_weeks and ws_sun not in target_sun_weeks:
                continue
            names = clinic_asgn.get(c.id) if res else None
            if names is None:
                names = c.locked_assistants
            seen_clinic_sigs.add(ckey)
            ext_clinics.append(
                {
                    "id": c.id,
                    "date": c.date,
                    "period": c.period,
                    "doctor_code": doc_code,
                    "start_time": c.start_time,
                    "end_time": c.end_time,
                    "assistants": list(dict.fromkeys(names or [])),
                }
            )

    return (ext_clinics, [])


def compute_external_week_loads(
    state: AppState,
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> dict[tuple[str, str], tuple[int, int]]:
    """Compute fixed (ext_clinics, ext_union_minutes) from adjacent months for weeks overlapping `state`."""
    ext_clinics, ext_duties = _collect_external_records(
        state, adjacent_states, target_week_keys=target_week_keys
    )
    if not ext_clinics and not ext_duties:
        return {}
    by_asst_date_intervals: dict[tuple[str, str], list[tuple[int, int]]] = {}
    clinic_counts: dict[tuple[str, str], int] = {}

    for rec in ext_clinics:
        ws = real_week_start(rec["date"])
        s_m, e_m = hhmm_to_min(rec["start_time"]), hhmm_to_min(rec["end_time"])
        for name in rec["assistants"]:
            key_cw = (name, ws)
            clinic_counts[key_cw] = clinic_counts.get(key_cw, 0) + 1
            by_asst_date_intervals.setdefault((name, rec["date"]), []).append((s_m, e_m))

    for rec in ext_duties:
        s_m, e_m = hhmm_to_min(rec["start_time"]), hhmm_to_min(rec["end_time"])
        for name in rec["assistants"]:
            by_asst_date_intervals.setdefault((name, rec["date"]), []).append((s_m, e_m))

    minutes_by_aw: dict[tuple[str, str], int] = {}
    for (name, date_str), ivals in by_asst_date_intervals.items():
        ws = real_week_start(date_str)
        aw_key = (name, ws)
        minutes_by_aw[aw_key] = minutes_by_aw.get(aw_key, 0) + union_duration_minutes(ivals)

    all_keys = set(clinic_counts.keys()) | set(minutes_by_aw.keys())
    return {
        k: (clinic_counts.get(k, 0), minutes_by_aw.get(k, 0))
        for k in all_keys
    }


def collect_prior_cycle_deficits(
    state: AppState,
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> dict[tuple[str, int], int]:
    """Collect strictly earlier-month, strictly earlier-week 11-clinic deficits within target 4-week cycles."""
    resolved_weeks = (
        sorted({week_key_for_date(k) for k in target_week_keys if str(k).strip()})
        if target_week_keys is not None
        else default_target_week_keys(state)
    )
    if not resolved_weeks or not adjacent_states:
        return {}
    earliest_target_wk = min(resolved_weeks)
    target_week_set = set(resolved_weeks)
    target_cycles = {cycle_index_for_date(wk) for wk in resolved_weeks}

    prior_cycle_deficits: dict[tuple[str, int], int] = {}
    seen_prior_aw: set[tuple[str, str]] = set()
    state_ym = (int(state.year), int(state.month))
    for adj in adjacent_states:
        if (int(adj.year), int(adj.month)) >= state_ym:
            continue
        if not adj.finalized or not isinstance(adj.last_result, dict):
            continue
        for wr in adj.last_result.get("weekly_quota_rows") or []:
            if not isinstance(wr, dict) or not wr.get("data_complete"):
                continue
            r_wk_raw = str(wr.get("week_key") or "").strip()
            r_asst = str(wr.get("assistant_name") or "").strip()
            if not r_wk_raw or not r_asst:
                continue
            r_wk = week_key_for_date(r_wk_raw)
            if r_wk >= earliest_target_wk or r_wk in target_week_set:
                continue
            if (r_asst, r_wk) in seen_prior_aw:
                continue
            seen_prior_aw.add((r_asst, r_wk))
            r_drop = max(0, int(wr.get("required_clinics", 0)) - int(wr.get("actual_clinics", 0)))
            if r_drop <= 0:
                continue
            r_cyc = int(wr.get("cycle_index") or cycle_index_for_date(r_wk))
            if r_cyc in target_cycles:
                prior_cycle_deficits[(r_asst, r_cyc)] = (
                    prior_cycle_deficits.get((r_asst, r_cyc), 0) + r_drop
                )
    return prior_cycle_deficits


def compute_external_fingerprint(
    state: AppState,
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
    *,
    legacy_holidays: bool = False,
) -> str:
    """Compute SHA-256 of cross-month external shifts (exact times & staff), loads, prior-cycle deficits, and holidays."""
    if target_week_keys is not None:
        target_week_keys = tuple(target_week_keys)
    loads = compute_external_week_loads(
        state, adjacent_states, target_week_keys=target_week_keys
    )
    ext_clinics, ext_duties = _collect_external_records(
        state, adjacent_states, target_week_keys=target_week_keys
    )
    hol_rw = state.holiday_real_weeks(adjacent_states=adjacent_states)
    weeks = (
        {week_key_for_date(wk) for wk in target_week_keys}
        if target_week_keys is not None else set(default_target_week_keys(state))
    )
    if not legacy_holidays:
        hol_rw = {ws: items for ws, items in hol_rw.items() if week_key_for_date(ws) in weeks}
    prior_cycle_deficits = collect_prior_cycle_deficits(
        state, adjacent_states, target_week_keys=target_week_keys
    )
    adj_sched_offs: dict[str, set[str]] = {}
    local_sched_by_asst: dict[str, set[str]] = {
        an: set(a_obj.scheduled_off_dates) for an, a_obj in state.assistants.items()
    }
    adj_extra_by_asst_wk: dict[tuple[str, str], set[str]] = {}
    for adj in (adjacent_states or []):
        if (adj.year, adj.month) == (state.year, state.month):
            continue
        for adj_name, adj_asst in adj.assistants.items():
            local_set = local_sched_by_asst.get(adj_name, set())
            for d_str in adj_asst.scheduled_off_dates:
                wk_s = week_key_for_date(d_str)
                if wk_s in weeks and d_str not in local_set:
                    adj_extra_by_asst_wk.setdefault((adj_name, wk_s), set()).add(d_str)
    for (adj_name, wk_s), extra_dates in adj_extra_by_asst_wk.items():
        local_wk_cnt = sum(
            1 for d_s in local_sched_by_asst.get(adj_name, set()) if week_key_for_date(d_s) == wk_s
        )
        if local_wk_cnt + len(extra_dates) >= 2:
            adj_sched_offs.setdefault(adj_name, set()).update(extra_dates)

    payload = {
        "loads": {f"{n}|{ws}": [cnt, mins] for (n, ws), (cnt, mins) in sorted(loads.items())},
        "external_clinics": sorted(
            [
                [r["id"], r["date"], r["period"], r["doctor_code"], r["start_time"], r["end_time"], sorted(r["assistants"])]
                for r in ext_clinics
            ]
        ),
        "external_duties": sorted(
            [
                [
                    r["id"],
                    r["date"],
                    r["period"],
                    r["role_type"],
                    r["start_time"],
                    r["end_time"],
                    bool(r.get("allow_concurrent_chairside", True)),
                    sorted(r["assistants"]),
                ]
                for r in ext_duties
            ]
        ),
        "holiday_real_weeks": {ws: items for ws, items in sorted(hol_rw.items())},
        "prior_cycle_deficits": {
            f"{n}|{c}": d for (n, c), d in sorted(prior_cycle_deficits.items())
        },
        "adjacent_scheduled_offs": {
            n: sorted(ds) for n, ds in sorted(adj_sched_offs.items()) if ds
        },
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def check_result_freshness(
    state: AppState,
    result_or_dict: Any,
    adjacent_states: Optional[list[AppState]] = None,
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> tuple[str, str]:
    """Return ('fresh' | 'stale' | 'unverified' | 'mismatch' | 'none', reason) for a ScheduleResult or dict."""
    if not result_or_dict:
        return ("none", "尚未排班")
    if isinstance(result_or_dict, dict):
        fp = str(result_or_dict.get("input_fingerprint") or "")
        ext_fp = str(result_or_dict.get("external_fingerprint") or "")
        saved_tks = result_or_dict.get("target_week_keys")
    else:
        fp = str(getattr(result_or_dict, "input_fingerprint", "") or "")
        ext_fp = str(getattr(result_or_dict, "external_fingerprint", "") or "")
        saved_tks = getattr(result_or_dict, "target_week_keys", None)

    if not fp:
        return ("unverified", "舊版排班結果缺少驗證指紋，請重新排班或確認後再使用")

    if target_week_keys is not None:
        requested = {week_key_for_date(wk) for wk in target_week_keys}
        if not requested.issubset(saved_tks or []):
            return ("mismatch", "排班結果未涵蓋所選週次")

    expected_fp = compute_state_fingerprint(state, saved_tks if fp.startswith("weeks:") else None)
    if fp != expected_fp:
        return ("stale", "排班條件已修改，尚未重算")

    if not ext_fp:
        return ("unverified", "排班結果缺少跨月外部驗證指紋，請重新排班後再使用")

    if adjacent_states is not None:
        tks_arg = (
            list(saved_tks)
            if isinstance(saved_tks, (list, tuple)) and len(saved_tks) > 0
            else None
        )
        expected_ext = compute_external_fingerprint(
            state, adjacent_states, target_week_keys=tks_arg,
            legacy_holidays=not fp.startswith("weeks:"),
        )
        if ext_fp != expected_ext:
            return ("stale", "相鄰月份跨週班表或國定假日已異動，尚未重算")

    return ("fresh", "符合目前排班條件")


def save_state(state: AppState, path: Union[str, Path] = DEFAULT_STATE_PATH) -> Path:
    """Persist AppState to JSON atomically."""
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = file_path.with_suffix(file_path.suffix + ".tmp")
    tmp_path.write_text(
        json.dumps(state.to_dict(copy_nested=False), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp_path.replace(file_path)
    return file_path


def load_state(path: Union[str, Path] = DEFAULT_STATE_PATH) -> AppState:
    """Load AppState from JSON with strict schema & filename validation."""
    file_path = Path(path)
    if not file_path.exists():
        return create_demo_state()
    with file_path.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    st = AppState.from_dict(raw)
    m = re.match(r"^state_(\d{4})_(\d{2})\.json$", file_path.name)
    if m:
        exp_y, exp_m = int(m.group(1)), int(m.group(2))
        if (st.year, st.month) != (exp_y, exp_m):
            raise ValueError(
                f"檔案名稱年月 ({exp_y}-{exp_m:02d}) 與內部年月 ({st.year}-{st.month:02d}) 不符，已保留原檔不覆寫。"
            )
    return st


# ---------------------------------------------------------------------------
# State Mutation & Preset Helpers
# ---------------------------------------------------------------------------

def make_unavailability(
    assistant_name: str,
    date: str,
    scope: str = "ALL_DAY",
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    is_test_preset: bool = False,
    note: str = "",
    unavailability_id: Optional[str] = None,
) -> Unavailability:
    def_s, def_e = scope_to_time_bounds(scope)
    s = start_time or def_s
    e = end_time or def_e
    uid = unavailability_id or f"leave_{assistant_name}_{date}_{scope}_{uuid.uuid4().hex[:6]}"
    return Unavailability(
        id=uid,
        assistant_name=assistant_name,
        date=date,
        scope=scope,
        start_time=s,
        end_time=e,
        is_test_preset=is_test_preset,
        note=note,
    )


def _upsert_preset_leave(
    state: AppState,
    assistant_name: str,
    date: str,
    note: str,
) -> Unavailability:
    preset_id = f"preset_{assistant_name}_{date}_ALL_DAY"
    for existing in state.unavailabilities:
        if (
            existing.id == preset_id
            or (
                existing.assistant_name == assistant_name
                and existing.date == date
                and existing.scope == "ALL_DAY"
            )
        ):
            existing.is_test_preset = True
            if note and not existing.note:
                existing.note = note
            return existing
    item = Unavailability(
        id=preset_id,
        assistant_name=assistant_name,
        date=date,
        scope="ALL_DAY",
        start_time="00:00",
        end_time="23:59",
        is_test_preset=True,
        note=note,
    )
    state.unavailabilities.append(item)
    return item


def add_test_preset_aria(state: AppState) -> list[Unavailability]:
    """Add Test Preset 1: Aria ALL_DAY leave on 2027-01-11, 2027-01-13, 2027-01-14."""
    dates = ["2027-01-11", "2027-01-13", "2027-01-14"]
    return [
        _upsert_preset_leave(state, "Aria", d, "測試1：Aria 預約全天請假")
        for d in dates
    ]


def add_test_preset_mia(state: AppState) -> list[Unavailability]:
    """Add Test Preset 2: Mia ALL_DAY leave on 2027-01-15 (next Friday from 1/4)."""
    return [
        _upsert_preset_leave(
            state,
            "Mia",
            "2027-01-15",
            "測試2：Mia 1/4起算下週五（1/15）全天請假",
        )
    ]


def clear_test_leaves(state: AppState) -> int:
    """Remove all unavailability records flagged with is_test_preset=True."""
    before = len(state.unavailabilities)
    state.unavailabilities = [u for u in state.unavailabilities if not u.is_test_preset]
    return before - len(state.unavailabilities)


def add_clinic_session(
    state: AppState,
    date: str,
    period: str,
    doctor_code: str,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    extra_support: int = 0,
    is_high_load: bool = False,
    note: str = "",
    custom_rule: bool = False,
) -> ClinicSession:
    """Add a new ClinicSession (e.g. K Monday add-on or 1/31 clinic) using DoctorRule defaults."""
    validate_clinic_slot(date, period)
    doc = normalize_doctor_code(doctor_code)
    if doc == "I" and period == "PM":
        for existing in state.clinics:
            if (
                (not existing.cancelled)
                and existing.date == date
                and existing.period == "PM"
                and existing.doctor_code == "K"
                and bool(getattr(existing, "ik_shared", False))
            ):
                existing.ik_shared = False
    rule = state.doctor_rules.get(doc)
    if rule:
        def_s, def_e = rule.get_period_times(date, period)
        min_staff = rule.min_staff
        desired_staff = rule.desired_staff
        min_indep = rule.min_independent
        desig_cands = list(rule.designated_candidates)
        desig_min = rule.designated_min_count
        pref = list(rule.preferred_assistants)
    else:
        def_s, def_e = DEFAULT_PERIOD_TIMES.get(period, ("09:00", "12:00"))
        min_staff = 2
        desired_staff = 2
        min_indep = 1
        desig_cands = []
        desig_min = 0
        pref = []

    base_id = f"{date}_{period}_{doc}"
    existing_ids = {c.id for c in state.clinics}
    clinic_id = base_id
    suffix = 2
    while clinic_id in existing_ids:
        clinic_id = f"{base_id}_{suffix}"
        suffix += 1

    clinic = ClinicSession(
        id=clinic_id,
        date=date,
        period=period,
        doctor_code=doc,
        start_time=start_time or def_s,
        end_time=end_time or def_e,
        min_staff=min_staff,
        desired_staff=desired_staff,
        min_independent=min_indep,
        designated_candidates=desig_cands,
        designated_min_count=desig_min,
        preferred_assistants=pref,
        extra_support=extra_support,
        is_high_load=is_high_load,
        cancelled=False,
        custom_rule=custom_rule,
        note=note,
        locked_assistants=[],
    )
    state.clinics.append(clinic)
    period_rank = {p: idx for idx, p in enumerate(PERIODS)}
    ordered_docs = list(state.doctor_rules.keys()) or list(DOCTOR_ORDER)
    doc_rank = {d: idx for idx, d in enumerate(ordered_docs)}
    state.clinics.sort(
        key=lambda c: (c.date, period_rank.get(c.period, 9), doc_rank.get(c.doctor_code, 99), c.id)
    )
    return clinic


def set_clinic_cancelled(
    state: AppState,
    clinic: ClinicSession,
    cancelled: bool,
) -> None:
    """Safely cancel or restore a clinic session, enforcing finalized and slot locks."""
    if state.finalized:
        raise ValueError("本月班表已定案鎖死，無法停診／復原。")
    if not cancelled:
        validate_clinic_slot(clinic.date, clinic.period)
        if clinic.doctor_code == "I" and clinic.period == "PM":
            for existing in state.clinics:
                if (
                    (not existing.cancelled)
                    and existing.date == clinic.date
                    and existing.period == "PM"
                    and existing.doctor_code == "K"
                    and bool(getattr(existing, "ik_shared", False))
                ):
                    existing.ik_shared = False
        elif clinic.doctor_code == "K" and clinic.period == "PM" and bool(getattr(clinic, "ik_shared", False)):
            if any(
                (not existing.cancelled)
                and existing.date == clinic.date
                and existing.period == "PM"
                and existing.doctor_code == "I"
                for existing in state.clinics
            ):
                clinic.ik_shared = False
        clinic.cancelled = False
        confirm_date_closed(state, clinic.date, False)
    else:
        clinic.cancelled = True


def add_doctor_rule(
    state: AppState,
    code: str,
    name: str,
    color: Optional[str] = None,
    active: bool = True,
    min_staff: int = 2,
    desired_staff: int = 2,
    min_independent: int = 1,
    default_times: Optional[dict[str, list[str]]] = None,
    grant_all_assistants: bool = True,
) -> DoctorRule:
    """Register a new DoctorRule into state.doctor_rules with non-duplicate color."""
    clean_code = normalize_doctor_code(code.strip())
    clean_name = name.strip()
    if not clean_code:
        raise ValueError("醫師代號不可為空白。")
    if not clean_name:
        raise ValueError("醫師姓名不可為空白。")
    if clean_code in state.doctor_rules:
        raise ValueError(f"醫師代號「{clean_code}」已存在。")

    used_colors = {r.color for r in state.doctor_rules.values() if r.color}
    chosen_color = color.strip() if (color and color.strip()) else pick_unique_doctor_color(used_colors)

    times_map = (
        {p: list(default_times.get(p, list(DEFAULT_PERIOD_TIMES[p]))) for p in PERIODS}
        if default_times
        else {p: list(DEFAULT_PERIOD_TIMES[p]) for p in PERIODS}
    )
    rule = DoctorRule(
        code=clean_code,
        name=clean_name,
        color=chosen_color,
        active=bool(active),
        min_staff=int(min_staff),
        desired_staff=int(desired_staff),
        min_independent=int(min_independent),
        default_times=times_map,
    )
    state.doctor_rules[clean_code] = rule

    if grant_all_assistants:
        for asst in state.assistants.values():
            if clean_code not in asst.qualified_doctors:
                asst.qualified_doctors.append(clean_code)

    return rule


def apply_doctor_rule_to_clinics(
    state: AppState,
    doctor_code: str,
    overwrite_custom: bool = False,
) -> int:
    """Propagate a DoctorRule to clinics of that doctor.

    Skips clinics marked `custom_rule=True` unless `overwrite_custom=True`.
    Returns the number of clinics updated.
    """
    doc = normalize_doctor_code(doctor_code)
    rule = state.doctor_rules.get(doc)
    if not rule:
        return 0
    updated = 0
    for clinic in state.clinics:
        if clinic.doctor_code != doc:
            continue
        if clinic.custom_rule and not overwrite_custom:
            continue
        clinic.min_staff = rule.min_staff
        clinic.desired_staff = rule.desired_staff
        clinic.min_independent = rule.min_independent
        clinic.designated_candidates = list(rule.designated_candidates)
        clinic.designated_min_count = rule.designated_min_count
        clinic.preferred_assistants = list(rule.preferred_assistants)
        clinic.start_time, clinic.end_time = rule.get_period_times(clinic.date, clinic.period)
        updated += 1
    return updated


def describe_modifications(state: AppState) -> list[str]:
    """Compare state against clean demo defaults and summarize changes in Chinese."""
    baseline = create_demo_state()
    changes: list[str] = []

    base_clinics = {c.id: c for c in baseline.clinics}
    curr_clinics = {c.id: c for c in state.clinics}

    added_clinics = [c for cid, c in curr_clinics.items() if cid not in base_clinics]
    removed_clinics = [c for cid, c in base_clinics.items() if cid not in curr_clinics]
    cancelled_clinics = [c for c in state.clinics if c.cancelled]
    edited_clinics = []
    locked_clinic_count = 0

    for cid, c in curr_clinics.items():
        if c.locked_assistants:
            locked_clinic_count += 1
        if cid in base_clinics:
            bc = base_clinics[cid]
            if (
                c.start_time != bc.start_time
                or c.end_time != bc.end_time
                or c.min_staff != bc.min_staff
                or c.desired_staff != bc.desired_staff
                or c.min_independent != bc.min_independent
                or c.designated_candidates != bc.designated_candidates
                or c.designated_min_count != bc.designated_min_count
                or c.preferred_assistants != bc.preferred_assistants
                or c.extra_support != bc.extra_support
                or c.is_high_load != bc.is_high_load
                or c.note != bc.note
            ):
                edited_clinics.append(c)

    if added_clinics:
        changes.append(f"新增門診（加診）：{len(added_clinics)} 診")
    if removed_clinics:
        changes.append(f"刪除門診：{len(removed_clinics)} 診")
    if cancelled_clinics:
        changes.append(f"停診標記：{len(cancelled_clinics)} 診")
    if edited_clinics:
        changes.append(f"修改單診時間或人力設定：{len(edited_clinics)} 診")
    if locked_clinic_count:
        changes.append(f"已手動鎖定跟診人員：{locked_clinic_count} 診")

    if state.unavailabilities:
        test_cnt = sum(1 for u in state.unavailabilities if u.is_test_preset)
        normal_cnt = len(state.unavailabilities) - test_cnt
        parts = []
        if normal_cnt:
            parts.append(f"一般請假 {normal_cnt} 筆")
        if test_cnt:
            parts.append(f"測試請假 {test_cnt} 筆")
        changes.append(f"助理請假紀錄：共 {len(state.unavailabilities)} 筆（{'、'.join(parts)}）")

    # Assistant changes
    base_assts = baseline.assistants
    added_assts = [n for n in state.assistants if n not in base_assts]
    edited_assts = []
    locked_leave_assts = [a.name for a in state.assistants.values() if a.leave_locked]
    for name, a in state.assistants.items():
        if name in base_assts:
            ba = base_assts[name]
            a_cmp = {k: v for k, v in a.to_dict().items() if k != "leave_locked"}
            b_cmp = {k: v for k, v in ba.to_dict().items() if k != "leave_locked"}
            if a_cmp != b_cmp:
                edited_assts.append(name)
    if added_assts:
        changes.append(f"新增助理：{', '.join(added_assts)}")
    if edited_assts:
        changes.append(f"修改助理資格／工時設定：{len(edited_assts)} 位（{', '.join(edited_assts[:5])}{'…' if len(edited_assts) > 5 else ''}）")
    if locked_leave_assts:
        changes.append(f"休假月曆已鎖定：{len(locked_leave_assts)} 位助理")

    # Doctor rule changes
    edited_docs = []
    for code, rule in state.doctor_rules.items():
        if code not in baseline.doctor_rules or rule.to_dict() != baseline.doctor_rules[code].to_dict():
            edited_docs.append(code)
    if edited_docs:
        changes.append(f"修改醫師預設規則：{', '.join(edited_docs)}")

    # Role rules & locks (active roles only, e.g. 值日生)
    active_role_keys = {f"{p}_{rt}" for p in PERIODS for rt in ACTIVE_ROLE_TYPES}
    active_role_suffixes = tuple(f"_{rt}" for rt in ACTIVE_ROLE_TYPES)
    edited_roles = [
        f"{PERIOD_LABELS.get(r.period, r.period)}{r.label}"
        for k, r in state.role_rules.items()
        if k in active_role_keys
        and (k not in baseline.role_rules or r.to_dict() != baseline.role_rules[k].to_dict())
    ]
    if edited_roles:
        changes.append(f"修改值日生規則：{len(edited_roles)} 項")

    role_lock_cnt = sum(
        1 for k, v in state.role_locks.items() if v and k.endswith(active_role_suffixes)
    )
    if role_lock_cnt:
        changes.append(f"已手動鎖定值日生：{role_lock_cnt} 時段")

    if not state.is_demo_data:
        changes.append("已標記為正式規則（將還原為試排示範狀態）")

    if state.last_result:
        changes.append("目前排班試算結果與差異紀錄將一併清除")

    if not changes:
        changes.append("目前與原始示範資料相同（無額外修改）")

    return changes


def compute_carryover_from_state(
    source: AppState,
    assistants: Optional[dict[str, Assistant]] = None,
) -> tuple[dict[str, float], str, str]:
    """Extract fresh monthly delta carryover from `source`, returning (carryover_map, ym, fp)."""
    carryover: dict[str, float] = {}
    freshness, _ = check_result_freshness(source, source.last_result)
    if freshness == "fresh" and isinstance(source.last_result, dict):
        src_stats = source.last_result.get("assistant_stats", {})
        target_assts = assistants if assistants is not None else source.assistants
        for name, a in target_assts.items():
            if a.active and not a.archived and name in src_stats:
                delta = round(float(src_stats[name].get("delta_clinics_vs_avg", 0.0)), 2)
                if abs(delta) >= 0.1:
                    carryover[name] = delta
        src_fp = str(source.last_result.get("input_fingerprint") or compute_state_fingerprint(source))
        return carryover, f"{source.year:04d}-{source.month:02d}", src_fp
    return {}, "", ""


def extract_doctor_schedule_template(
    state: AppState,
    cycle_index: Optional[int] = None,
) -> dict:
    """Extract active clinics in a 4-week cycle into a portable offset-based template."""
    c_idx = max(1, int(cycle_index)) if cycle_index is not None else default_cycle_index_for_state(state)
    cs, ce = cycle_date_range(c_idx)
    period_rank = {p: idx for idx, p in enumerate(PERIODS)}
    doc_rank = {d: idx for idx, d in enumerate(DOCTOR_ORDER)}

    selected: list[tuple[tuple[int, int, int, str], dict[str, Any]]] = []
    seen_slots: set[tuple[int, str, str]] = set()
    for c in state.clinics:
        if c.cancelled:
            continue
        if not is_clinic_slot_allowed(c.date, c.period)[0]:
            continue
        c_date = dt.date.fromisoformat(c.date)
        if not (cs <= c_date <= ce):
            continue
        day_offset = (c_date - cs).days
        doc_code = normalize_doctor_code(c.doctor_code)
        slot_key = (day_offset, c.period, doc_code)
        if slot_key in seen_slots:
            continue
        seen_slots.add(slot_key)
        entry = {
            "day_offset": day_offset,
            "period": c.period,
            "doctor_code": doc_code,
            "start_time": c.start_time,
            "end_time": c.end_time,
            "min_staff": int(c.min_staff),
            "desired_staff": int(c.desired_staff),
            "min_independent": int(c.min_independent),
            "designated_candidates": list(c.designated_candidates),
            "designated_min_count": int(c.designated_min_count),
            "preferred_assistants": list(c.preferred_assistants),
            "extra_support": int(c.extra_support),
            "is_high_load": bool(c.is_high_load),
            "custom_rule": bool(c.custom_rule),
            "ik_shared": bool(getattr(c, "ik_shared", False)),
            "note": str(c.note or ""),
        }
        sort_key = (day_offset, period_rank.get(c.period, 9), doc_rank.get(doc_code, 99), doc_code)
        selected.append((sort_key, entry))

    selected.sort(key=lambda pair: pair[0])
    return {
        "schema_version": 1,
        "source_cycle_index": c_idx,
        "source_date_range": [cs.isoformat(), ce.isoformat()],
        "saved_at": dt.datetime.now().isoformat(timespec="seconds"),
        "cycle_clinics": [entry for _, entry in selected],
    }


def save_default_doctor_schedule_template(
    state: AppState,
    base_dir: Union[str, Path],
    cycle_index: Optional[int] = None,
) -> tuple[Path, int]:
    """Save `state`'s selected 4-week doctor schedule as the default clinic template."""
    tpl = extract_doctor_schedule_template(state, cycle_index=cycle_index)
    target = default_doctor_template_path(base_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp_path.write_text(json.dumps(tpl, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, target)
    return target, len(tpl["cycle_clinics"])


def load_default_doctor_schedule_template(base_dir: Union[str, Path]) -> Optional[dict]:
    """Load the saved default 4-week doctor schedule template, or None if missing/invalid."""
    target = default_doctor_template_path(base_dir)
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    clinics = data.get("cycle_clinics")
    if not isinstance(clinics, list) or not clinics:
        return None
    normalized_clinics: list[dict[str, Any]] = []
    for item in clinics:
        if not isinstance(item, dict):
            continue
        copied = dict(item)
        copied["doctor_code"] = normalize_doctor_code(str(copied.get("doctor_code") or ""))
        normalized_clinics.append(copied)
    if not normalized_clinics:
        return None
    out = dict(data)
    out["cycle_clinics"] = normalized_clinics
    return out


def apply_doctor_schedule_template_to_cycle(
    state: AppState,
    template: dict,
    target_cycle_index: int,
    replace_existing: bool = True,
) -> int:
    """Populate `target_cycle_index` in `state` using offset entries from `template`."""
    target_start, target_end = cycle_date_range(max(1, int(target_cycle_index)))

    def _in_target(c: ClinicSession) -> bool:
        try:
            d = dt.date.fromisoformat(c.date)
        except Exception:
            return False
        return target_start <= d <= target_end

    if not replace_existing and any(_in_target(c) for c in state.clinics):
        return 0

    raw_cycle_items = [item for item in template.get("cycle_clinics", []) if isinstance(item, dict)]
    has_valid_item = False
    ik_shared_pm_offsets: set[int] = set()
    for item in raw_cycle_items:
        try:
            off_val = int(item["day_offset"])
        except Exception:
            continue
        if not (0 <= off_val <= 27):
            continue
        p_val = str(item.get("period") or "").strip().upper()
        d_val = normalize_doctor_code(str(item.get("doctor_code") or ""))
        if p_val in PERIODS and d_val:
            has_valid_item = True
            if d_val == "K" and p_val == "PM" and bool(item.get("ik_shared", False)):
                ik_shared_pm_offsets.add(off_val)

    if not has_valid_item:
        return 0

    if replace_existing:
        state.clinics = [c for c in state.clinics if not _in_target(c)]

    added_keys: set[tuple[str, str, str]] = {
        (c.date, c.period, normalize_doctor_code(c.doctor_code)) for c in state.clinics
    }
    added_count = 0
    for item in raw_cycle_items:
        if not isinstance(item, dict):
            continue
        try:
            day_offset = int(item["day_offset"])
        except Exception:
            continue
        if not (0 <= day_offset <= 27):
            continue
        period = str(item.get("period") or "").strip().upper()
        if period not in PERIODS:
            continue
        doc_code = normalize_doctor_code(str(item.get("doctor_code") or ""))
        if not doc_code:
            continue
        if doc_code == "I" and period == "PM" and day_offset in ik_shared_pm_offsets:
            continue
        date_str = (target_start + dt.timedelta(days=day_offset)).isoformat()
        if not is_clinic_slot_allowed(date_str, period)[0]:
            continue
        key = (date_str, period, doc_code)
        if key in added_keys:
            continue

        rule = state.doctor_rules.get(doc_code)
        is_custom = bool(item.get("custom_rule", False))
        if rule is not None and not is_custom:
            start_time, end_time = rule.get_period_times(date_str, period)
            min_staff = rule.min_staff
            desired_staff = rule.desired_staff
            min_independent = rule.min_independent
            designated_candidates = list(rule.designated_candidates)
            designated_min_count = rule.designated_min_count
            preferred_assistants = list(rule.preferred_assistants)
        else:
            default_s, default_e = DEFAULT_PERIOD_TIMES[period]
            start_time = str(item.get("start_time") or default_s)
            end_time = str(item.get("end_time") or default_e)
            min_staff = int(item.get("min_staff", 2) or 2)
            desired_staff = int(item.get("desired_staff", min_staff) or min_staff)
            min_independent = int(item.get("min_independent", 1) or 1)
            designated_candidates = list(item.get("designated_candidates") or [])
            designated_min_count = int(item.get("designated_min_count", 0) or 0)
            preferred_assistants = list(item.get("preferred_assistants") or [])

        state.clinics.append(
            ClinicSession(
                id=f"{date_str}_{period}_{doc_code}",
                date=date_str,
                period=period,
                doctor_code=doc_code,
                start_time=start_time,
                end_time=end_time,
                min_staff=min_staff,
                desired_staff=desired_staff,
                min_independent=min_independent,
                designated_candidates=designated_candidates,
                designated_min_count=designated_min_count,
                preferred_assistants=preferred_assistants,
                extra_support=int(item.get("extra_support", 0) or 0),
                is_high_load=bool(item.get("is_high_load", False)),
                cancelled=False,
                custom_rule=is_custom,
                note=str(item.get("note", "") or ""),
                locked_assistants=[],
                ik_shared=bool(item.get("ik_shared", False)),
            )
        )
        added_keys.add(key)
        added_count += 1

    period_rank = {p: idx for idx, p in enumerate(PERIODS)}
    doc_rank = {d: idx for idx, d in enumerate(DOCTOR_ORDER)}
    state.clinics.sort(
        key=lambda c: (c.date, period_rank.get(c.period, 9), doc_rank.get(c.doctor_code, 99), c.id)
    )
    return added_count


def extract_assistant_leave_template(
    state: AppState,
    cycle_index: Optional[int] = None,
) -> dict:
    """Extract an assistant leave template (scheduled_off, annual_leave, no_off weeks) using 4-week offsets."""
    c_idx = max(1, int(cycle_index)) if cycle_index is not None else default_cycle_index_for_state(state)
    cs, ce = cycle_date_range(c_idx)
    cyc_wks = weeks_in_cycle(c_idx)

    assistants_map: dict[str, dict[str, list[int]]] = {}
    for name, asst in sorted(state.assistants.items()):
        sched_offsets = sorted(
            {
                (dt.date.fromisoformat(d) - cs).days
                for d in asst.scheduled_off_dates
                if cs <= dt.date.fromisoformat(d) <= ce
            }
        )
        annual_offsets = sorted(
            {
                (dt.date.fromisoformat(d) - cs).days
                for d in asst.annual_leave_dates
                if cs <= dt.date.fromisoformat(d) <= ce
            }
        )
        no_off_weeks = [i for i, wk in enumerate(cyc_wks) if is_assistant_week_no_off(state, name, wk)]
        if sched_offsets or annual_offsets or no_off_weeks:
            assistants_map[name] = {
                "scheduled_off_offsets": sched_offsets,
                "annual_leave_offsets": annual_offsets,
                "no_off_week_offsets": no_off_weeks,
            }

    return {
        "schema_version": 1,
        "source_cycle_index": c_idx,
        "source_date_range": [cs.isoformat(), ce.isoformat()],
        "saved_at": dt.datetime.now().isoformat(timespec="seconds"),
        "assistants": assistants_map,
    }


def save_default_assistant_leave_template(
    state: AppState,
    base_dir: Union[str, Path],
    cycle_index: Optional[int] = None,
) -> tuple[Path, int]:
    """Atomically save `state`'s selected 4-week assistant leaves as the default clinic leave template."""
    tpl = extract_assistant_leave_template(state, cycle_index=cycle_index)
    target = default_leave_template_path(base_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp_path.write_text(json.dumps(tpl, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, target)
    total_entries = sum(
        len(v.get("scheduled_off_offsets", []))
        + len(v.get("annual_leave_offsets", []))
        + len(v.get("no_off_week_offsets", []))
        for v in tpl["assistants"].values()
    )
    return target, total_entries


def load_default_assistant_leave_template(base_dir: Union[str, Path]) -> Optional[dict]:
    """Load the saved default 4-week assistant leave template, or None if missing/invalid."""
    target = default_leave_template_path(base_dir)
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    assts = data.get("assistants")
    if not isinstance(assts, dict) or not assts:
        return None
    return data


def apply_assistant_leave_template_to_cycle(
    state: AppState,
    template: dict,
    target_cycle_index: int,
    replace_existing: bool = True,
) -> int:
    """Apply portable 4-week leave offsets from `template` onto `target_cycle_index` (特休優先)."""
    c_idx = max(1, int(target_cycle_index))
    target_start, target_end = cycle_date_range(c_idx)
    cyc_wks = weeks_in_cycle(c_idx)
    cyc_wk_set = set(cyc_wks)

    def _in_cycle_date(d_str: str) -> bool:
        try:
            d_obj = dt.date.fromisoformat(d_str)
        except Exception:
            return False
        return target_start <= d_obj <= target_end

    if not replace_existing:
        has_any_leave = any(
            any(_in_cycle_date(d) for d in asst.scheduled_off_dates)
            or any(_in_cycle_date(d) for d in asst.annual_leave_dates)
            for asst in state.assistants.values()
        ) or any(
            bool(cyc_wk_set & set(wks))
            for wks in state.weekly_no_off_overrides.values()
        )
        if has_any_leave:
            return 0

    asst_map = template.get("assistants") or {}
    if not isinstance(asst_map, dict):
        return 0

    applied = 0
    for name, spec in asst_map.items():
        if not isinstance(spec, dict):
            continue
        asst = state.assistants.get(name)
        if asst is None or is_assistant_cycle_locked(state, name, c_idx):
            continue
        if replace_existing:
            for d in list(asst.scheduled_off_dates):
                if _in_cycle_date(d):
                    set_assistant_scheduled_off(asst, d, False)
            for d in list(asst.annual_leave_dates):
                if _in_cycle_date(d):
                    set_assistant_annual_leave(asst, d, False)
            for wk in cyc_wks:
                set_assistant_week_no_off(state, name, wk, False)

        # Apply 特休 first (特休優先)
        for raw_off in spec.get("annual_leave_offsets", []):
            try:
                off = int(raw_off)
            except Exception:
                continue
            if not (0 <= off <= 27):
                continue
            d_obj = target_start + dt.timedelta(days=off)
            if d_obj.weekday() == 6:
                continue
            set_assistant_annual_leave(asst, d_obj.isoformat(), True)
            applied += 1

        # Apply 排休 next, skipping any date that already has 特休 on that day
        for raw_off in spec.get("scheduled_off_offsets", []):
            try:
                off = int(raw_off)
            except Exception:
                continue
            if not (0 <= off <= 27):
                continue
            d_obj = target_start + dt.timedelta(days=off)
            if d_obj.weekday() == 6:
                continue
            iso = d_obj.isoformat()
            if iso in asst.annual_leave_dates:
                continue
            set_assistant_scheduled_off(asst, iso, True)
            applied += 1

        # Apply special no-off week overrides
        for raw_wi in spec.get("no_off_week_offsets", []):
            try:
                wi = int(raw_wi)
            except Exception:
                continue
            if 0 <= wi < len(cyc_wks):
                set_assistant_week_no_off(state, name, cyc_wks[wi], True)
                applied += 1

    return applied


def _cycle_has_leave_or_locks(state: AppState, cycle_index: int) -> bool:
    """Return True if `state` has any leaves, no-off overrides, or locks in `cycle_index`."""
    c_idx = int(cycle_index)
    if c_idx < 1:
        return False
    cs, ce = cycle_date_range(c_idx)
    cs_iso, ce_iso = cs.isoformat(), ce.isoformat()
    cyc_weeks = set(weeks_in_cycle(c_idx))
    if any(
        any(cs_iso <= d <= ce_iso for d in a.scheduled_off_dates)
        or any(cs_iso <= d <= ce_iso for d in a.annual_leave_dates)
        for a in state.assistants.values()
    ):
        return True
    if any(c_idx in (cycs or []) for cycs in (state.assistant_cycle_locks or {}).values()):
        return True
    if any(wk in cyc_weeks for wks in (state.weekly_no_off_overrides or {}).values() for wk in (wks or [])):
        return True
    if any(bool((state.weekly_off_locks or {}).get(wk, False)) for wk in cyc_weeks):
        return True
    return False


def copy_cycle_leave_and_locks(source: AppState, target: AppState, cycle_index: int) -> bool:
    """Copy `cycle_index` leaves, no-off overrides, and cycle/week locks from `source` to `target`."""
    c_idx = int(cycle_index)
    if c_idx < 1:
        return False
    cs, ce = cycle_date_range(c_idx)
    cs_iso, ce_iso = cs.isoformat(), ce.isoformat()
    cyc_weeks = weeks_in_cycle(c_idx)
    cyc_week_set = set(cyc_weeks)
    changed = False

    for a_name, src_asst in source.assistants.items():
        dst_asst = target.assistants.get(a_name)
        if dst_asst is None:
            continue
        for d in src_asst.scheduled_off_dates:
            if cs_iso <= d <= ce_iso and d not in dst_asst.scheduled_off_dates:
                set_assistant_scheduled_off(dst_asst, d, True)
                changed = True
        for d in src_asst.annual_leave_dates:
            if cs_iso <= d <= ce_iso and d not in dst_asst.annual_leave_dates:
                set_assistant_annual_leave(dst_asst, d, True)
                changed = True
        if c_idx in (source.assistant_cycle_locks.get(a_name) or []):
            if not is_assistant_cycle_locked(target, a_name, c_idx):
                set_assistant_cycle_locked(target, a_name, c_idx, True)
                changed = True
        for wk in (source.weekly_no_off_overrides.get(a_name) or []):
            if wk in cyc_week_set and not is_assistant_week_no_off(target, a_name, wk):
                set_assistant_week_no_off(target, a_name, wk, True)
                changed = True

    for wk in cyc_weeks:
        if bool((source.weekly_off_locks or {}).get(wk, False)) and not is_week_locked(target, wk):
            set_week_locked(target, wk, True)
            changed = True

    return changed


def _cycle_has_clinics(state: AppState, cycle_index: int) -> bool:
    """Return True if `state` holds any clinic entry (incl. cancelled) dated inside `cycle_index`."""
    c_idx = int(cycle_index)
    if c_idx < 1:
        return False
    cs, ce = cycle_date_range(c_idx)
    cs_iso, ce_iso = cs.isoformat(), ce.isoformat()
    return any(cs_iso <= c.date <= ce_iso for c in state.clinics)


def copy_cycle_clinics(source: AppState, target: AppState, cycle_index: int) -> int:
    """Copy `source` clinics dated inside `cycle_index` into `target` (skip ids already present).

    Clinic fields, including `locked_assistants` and `cancelled`, are preserved verbatim; `source`
    is never mutated. Returns the number of clinics copied.
    """
    c_idx = int(cycle_index)
    if c_idx < 1:
        return 0
    cs, ce = cycle_date_range(c_idx)
    cs_iso, ce_iso = cs.isoformat(), ce.isoformat()
    existing = {c.id for c in target.clinics}
    copied = 0
    for clinic in source.clinics:
        if not (cs_iso <= clinic.date <= ce_iso) or clinic.id in existing:
            continue
        target.clinics.append(ClinicSession.from_dict(copy.deepcopy(clinic.to_dict())))
        existing.add(clinic.id)
        copied += 1
    return copied


def create_month_state_from_template(
    source: AppState,
    year: int,
    month: int,
    copy_weekday_pattern: bool = False,
    source_cycle_index: Optional[int] = None,
    default_template: Optional[dict] = None,
    default_leave_template: Optional[dict] = None,
    target_cycle_index: Optional[int] = None,
) -> AppState:
    """Create a fresh AppState for (year, month) inheriting doctor rules, roles, and active assistants."""
    doctor_rules = {k: DoctorRule.from_dict(v.to_dict()) for k, v in source.doctor_rules.items()}
    role_rules = _default_role_rules()
    assistants = {}
    for k, a in source.assistants.items():
        copied = Assistant.from_dict(a.to_dict(), schema_version=source.schema_version)
        copied.leave_locked = False
        copied.scheduled_off_dates = []
        copied.annual_leave_dates = []
        assistants[k] = copied

    carryover, src_ym, src_fp = compute_carryover_from_state(source, assistants=assistants)
    holidays = default_holidays_for_month(year, month)
    init_cycle = cycle_index_for_date(dt.date(int(year), int(month), 1))
    if init_cycle >= 1:
        holidays.update(default_holidays_for_cycle(init_cycle))
        holidays = dict(sorted(holidays.items()))

    new_state = AppState(
        year=year,
        month=month,
        is_demo_data=source.is_demo_data,
        is_trial_demo_data=source.is_trial_demo_data,
        pending_dates=[],
        confirmed_closed_dates=[],
        doctor_rules=doctor_rules,
        clinics=[],
        role_rules=role_rules,
        role_locks={},
        assistants=assistants,
        unavailabilities=[],
        weekly_off_locks={},
        counting_rules=copy.deepcopy(source.counting_rules),
        legacy_counter_records=[],
        last_result=None,
        prev_result=None,
        carryover_balance=carryover,
        carryover_source_ym=src_ym,
        carryover_source_fp=src_fp,
        holiday_dates=holidays,
        national_holidays=sorted(holidays.keys()),
        holiday_weekly_clinic_cap=min(HARD_HOLIDAY_WEEKLY_CLINIC_CAP, source.holiday_weekly_clinic_cap),
        holidays_confirmed=is_holiday_calendar_supported(year),
        schema_version=SCHEMA_VERSION,
        leader_pin=source.leader_pin,
    )

    target_cycles = list(
        dict.fromkeys(
            int(c)
            for c in (default_cycle_index_for_state(new_state), target_cycle_index)
            if c is not None and int(c) >= 1
        )
    )
    if copy_weekday_pattern:
        source_cycle = (
            source_cycle_index if source_cycle_index is not None else default_cycle_index_for_state(source)
        )
        if default_template and default_template.get("cycle_clinics") and target_cycles:
            for tc in target_cycles:
                apply_doctor_schedule_template_to_cycle(
                    new_state,
                    default_template,
                    tc,
                    replace_existing=True,
                )
        elif source_cycle >= 1 and target_cycles:
            source_start, source_end = cycle_date_range(source_cycle)
            seen_ids: set[str] = {c.id for c in new_state.clinics}
            for tc in target_cycles:
                target_start, _ = cycle_date_range(tc)
                offset = target_start - source_start
                for clinic in source.active_clinics():
                    source_date = dt.date.fromisoformat(clinic.date)
                    if not source_start <= source_date <= source_end:
                        continue
                    date_str = (source_date + offset).isoformat()
                    if not is_clinic_slot_allowed(date_str, clinic.period)[0]:
                        continue
                    cid = f"{date_str}_{clinic.period}_{clinic.doctor_code}"
                    if cid in seen_ids:
                        continue
                    seen_ids.add(cid)
                    copied = ClinicSession.from_dict(clinic.to_dict())
                    copied.date = date_str
                    copied.id = cid
                    copied.locked_assistants = []
                    new_state.clinics.append(copied)
        else:
            source_dates = {
                d for wk in default_target_week_keys(source) for d in week_workdates_mon_sat(wk)
            }
            target_dates = month_days(year, month)
            weekday_totals: dict[int, int] = {wd: 0 for wd in range(6)}
            for d_str in source_dates:
                weekday_totals[dt.date.fromisoformat(d_str).weekday()] += 1

            dp_counts: dict[tuple[str, int, str], int] = {}
            for c in source.active_clinics():
                wd = dt.date.fromisoformat(c.date).weekday()
                if c.date in source_dates:
                    key = (c.doctor_code, wd, c.period)
                    dp_counts[key] = dp_counts.get(key, 0) + 1

            for d_str in target_dates:
                wd = dt.date.fromisoformat(d_str).weekday()
                if wd >= 6:
                    continue
                denom = max(1, weekday_totals.get(wd, 1))
                for doc_code in source.active_doctor_codes():
                    if doc_code not in doctor_rules:
                        continue
                    rule = doctor_rules[doc_code]
                    for period in PERIODS:
                        cnt = dp_counts.get((doc_code, wd, period), 0)
                        if cnt * 2 >= denom and cnt > 0 and is_clinic_slot_allowed(d_str, period)[0]:
                            s_t, e_t = rule.get_period_times(d_str, period)
                            new_state.clinics.append(
                                ClinicSession(
                                    id=f"{d_str}_{period}_{doc_code}",
                                    date=d_str,
                                    period=period,
                                    doctor_code=doc_code,
                                    start_time=s_t,
                                    end_time=e_t,
                                    min_staff=rule.min_staff,
                                    desired_staff=rule.desired_staff,
                                    min_independent=rule.min_independent,
                                    designated_candidates=list(rule.designated_candidates),
                                    designated_min_count=rule.designated_min_count,
                                    preferred_assistants=list(rule.preferred_assistants),
                                )
                            )

    for leave_cycle in target_cycles:
        if _cycle_has_leave_or_locks(source, leave_cycle):
            copy_cycle_leave_and_locks(source, new_state, leave_cycle)
            if default_leave_template is not None:
                apply_assistant_leave_template_to_cycle(
                    new_state,
                    default_leave_template,
                    leave_cycle,
                    replace_existing=False,
                )
        elif default_leave_template is not None:
            apply_assistant_leave_template_to_cycle(
                new_state,
                default_leave_template,
                leave_cycle,
                replace_existing=True,
            )

    return new_state


def set_doctor_day_shifts(
    state: AppState,
    doctor_code: str,
    date_str: str,
    periods: set[str],
    *,
    pm_ik_shared: Optional[bool] = None,
) -> None:
    """Set exact active periods ('AM','PM','EVE') for (doctor_code, date_str); empty set = doctor leave."""
    doc = normalize_doctor_code(doctor_code)
    target_periods = {p for p in periods if p in PERIODS}
    for p in target_periods:
        validate_clinic_slot(date_str, p)
    if doc == "K" and pm_ik_shared is True and "PM" in target_periods:
        for c in state.clinics:
            if (not c.cancelled) and c.date == date_str and c.period == "PM" and c.doctor_code == "I":
                if c.locked_assistants:
                    raise ValueError(
                        "該日 Dr.I 午診已有鎖定助理，請先解除鎖定或移除 Dr.I 午診後再設為 I+K 共用診。"
                    )
    rule = state.doctor_rules.get(doc)
    had_any_before = any((not c.cancelled) and c.date == date_str for c in state.clinics)

    # Keep clinics for other doctors/dates; for matching (doc, date_str), keep only target_periods
    kept: list[ClinicSession] = []
    existing_periods: set[str] = set()
    for c in state.clinics:
        if doc == "K" and pm_ik_shared is True and "PM" in target_periods and c.date == date_str and c.period == "PM" and c.doctor_code == "I":
            continue
        if doc == "I" and "PM" in target_periods and c.date == date_str and c.period == "PM" and c.doctor_code == "K" and bool(getattr(c, "ik_shared", False)):
            c.ik_shared = False
        if c.doctor_code == doc and c.date == date_str:
            if c.period in target_periods:
                c.cancelled = False
                if pm_ik_shared is not None:
                    c.ik_shared = bool(pm_ik_shared) if c.period == "PM" else False
                kept.append(c)
                existing_periods.add(c.period)
        else:
            kept.append(c)

    for period in PERIODS:
        if period in target_periods and period not in existing_periods:
            if rule is not None:
                s_t, e_t = rule.get_period_times(date_str, period)
                min_s = rule.min_staff
                des_s = rule.desired_staff
                min_i = rule.min_independent
                des_cands = list(rule.designated_candidates)
                des_min = rule.designated_min_count
                prefs = list(rule.preferred_assistants)
            else:
                s_t, e_t = DEFAULT_PERIOD_TIMES[period]
                min_s, des_s, min_i = 2, 2, 1
                des_cands, des_min, prefs = [], 0, []

            kept.append(
                ClinicSession(
                    id=f"{date_str}_{period}_{doc}",
                    date=date_str,
                    period=period,
                    doctor_code=doc,
                    start_time=s_t,
                    end_time=e_t,
                    min_staff=min_s,
                    desired_staff=des_s,
                    min_independent=min_i,
                    designated_candidates=des_cands,
                    designated_min_count=des_min,
                    preferred_assistants=prefs,
                    ik_shared=bool(pm_ik_shared) if (pm_ik_shared is not None and period == "PM") else False,
                )
            )

    state.clinics = kept
    if target_periods:
        if date_str in state.pending_dates:
            state.pending_dates = [d for d in state.pending_dates if d != date_str]
        confirm_date_closed(state, date_str, False)
    elif had_any_before and not any((not c.cancelled) and c.date == date_str for c in state.clinics):
        confirm_date_closed(state, date_str, True)


def set_doctor_archived(state: AppState, code: str, archived: bool) -> None:
    """Hide/archive or restore a doctor while preserving historical records."""
    norm = normalize_doctor_code(code)
    rule = state.doctor_rules.get(norm)
    if rule is None:
        return
    rule.archived = bool(archived)
    if archived:
        rule.active = False


def set_assistant_archived(state: AppState, name: str, archived: bool) -> None:
    """Hide/archive or restore an assistant while preserving historical records."""
    asst = state.assistants.get(name)
    if asst is None:
        return
    asst.archived = bool(archived)
    if archived:
        asst.active = False


def delete_doctor_permanently(state: AppState, code: str) -> None:
    """Permanently delete a doctor rule, their clinics in current state, and assistant qualifications."""
    norm = normalize_doctor_code(code)
    state.doctor_rules.pop(norm, None)
    state.clinics = [c for c in state.clinics if c.doctor_code != norm]
    for asst in state.assistants.values():
        asst.qualified_doctors = [d for d in asst.qualified_doctors if d != norm]
        asst.preferred_doctors = [d for d in asst.preferred_doctors if d != norm]


def delete_assistant_permanently(state: AppState, name: str) -> None:
    """Permanently delete an assistant profile, their leaves, and their locks in current state."""
    state.assistants.pop(name, None)
    state.unavailabilities = [u for u in state.unavailabilities if u.assistant_name != name]
    for c in state.clinics:
        c.locked_assistants = [n for n in c.locked_assistants if n != name]
    for k in list(state.role_locks.keys()):
        state.role_locks[k] = [n for n in state.role_locks[k] if n != name]


def result_covers_full_month_formal(
    state: AppState,
    result: Union[dict[str, Any], Any],
    target_week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
) -> tuple[bool, str]:
    """Return (True, '') iff `result` is a formal-passed incumbent covering ALL weeks of `state`."""
    if not result:
        return (False, "尚未排班")
    res = result.to_dict() if hasattr(result, "to_dict") and not isinstance(result, dict) else result
    if not isinstance(res, dict):
        return (False, "排班結果格式無效")
    if not bool(res.get("has_incumbent", False)):
        return (False, "排班結果無可行配置（未產生實排班表）")
    if not bool(res.get("formal_passed", False)):
        return (False, "試排／診斷或未通過正式驗證之結果，不計入正式定案或年度實績")
    if res.get("shortfall_rows"):
        return (False, "排班結果仍有週診次不足（shortfall），不符合正式通過標準")

    required_weeks = (
        sorted({week_key_for_date(wk) for wk in target_week_keys})
        if target_week_keys is not None else default_target_week_keys(state)
    )
    if required_weeks:
        req_set = set(required_weeks)
        raw_tks = res.get("target_week_keys")
        if isinstance(raw_tks, list) and raw_tks:
            covered_wks = {week_key_for_date(str(k)) for k in raw_tks if str(k).strip()}
        else:
            covered_wks = {
                week_key_for_date(str(r.get("week_key")))
                for r in (res.get("weekly_quota_rows") or [])
                if isinstance(r, dict) and r.get("week_key") and bool(r.get("data_complete", False))
            }
        missing_wks = sorted(req_set - covered_wks)
        if missing_wks:
            labels = "、".join(format_week_label(wk) for wk in missing_wks[:3])
            return (False, f"正式結果僅涵蓋部分週次，尚缺：{labels}")

        blockers = formal_blocking_reasons(state, week_keys=required_weeks)
        if blockers:
            return (False, f"正式前提尚未齊備：{blockers[0]}")

        active_reg = [a for a in state.active_assistants() if not a.is_trainee]
        active_reg_by_name = {a.name: a for a in active_reg}
        quota_rows = res.get("weekly_quota_rows") or []
        if active_reg and not quota_rows:
            return (False, "正式結果缺少各週助理診次配額明細（weekly_quota_rows）")

        if active_reg:
            in_scope_by_key: dict[tuple[str, str], dict[str, Any]] = {}
            for r in quota_rows:
                if not isinstance(r, dict) or not r.get("week_key"):
                    continue
                wk_norm = week_key_for_date(str(r.get("week_key")))
                if wk_norm not in req_set:
                    continue
                aname = str(r.get("assistant_name") or "").strip()
                if not aname:
                    return (False, f"週次 {wk_norm} 配額明細缺少助理姓名")
                pair = (aname, wk_norm)
                if pair in in_scope_by_key:
                    return (False, f"週次配額明細重複：{aname} @ {wk_norm}")
                in_scope_by_key[pair] = r

            allow_proviso_11 = bool(
                (state.counting_rules or {}).get("allow_surplus_11_proviso", True)
            )
            for wk in required_weeks:
                for aname, asst_obj in active_reg_by_name.items():
                    r = in_scope_by_key.get((aname, wk))
                    if r is None:
                        return (False, f"正式結果缺少助理 {aname} 於 {format_week_label(wk)} 的週配額明細")
                    quota = compute_assistant_week_quota(state, asst_obj, wk, adjacent_states=adjacent_states)
                    if not bool(r.get("data_complete", False)) or not quota.data_complete:
                        return (False, f"週次 {r.get('week_label') or wk} 資料未齊")
                    if "required_clinics" not in r or "actual_clinics" not in r:
                        return (False, f"助理 {aname} 於 {format_week_label(wk)} 缺少應排／實排診數欄位")
                    row_req = int(r["required_clinics"])
                    if row_req != quota.required_clinics:
                        return (False, f"助理 {aname} 週應排診數（{row_req}）與最新規則（{quota.required_clinics}）不一致")
                    actual_val = int(r["actual_clinics"])
                    delta_val = actual_val - quota.required_clinics
                    if "delta" in r and int(r["delta"]) != delta_val:
                        return (False, f"助理 {aname} 週診次差額欄位異常（{r.get('delta')} != {delta_val}）")
                    proviso_ok = (
                        allow_proviso_11
                        and bool(r.get("proviso_11_applied", False))
                        and quota.required_clinics == HARD_WEEKLY_CLINIC_CAP
                        and quota.annual_leave_days == 0
                        and quota.holiday_credit == 0
                        and actual_val == HARD_WEEKLY_CLINIC_CAP - 1
                        and delta_val == -1
                    )
                    upper_cap_ok = (
                        is_capped_upper_bound_assistant(asst_obj)
                        and 0 <= actual_val <= quota.required_clinics
                    )
                    if delta_val != 0 and not proviso_ok and not upper_cap_ok:
                        return (False, f"助理 {aname} 週診次差額不為 0")

    return (True, "")


def finalize_month_state(
    state: AppState,
    now: Optional[dt.datetime] = None,
    require_formal_result: bool = True,
    adjacent_states: Optional[list[AppState]] = None,
) -> None:
    """Mark a month's schedule as finalized/locked so past months cannot be accidentally altered."""
    if require_formal_result:
        result = state.last_result
        by_cycle = dict(state.cycle_results)
        if by_cycle and isinstance(result, dict):
            result_weeks = result.get("target_week_keys") or []
            if result_weeks and result_weeks == weeks_in_cycle(cycle_index_for_date(result_weeks[0])):
                by_cycle[result_weeks[0]] = result
        required_cycles = {
            cycle_index_for_date(c.date) for c in state.active_clinics()
            if is_clinic_slot_allowed(c.date, c.period)[0]
        }
        if by_cycle and required_cycles and min(required_cycles) >= 1:
            checks = [
                (by_cycle.get(weeks[0]), weeks)
                for weeks in (weeks_in_cycle(cycle) for cycle in sorted(required_cycles))
            ]
        else:
            checks = [(result, default_target_week_keys(state))]
        for res, weeks in checks:
            if not isinstance(res, dict):
                raise ValueError("各有開診的週期須完成正式排班後才可定案鎖死。")
            freshness, fresh_reason = check_result_freshness(
                state, res, adjacent_states=adjacent_states
            )
            if freshness != "fresh":
                raise ValueError(f"無法定案（{fresh_reason}），請先重新執行正式排班。")
            covers_ok, covers_reason = result_covers_full_month_formal(
                state, res, weeks, adjacent_states=adjacent_states
            )
            if not covers_ok:
                raise ValueError(f"無法定案（{covers_reason}）。")
    ts = (now or dt.datetime.now()).isoformat(timespec="seconds")
    state.finalized = True
    if not state.finalized_at:
        state.finalized_at = ts


def auto_finalize_past_months(
    state_dir: Union[str, Path],
    today: Optional[dt.date] = None,
) -> list[tuple[int, int]]:
    """Automatically finalize past months strictly before (today.year, today.month) ONLY when formally valid."""
    ref = today or dt.date.today()
    cur_ym = (ref.year, ref.month)
    newly_finalized: list[tuple[int, int]] = []
    root = Path(state_dir)
    if not root.exists():
        return newly_finalized

    saved_months = list_saved_months(root)
    loaded_by_ym: dict[tuple[int, int], AppState] = {}
    for y, m in saved_months:
        p = state_path_for_month(root, y, m)
        if not p.exists():
            continue
        try:
            loaded_by_ym[(y, m)] = load_state(str(p))
        except Exception:
            continue

    for y, m in saved_months:
        if (y, m) >= cur_ym:
            continue
        st = loaded_by_ym.get((y, m))
        if st is None or st.finalized:
            continue
        if any(
            cycle_index_for_date(c.date) >= 1 and cycle_date_range(cycle_index_for_date(c.date))[1] >= ref
            for c in st.active_clinics()
        ):
            continue
        p = state_path_for_month(root, y, m)
        prev_ym = (y - 1, 12) if m == 1 else (y, m - 1)
        next_ym = (y + 1, 1) if m == 12 else (y, m + 1)
        adj_states = [loaded_by_ym[k] for k in (prev_ym, next_ym) if k in loaded_by_ym]
        try:
            finalize_month_state(st, require_formal_result=True, adjacent_states=adj_states)
        except ValueError:
            continue
        save_state(st, str(p))
        newly_finalized.append((y, m))
    return newly_finalized


# ---------------------------------------------------------------------------
# Phase 1: Completeness, Leave Sync, Weekly 12 Quota, Validation & Import
# ---------------------------------------------------------------------------


def sync_national_holidays(state: AppState) -> list[str]:
    """Keep `state.national_holidays` and `state.holiday_dates` synchronized and deduplicated."""
    merged = sorted(
        {_require_iso_date(str(d), "holiday_dates") for d in state.holiday_dates.keys()}
        | {_require_iso_date(str(d), "national_holidays") for d in state.national_holidays}
    )
    for d in merged:
        if d not in state.holiday_dates or not str(state.holiday_dates[d]).strip():
            state.holiday_dates[d] = TAIWAN_NATIONAL_HOLIDAYS.get(d, "國定假日")
    state.holiday_dates = {d: state.holiday_dates[d] for d in merged}
    state.national_holidays = list(merged)
    return list(state.national_holidays)


def set_national_holiday(
    state: AppState,
    date_str: Union[dt.date, str],
    is_holiday: bool,
    label: str = "",
) -> None:
    """Mark or unmark a national holiday on both `holiday_dates` and `national_holidays`."""
    d_iso = _coerce_date(date_str).isoformat()
    if is_holiday:
        lbl = label.strip() or state.holiday_dates.get(d_iso) or TAIWAN_NATIONAL_HOLIDAYS.get(d_iso, "國定假日")
        state.holiday_dates[d_iso] = lbl
        if d_iso not in state.national_holidays:
            state.national_holidays.append(d_iso)
    else:
        state.holiday_dates.pop(d_iso, None)
        state.national_holidays = [d for d in state.national_holidays if d != d_iso]
    sync_national_holidays(state)


def confirm_date_closed(
    state: AppState,
    date_str: Union[dt.date, str],
    closed: bool = True,
) -> None:
    """Mark a date as 'confirmed_closed' (已確認無診) or revert it."""
    d_iso = _coerce_date(date_str).isoformat()
    if closed:
        if d_iso not in state.confirmed_closed_dates:
            state.confirmed_closed_dates.append(d_iso)
            state.confirmed_closed_dates.sort()
        state.pending_dates = [d for d in state.pending_dates if d != d_iso]
    else:
        state.confirmed_closed_dates = [d for d in state.confirmed_closed_dates if d != d_iso]


def date_data_status(state: AppState, date_str: Union[dt.date, str]) -> str:
    """Return 'sunday_closed' | 'has_clinics' | 'confirmed_closed' | 'unprovided'."""
    d_obj = _coerce_date(date_str)
    if d_obj.weekday() == 6:
        return "sunday_closed"
    d_iso = d_obj.isoformat()
    day_clinics = [c for c in state.clinics if c.date == d_iso]
    if any(not c.cancelled for c in day_clinics):
        return "has_clinics"
    if d_iso in state.confirmed_closed_dates:
        return "confirmed_closed"
    if d_iso in state.pending_dates:
        return "unprovided"
    if day_clinics and all(c.cancelled for c in day_clinics):
        return "confirmed_closed"
    return "unprovided"


def is_week_data_complete(
    state: AppState,
    week_key: Union[dt.date, str],
) -> tuple[bool, list[str]]:
    """Check Mon-Sat dates in the Sun-Sat week `week_key`. Returns (is_complete, missing_dates)."""
    missing: list[str] = []
    for d_iso in week_workdates_mon_sat(week_key):
        if date_data_status(state, d_iso) == "unprovided":
            missing.append(d_iso)
    return (len(missing) == 0, missing)


def set_assistant_scheduled_off(
    assistant: Assistant,
    date_str: Union[dt.date, str],
    enabled: bool = True,
) -> None:
    """Add or remove a purple 排休 date on `assistant` (deduplicated & sorted)."""
    d_iso = _coerce_date(date_str).isoformat()
    dates = set(assistant.scheduled_off_dates)
    if enabled:
        dates.add(d_iso)
    else:
        dates.discard(d_iso)
    assistant.scheduled_off_dates = sorted(dates)


def set_assistant_annual_leave(
    assistant: Assistant,
    date_str: Union[dt.date, str],
    enabled: bool = True,
) -> None:
    """Add or remove a red 特休 date on `assistant` (deduplicated & sorted)."""
    d_iso = _coerce_date(date_str).isoformat()
    dates = set(assistant.annual_leave_dates)
    if enabled:
        dates.add(d_iso)
    else:
        dates.discard(d_iso)
    assistant.annual_leave_dates = sorted(dates)


def is_assistant_off_on_date(
    state: AppState,
    assistant_name: str,
    date_str: Union[dt.date, str],
) -> bool:
    """Return True if `assistant_name` has 排休, 特休, or ALL_DAY unavailability on `date_str`."""
    d_iso = _coerce_date(date_str).isoformat()
    asst = state.assistants.get(assistant_name)
    if asst is not None:
        if d_iso in asst.scheduled_off_dates or d_iso in asst.annual_leave_dates:
            return True
    for u in state.unavailabilities:
        if u.assistant_name == assistant_name and u.date == d_iso and u.scope == "ALL_DAY":
            return True
    return False


def is_week_locked(state: AppState, week_key: Union[dt.date, str]) -> bool:
    """Return True iff weekly_off_locks marks `week_key` as locked."""
    wk = week_key_for_date(week_key)
    return bool(state.weekly_off_locks.get(wk, False))


def set_week_locked(
    state: AppState,
    week_key: Union[dt.date, str],
    locked: bool = True,
) -> None:
    """Lock or unlock a Sun-Sat week's 排休 configuration."""
    wk = week_key_for_date(week_key)
    state.weekly_off_locks[wk] = bool(locked)


def assistant_cycle_off_progress(
    state: AppState,
    assistant: Assistant,
    cycle_index: int,
) -> tuple[int, int, list[str]]:
    """Return `(completed_weeks, total_weeks, missing_week_keys)` of 排休 for `assistant` in 4-week cycle."""
    cyc_weeks = weeks_in_cycle(int(cycle_index))
    missing = [wk for wk in cyc_weeks if assistant_week_off_status(state, assistant, wk) == "missing"]
    return (len(cyc_weeks) - len(missing), len(cyc_weeks), missing)


def assistant_week_off_status(state: AppState, assistant: Assistant, week_key: Union[dt.date, str]) -> str:
    """Return the weekly 排休 completion status for `assistant` in `week_key`.

    One of: "scheduled" (has a Mon–Sat 排休), "full_annual" (whole Mon–Sat 特休),
    "no_off" (特例不排休 override), or "missing". Anything but "missing" counts as complete.
    """
    wk = week_key_for_date(week_key)
    mon_sat = set(week_workdates_mon_sat(wk))
    if mon_sat & set(assistant.scheduled_off_dates):
        return "scheduled"
    if mon_sat.issubset(set(assistant.annual_leave_dates)):
        return "full_annual"
    if is_assistant_week_no_off(state, assistant.name, wk):
        return "no_off"
    return "missing"


def verify_assistant_pin(state: AppState, assistant_name: str, entered_pin: str) -> bool:
    """Return True iff `assistant_name` exists and `entered_pin` matches its 4-digit PIN."""
    asst = state.assistants.get(assistant_name)
    if asst is None or not isinstance(entered_pin, str):
        return False
    return entered_pin.strip() == asst.pin


def verify_leader_pin(state: AppState, entered_pin: str) -> bool:
    """Return True iff `entered_pin` matches `state.leader_pin` (8-digit PIN)."""
    if not isinstance(entered_pin, str):
        return False
    return entered_pin.strip() == state.leader_pin


def is_assistant_cycle_locked(
    state: AppState,
    assistant_name: str,
    cycle_index: int,
) -> bool:
    """Return True iff `assistant_name` is locked for 4-week `cycle_index` (individually or team-wide)."""
    c_idx = int(cycle_index)
    if c_idx in (state.assistant_cycle_locks.get(assistant_name) or []):
        return True
    cyc_weeks = weeks_in_cycle(c_idx)
    return bool(cyc_weeks) and all(is_week_locked(state, wk) for wk in cyc_weeks)


def set_assistant_cycle_locked(
    state: AppState,
    assistant_name: str,
    cycle_index: int,
    locked: bool = True,
) -> bool:
    """Lock or unlock `assistant_name` for 4-week `cycle_index`; auto-locks/unlocks team weeks cleanly."""
    c_idx = int(cycle_index)
    cyc_weeks = weeks_in_cycle(c_idx)
    reg_names = [a.name for a in state.active_assistants() if not a.is_trainee]

    if locked:
        cur = set(state.assistant_cycle_locks.get(assistant_name) or [])
        cur.add(c_idx)
        state.assistant_cycle_locks[assistant_name] = sorted(c for c in cur if c >= 1)
        if assistant_name in state.assistants:
            state.assistants[assistant_name].leave_locked = True
        if reg_names and all(c_idx in (state.assistant_cycle_locks.get(n) or []) for n in reg_names):
            for wk in cyc_weeks:
                set_week_locked(state, wk, True)
    else:
        if cyc_weeks and all(is_week_locked(state, wk) for wk in cyc_weeks):
            for other in reg_names:
                if other != assistant_name:
                    o_cur = set(state.assistant_cycle_locks.get(other) or [])
                    o_cur.add(c_idx)
                    state.assistant_cycle_locks[other] = sorted(c for c in o_cur if c >= 1)
        cur = [c for c in (state.assistant_cycle_locks.get(assistant_name) or []) if c != c_idx]
        if cur:
            state.assistant_cycle_locks[assistant_name] = sorted(cur)
        else:
            state.assistant_cycle_locks.pop(assistant_name, None)
        if assistant_name in state.assistants:
            state.assistants[assistant_name].leave_locked = bool(
                state.assistant_cycle_locks.get(assistant_name)
            )
        for wk in cyc_weeks:
            set_week_locked(state, wk, False)

    return is_assistant_cycle_locked(state, assistant_name, c_idx)


def load_demo_leave_data(
    state: AppState, target_week_keys: Optional[Iterable[str]] = None
) -> dict[str, Any]:
    """Populate trial demo leave within the selected four-week cycle."""
    target_weeks = list(target_week_keys) if target_week_keys is not None else default_target_week_keys(state)
    clear_demo_leave_data(state, target_weeks)
    active = [a for a in state.active_assistants() if not a.is_trainee]
    sched_count = 0
    annual_count = 0

    for idx, asst in enumerate(active):
        for w_i, wk in enumerate(target_weeks):
            workdays = week_workdates_mon_sat(wk)
            if asst.name == "Aria" and wk == "2027-01-10":
                # Aria: Mon 1/11 排休, Wed 1/13 & Thu 1/14 特休
                set_assistant_scheduled_off(asst, "2027-01-11", True)
                set_assistant_annual_leave(asst, "2027-01-13", True)
                set_assistant_annual_leave(asst, "2027-01-14", True)
                sched_count += 1
                annual_count += 2
            elif asst.name == "Mia" and wk == "2027-01-10":
                # Mia: Fri 1/15 排休
                set_assistant_scheduled_off(asst, "2027-01-15", True)
                sched_count += 1
            else:
                pick = workdays[(idx + w_i) % len(workdays)]
                set_assistant_scheduled_off(asst, pick, True)
                sched_count += 1

    state.is_trial_demo_data = True
    return {
        "assistants_updated": len(active),
        "scheduled_off_count": sched_count,
        "annual_leave_count": annual_count,
        "weeks": target_weeks,
    }


def clear_demo_leave_data(
    state: AppState, target_week_keys: Optional[Iterable[str]] = None
) -> int:
    """Clear demo leaves and locks for the selected weeks."""
    weeks = set(target_week_keys) if target_week_keys is not None else set(default_target_week_keys(state))
    cycles = {cycle_index_for_date(wk) for wk in weeks}
    dates = {d for wk in weeks for d in week_dates_sun_sat(wk)}
    cleared = 0
    for asst in state.assistants.values():
        leave_count = len(asst.scheduled_off_dates) + len(asst.annual_leave_dates)
        asst.scheduled_off_dates = [d for d in asst.scheduled_off_dates if d not in dates]
        asst.annual_leave_dates = [d for d in asst.annual_leave_dates if d not in dates]
        cleared += leave_count - len(asst.scheduled_off_dates) - len(asst.annual_leave_dates)
        asst.leave_locked = False
    state.weekly_off_locks = {wk: val for wk, val in state.weekly_off_locks.items() if wk not in weeks}
    state.assistant_cycle_locks = {
        name: sorted(set(locks) - cycles)
        for name, locks in state.assistant_cycle_locks.items()
        if set(locks) - cycles
    }
    before = len(state.unavailabilities)
    state.unavailabilities = [u for u in state.unavailabilities if not (u.is_test_preset and u.date in dates)]
    cleared += before - len(state.unavailabilities)
    state.is_trial_demo_data = state.is_trial_demo_data and any(
        asst.scheduled_off_dates or asst.annual_leave_dates for asst in state.assistants.values()
    )
    return cleared


@dataclass
class WeekQuota:
    assistant_name: str
    week_key: str
    week_start: str
    week_end: str
    cycle_index: int
    week_in_cycle: int
    scheduled_off_dates: list[str]
    annual_leave_dates: list[str]
    annual_leave_days: int
    annual_credit: int
    national_holiday_dates: list[str]
    has_national_holiday: bool
    holiday_credit: int
    raw_target: int
    required_clinics: int
    negative_target: bool
    is_locked: bool
    data_complete: bool
    missing_dates: list[str]
    formula_text: str
    is_full_week_annual_leave: bool = False
    base_target: int = HARD_WEEKLY_CLINIC_CAP
    no_off_override: bool = False

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        return asdict(self)


def is_assistant_week_no_off(
    state: AppState,
    assistant_name: str,
    week_key: Union[dt.date, str],
) -> bool:
    """Return True if `assistant_name` is explicitly marked to work without a weekly off in `week_key`."""
    wk = week_key_for_date(week_key)
    return wk in (state.weekly_no_off_overrides or {}).get(assistant_name, [])


def set_assistant_week_no_off(
    state: AppState,
    assistant_name: str,
    week_key: Union[dt.date, str],
    enabled: bool,
) -> None:
    """Enable/disable special no-off 6-workday allowance for `(assistant_name, week_key)`."""
    wk = week_key_for_date(week_key)
    cur = list((state.weekly_no_off_overrides or {}).get(assistant_name, []))
    if enabled:
        if wk not in cur:
            cur.append(wk)
        state.weekly_no_off_overrides[assistant_name] = sorted(set(cur))
        asst = state.assistants.get(assistant_name)
        if asst is not None:
            for d_str in week_workdates_mon_sat(wk):
                if d_str in asst.scheduled_off_dates:
                    set_assistant_scheduled_off(asst, d_str, False)
    else:
        nxt = [w for w in cur if w != wk]
        if nxt:
            state.weekly_no_off_overrides[assistant_name] = sorted(set(nxt))
        else:
            state.weekly_no_off_overrides.pop(assistant_name, None)


def max_work_days_for_week(
    state: AppState,
    assistant: Assistant,
    week_key: Union[dt.date, str],
) -> int:
    """Max working Mon-Sat days in `week_key`: 6 - annual when no-off override enabled, else 5 - annual."""
    mon_sat = set(week_workdates_mon_sat(week_key))
    annual_mon_sat = len({d for d in assistant.annual_leave_dates if d in mon_sat})
    base_days = 6 if is_assistant_week_no_off(state, assistant.name, week_key) else 5
    return max(0, base_days - annual_mon_sat)


def resolve_holidays_for_week(
    state: AppState,
    week_key: Union[dt.date, str],
    adjacent_states: Optional[list[AppState]] = None,
) -> dict[str, str]:
    """Resolve national holidays in Sun-Sat `week_key` symmetrically across current & adjacent months."""
    sync_national_holidays(state)
    adj_by_ym: dict[tuple[int, int], AppState] = {}
    for adj in (adjacent_states or []):
        sync_national_holidays(adj)
        adj_by_ym[(adj.year, adj.month)] = adj

    wk_dates = week_dates_sun_sat(week_key)
    week_touches_state_month = any(
        (dt.date.fromisoformat(ds).year, dt.date.fromisoformat(ds).month) == (state.year, state.month)
        for ds in wk_dates
    )
    resolved: dict[str, str] = {}
    for d_str in wk_dates:
        d_obj = dt.date.fromisoformat(d_str)
        ym = (d_obj.year, d_obj.month)
        hol_lbl: Optional[str] = None
        if ym == (state.year, state.month):
            hol_lbl = state.holiday_dates.get(d_str)
        elif ym in adj_by_ym:
            hol_lbl = adj_by_ym[ym].holiday_dates.get(d_str)
        elif d_str in state.holiday_dates:
            hol_lbl = state.holiday_dates.get(d_str)
        elif week_touches_state_month and is_holiday_calendar_supported(d_obj.year):
            hol_lbl = TAIWAN_NATIONAL_HOLIDAYS.get(d_str)
        if hol_lbl is not None:
            resolved[d_str] = str(hol_lbl or "國定假日").strip()
    return resolved


def is_capped_upper_bound_assistant(asst: Assistant) -> bool:
    """Return True for non-evening assistants with a reduced weekly cap (<12, e.g. Ruby/Lily cap 10)."""
    return (
        (not asst.is_trainee)
        and (not asst.can_evening)
        and (0 < int(asst.weekly_target_clinics) < HARD_WEEKLY_CLINIC_CAP)
    )


def compute_assistant_week_quota(
    state: AppState,
    assistant: Union[Assistant, str],
    week_key: Union[dt.date, str],
    adjacent_states: Optional[list[AppState]] = None,
) -> WeekQuota:
    """Compute Weekly-12 quota & leave breakdown for `assistant` in Sun-Sat `week_key`."""
    if isinstance(assistant, str):
        if assistant not in state.assistants:
            raise KeyError(f"找不到助理：{assistant}")
        asst = state.assistants[assistant]
    else:
        asst = assistant

    ws_date = week_start_sunday(week_key)
    we_date = week_end_saturday(ws_date)
    wk = ws_date.isoformat()
    we = we_date.isoformat()
    c_idx = cycle_index_for_date(ws_date)
    w_in_c = week_in_cycle_for_date(ws_date)

    sched_dates = sorted({d for d in asst.scheduled_off_dates if wk <= d <= we})
    annual_dates = sorted({d for d in asst.annual_leave_dates if wk <= d <= we})
    annual_days = len(annual_dates)
    annual_credit = ANNUAL_LEAVE_CLINIC_CREDIT * annual_days
    mon_sat_set = set(week_workdates_mon_sat(wk))
    is_full_week_annual = mon_sat_set.issubset(set(annual_dates))

    hol_map = resolve_holidays_for_week(state, wk, adjacent_states=adjacent_states)
    hol_dates = sorted(hol_map.keys())
    has_hol = len(hol_dates) > 0
    holiday_credit = 2 * len(hol_dates)  # Cumulative 2 credits per national holiday in the week

    if asst.is_trainee:
        data_complete, missing_dates = is_week_data_complete(state, wk)
        locked = is_week_locked(state, wk)
        return WeekQuota(
            assistant_name=asst.name,
            week_key=wk,
            week_start=wk,
            week_end=we,
            cycle_index=c_idx,
            week_in_cycle=w_in_c,
            scheduled_off_dates=sched_dates,
            annual_leave_dates=annual_dates,
            annual_leave_days=annual_days,
            annual_credit=0,
            national_holiday_dates=hol_dates,
            has_national_holiday=has_hol,
            holiday_credit=0,
            raw_target=0,
            required_clinics=0,
            negative_target=False,
            is_locked=locked,
            data_complete=data_complete,
            missing_dates=missing_dates,
            formula_text="見習／值日生（不計入正式跟診每週 12 診）",
            is_full_week_annual_leave=False,
            base_target=0,
        )

    base_target = min(HARD_WEEKLY_CLINIC_CAP, max(0, int(asst.weekly_target_clinics)))
    raw_target = base_target - annual_credit - holiday_credit
    required_clinics = max(0, raw_target)
    negative_target = (raw_target < 0) and (annual_days > 0)
    no_off = is_assistant_week_no_off(state, asst.name, wk)

    data_complete, missing_dates = is_week_data_complete(state, wk)
    locked = is_week_locked(state, wk)

    parts = [f"{base_target}"]
    if annual_credit > 0:
        parts.append(f"特休折抵 {annual_credit}（{annual_days}天×2）")
    else:
        parts.append("特休 0")
    if holiday_credit > 0:
        parts.append(f"國假折抵 {holiday_credit}（{len(hol_dates)}天×2）")
    else:
        parts.append("國假 0")
    formula = f"{' − '.join(parts)} ＝ 應排 {required_clinics} 診"
    if negative_target:
        formula += f"（原始目標 {raw_target} < 0，歸 0 不排診，請人工確認）"
    elif is_full_week_annual:
        formula += "（整週特休 0 診）"
    elif no_off:
        formula += "（特例不排休：可上 6 天／三診×2，上限 +2 診）"

    return WeekQuota(
        assistant_name=asst.name,
        week_key=wk,
        week_start=wk,
        week_end=we,
        cycle_index=c_idx,
        week_in_cycle=w_in_c,
        scheduled_off_dates=sched_dates,
        annual_leave_dates=annual_dates,
        annual_leave_days=annual_days,
        annual_credit=annual_credit,
        national_holiday_dates=hol_dates,
        has_national_holiday=has_hol,
        holiday_credit=holiday_credit,
        raw_target=raw_target,
        required_clinics=required_clinics,
        negative_target=negative_target,
        is_locked=locked,
        data_complete=data_complete,
        missing_dates=missing_dates,
        formula_text=formula,
        is_full_week_annual_leave=is_full_week_annual,
        base_target=base_target,
        no_off_override=no_off,
    )


def default_cycle_index_for_ym(year: int, month: int) -> int:
    """Return the canonical 4-week cycle index containing day 1 of `(year, month)`."""
    return cycle_index_for_date(dt.date(int(year), int(month), 1))


def default_cycle_index_for_state(state: AppState) -> int:
    """Return the canonical 4-week cycle index containing day 1 of `state`."""
    return default_cycle_index_for_ym(state.year, state.month)


def default_target_week_keys(state: AppState) -> list[str]:
    """Return the 4 Sun-Sat week keys of `state`'s cycle (falling back to clinic weeks for out-of-cycle fixtures)."""
    cyc_wks = weeks_in_cycle(default_cycle_index_for_state(state))
    cyc_set = set(cyc_wks)
    active_non_sun_weeks = sorted(
        {
            week_key_for_date(c.date)
            for c in state.clinics
            if not c.cancelled and dt.date.fromisoformat(c.date).weekday() < 6
        }
    )
    if active_non_sun_weeks and not (set(active_non_sun_weeks) & cyc_set):
        return active_non_sun_weeks
    return cyc_wks


_default_target_week_keys = default_target_week_keys


def find_missing_weekly_offs(
    state: AppState,
    week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> list[dict[str, Any]]:
    """Return list of {assistant_name, week_key, week_label, reason} lacking Mon-Sat 排休."""
    targets = (
        sorted({week_key_for_date(wk) for wk in week_keys})
        if week_keys is not None
        else _default_target_week_keys(state)
    )
    missing: list[dict[str, Any]] = []
    for wk in targets:
        mon_sat = set(week_workdates_mon_sat(wk))
        lbl = format_week_label(wk)
        for asst in state.active_assistants():
            if asst.is_trainee:
                continue
            is_full_week_annual = mon_sat.issubset(set(asst.annual_leave_dates))
            has_off = any(d in mon_sat for d in asst.scheduled_off_dates)
            if not has_off and not is_full_week_annual and not is_assistant_week_no_off(state, asst.name, wk):
                missing.append(
                    {
                        "assistant_name": asst.name,
                        "week_key": wk,
                        "week_label": lbl,
                        "reason": f"{asst.name} 於 {lbl} 尚未選擇排休日",
                    }
                )
    return missing


def find_unlocked_weekly_offs(
    state: AppState,
    week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> list[dict[str, Any]]:
    """Return list of {week_key, week_label, reason} where weekly_off_locks is not True."""
    targets = (
        sorted({week_key_for_date(wk) for wk in week_keys})
        if week_keys is not None
        else _default_target_week_keys(state)
    )
    unlocked: list[dict[str, Any]] = []
    for wk in targets:
        if not is_week_locked(state, wk):
            lbl = format_week_label(wk)
            unlocked.append(
                {
                    "week_key": wk,
                    "week_label": lbl,
                    "reason": f"{lbl} 排休尚未鎖定",
                }
            )
    return unlocked


COUNTING_RULE_CONFIRM_LABELS: dict[str, str] = {
    "handoff_1630_confirmed": "16:30 同午班交接計診口徑（分開算兩診／合併算一診）",
    "require_min_one_clinic_on_available_day_confirmed": "無排假可排日是否至少排一診",
    "holiday_open_policy_confirmed": "國定假日開診／休診與同日請假規範",
    "whole_week_leave_policy_confirmed": "整週請假與特殊出勤條件例外",
}


def unconfirmed_counting_rules(state: AppState) -> list[dict[str, str]]:
    """Return [{key, label}] for counting/policy rules not yet confirmed."""
    cr = _normalize_counting_rules(state.counting_rules)
    return [
        {"key": key, "label": label}
        for key, label in COUNTING_RULE_CONFIRM_LABELS.items()
        if not bool(cr.get(key, False))
    ]


def are_counting_rules_confirmed(state: AppState) -> bool:
    """Return True iff all counting/policy confirmation flags in state.counting_rules are True."""
    return len(unconfirmed_counting_rules(state)) == 0


@dataclass
class ValidationIssue:
    code: str
    severity: str       # "error" | "warning"
    status_tag: str     # "資料待確認" | "尚未完成" | "資料未齊"
    message: str
    assistant_name: str = ""
    week_key: str = ""
    date: str = ""

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScheduleValidationResult:
    is_valid: bool
    can_trial_solve: bool
    pending_confirmation_issues: list[ValidationIssue] = field(default_factory=list)
    missing_weekly_offs: list[dict[str, Any]] = field(default_factory=list)
    excess_weekly_offs: list[dict[str, Any]] = field(default_factory=list)
    unlocked_weeks: list[dict[str, Any]] = field(default_factory=list)
    incomplete_weeks: list[dict[str, Any]] = field(default_factory=list)
    unconfirmed_counting_rules: list[dict[str, str]] = field(default_factory=list)
    issues: list[ValidationIssue] = field(default_factory=list)

    def to_dict(self, *, copy_nested: bool = True) -> dict[str, Any]:
        return {
            "is_valid": self.is_valid,
            "can_trial_solve": self.can_trial_solve,
            "pending_confirmation_issues": [i.to_dict() for i in self.pending_confirmation_issues],
            "missing_weekly_offs": list(self.missing_weekly_offs),
            "excess_weekly_offs": list(self.excess_weekly_offs),
            "unlocked_weeks": list(self.unlocked_weeks),
            "incomplete_weeks": list(self.incomplete_weeks),
            "unconfirmed_counting_rules": list(self.unconfirmed_counting_rules),
            "issues": [i.to_dict() for i in self.issues],
        }


def validate_schedule_inputs(
    state: AppState,
    week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
    adjacent_states: Optional[list[AppState]] = None,
) -> ScheduleValidationResult:
    """Validate leaves, closed-day conflicts, negative targets, 1-per-week 排休, locks, completeness & counting rules."""
    targets = (
        sorted({week_key_for_date(wk) for wk in week_keys})
        if week_keys is not None
        else _default_target_week_keys(state)
    )
    target_set = set(targets)
    in_scope_dates: Optional[set[str]] = None
    if week_keys is not None:
        in_scope_dates = {d for wk in targets for d in week_dates_sun_sat(wk)}

    pending_issues: list[ValidationIssue] = []
    excess_weekly_offs: list[dict[str, Any]] = []
    all_issues: list[ValidationIssue] = []

    for asst in state.active_assistants():
        if asst.is_trainee:
            continue
        sched_set = set(asst.scheduled_off_dates)
        annual_set = set(asst.annual_leave_dates)

        # 1. Same person having both 排休 & 特休 on the same day -> 資料待確認
        both_dates = sorted(sched_set & annual_set)
        for d_iso in both_dates:
            if in_scope_dates is not None and d_iso not in in_scope_dates:
                continue
            issue = ValidationIssue(
                code="CONFLICTING_LEAVE_TYPES",
                severity="error",
                status_tag="資料待確認",
                message=f"資料待確認：{asst.name} 在 {d_iso} 同時標記了「排休」與「特休」",
                assistant_name=asst.name,
                week_key=week_key_for_date(d_iso),
                date=d_iso,
            )
            pending_issues.append(issue)
            all_issues.append(issue)

        # 2. 特休 on Sunday or confirmed closed day -> 資料待確認
        for d_iso in sorted(annual_set):
            if in_scope_dates is not None and d_iso not in in_scope_dates:
                continue
            d_status = date_data_status(state, d_iso)
            if dt.date.fromisoformat(d_iso).weekday() == 6 or d_status in ("sunday_closed", "confirmed_closed"):
                reason = "週日固定休診日" if dt.date.fromisoformat(d_iso).weekday() == 6 else "已確認休診日"
                issue = ValidationIssue(
                    code="ANNUAL_LEAVE_ON_CLOSED_DAY",
                    severity="error",
                    status_tag="資料待確認",
                    message=f"資料待確認：{asst.name} 的「特休」落在 {d_iso}（{reason}）",
                    assistant_name=asst.name,
                    week_key=week_key_for_date(d_iso),
                    date=d_iso,
                )
                pending_issues.append(issue)
                all_issues.append(issue)

        # 3. 排休 on Sunday -> 資料待確認
        for d_iso in sorted(sched_set):
            if in_scope_dates is not None and d_iso not in in_scope_dates:
                continue
            if dt.date.fromisoformat(d_iso).weekday() == 6:
                issue = ValidationIssue(
                    code="SCHEDULED_OFF_ON_SUNDAY",
                    severity="error",
                    status_tag="資料待確認",
                    message=f"資料待確認：{asst.name} 的「排休」落在 {d_iso}（週日已為固定休，需另選週一至週六）",
                    assistant_name=asst.name,
                    week_key=week_key_for_date(d_iso),
                    date=d_iso,
                )
                pending_issues.append(issue)
                all_issues.append(issue)

        # 4. Up to 2 排休 per week & raw_target >= 0
        for wk in targets:
            mon_sat = set(week_workdates_mon_sat(wk))
            sched_in_wk = sorted(d for d in sched_set if d in mon_sat)
            if len(sched_in_wk) > 2:
                lbl = format_week_label(wk)
                msg = (
                    f"資料待確認：{asst.name} 在 {lbl} 標記了 {len(sched_in_wk)} 天排休"
                    f"（{', '.join(sched_in_wk)}；每週最多 2 天排休）"
                )
                issue = ValidationIssue(
                    code="excess_weekly_off",
                    severity="error",
                    status_tag="資料待確認",
                    message=msg,
                    assistant_name=asst.name,
                    week_key=wk,
                )
                pending_issues.append(issue)
                all_issues.append(issue)
                excess_weekly_offs.append(
                    {
                        "assistant_name": asst.name,
                        "week_key": wk,
                        "week_label": lbl,
                        "dates": sched_in_wk,
                        "reason": msg,
                    }
                )

            q = compute_assistant_week_quota(state, asst, wk, adjacent_states=adjacent_states)
            if q.negative_target:
                issue = ValidationIssue(
                    code="NEGATIVE_WEEKLY_TARGET",
                    severity="warning",
                    status_tag="人工確認提示",
                    message=f"人工確認提示：{asst.name} 在 {format_week_label(wk)} 折抵後目標 {q.raw_target} < 0（已歸 0 不排診，請人工處理）",
                    assistant_name=asst.name,
                    week_key=wk,
                )
                all_issues.append(issue)

    # 5. Missing weekly offs
    missing_offs = find_missing_weekly_offs(state, targets)
    for item in missing_offs:
        all_issues.append(
            ValidationIssue(
                code="MISSING_WEEKLY_OFF",
                severity="error",
                status_tag="尚未完成",
                message=item["reason"],
                assistant_name=item["assistant_name"],
                week_key=item["week_key"],
            )
        )

    # 6. Unlocked weeks
    unlocked_weeks = find_unlocked_weekly_offs(state, targets)
    for item in unlocked_weeks:
        all_issues.append(
            ValidationIssue(
                code="WEEK_OFF_UNLOCKED",
                severity="warning",
                status_tag="尚未完成",
                message=item["reason"],
                week_key=item["week_key"],
            )
        )

    # 7. Incomplete week clinic data
    incomplete_weeks: list[dict[str, Any]] = []
    for wk in sorted(target_set):
        ok, missing_dates = is_week_data_complete(state, wk)
        if not ok:
            lbl = format_week_label(wk)
            incomplete_weeks.append(
                {
                    "week_key": wk,
                    "week_label": lbl,
                    "missing_dates": missing_dates,
                    "reason": f"{lbl} 資料未齊（缺少 {', '.join(missing_dates)}）",
                }
            )
            all_issues.append(
                ValidationIssue(
                    code="INCOMPLETE_WEEK_DATA",
                    severity="warning",
                    status_tag="資料未齊",
                    message=f"資料未齊：{lbl} 尚缺 {', '.join(missing_dates)}",
                    week_key=wk,
                )
            )

    # 8. Unconfirmed counting/policy rules (does not block trial solve, blocks formal pass)
    unconfirmed_rules = unconfirmed_counting_rules(state)
    for rule in unconfirmed_rules:
        all_issues.append(
            ValidationIssue(
                code="UNCONFIRMED_COUNTING_RULE",
                severity="warning",
                status_tag="待確認口徑",
                message=f"計次口徑尚未確認：{rule['label']}",
            )
        )

    can_trial = len(pending_issues) == 0
    is_valid = (
        len(pending_issues) == 0
        and len(missing_offs) == 0
        and len(unlocked_weeks) == 0
        and len(incomplete_weeks) == 0
        and len(unconfirmed_rules) == 0
    )
    return ScheduleValidationResult(
        is_valid=is_valid,
        can_trial_solve=can_trial,
        pending_confirmation_issues=pending_issues,
        missing_weekly_offs=missing_offs,
        excess_weekly_offs=excess_weekly_offs,
        unlocked_weeks=unlocked_weeks,
        incomplete_weeks=incomplete_weeks,
        unconfirmed_counting_rules=unconfirmed_rules,
        issues=all_issues,
    )


def formal_blocking_reasons(
    state: AppState,
    week_keys: Optional[Iterable[Union[dt.date, str]]] = None,
) -> list[str]:
    """Return ordered human-readable reasons preventing a formal schedule pass."""
    val = validate_schedule_inputs(state, week_keys=week_keys)
    reasons: list[str] = []
    for issue in val.pending_confirmation_issues:
        reasons.append(issue.message)
    for item in val.missing_weekly_offs:
        reasons.append(str(item.get("reason", "")))
    for item in val.unlocked_weeks:
        reasons.append(str(item.get("reason", "")))
    for item in val.incomplete_weeks:
        reasons.append(str(item.get("reason", "")))
    for rule in val.unconfirmed_counting_rules:
        reasons.append(f"計次口徑尚未確認：{rule['label']}")
    return _dedupe_preserve_order(r for r in reasons if r)


def import_adjacent_month_file(
    state: AppState,
    source: Union[str, Path, AppState, dict[str, Any]],
) -> dict[str, Any]:
    """Import an adjacent month state/file into `state`, locking worked clinics & duty shifts without overwriting.

    Automatically performs L -> I migration and archives any legacy counter records.
    """
    if isinstance(source, (str, Path)):
        src_path = Path(source)
        with src_path.open("r", encoding="utf-8") as f:
            raw = json.load(f)
        adj = AppState.from_dict(raw)
    elif isinstance(source, dict):
        adj = AppState.from_dict(source)
    elif isinstance(source, AppState):
        adj = AppState.from_dict(source.to_dict())
    else:
        raise TypeError(f"不支援的匯入來源型別：{type(source)!r}")

    # 1. Merge doctor rules (do not overwrite existing rules in state)
    for code, rule in adj.doctor_rules.items():
        norm = normalize_doctor_code(code)
        if norm not in state.doctor_rules:
            state.doctor_rules[norm] = DoctorRule.from_dict(rule.to_dict())

    # 2. Archive legacy counter records from imported file (never merge active counter fields)
    if adj.legacy_counter_records:
        state.legacy_counter_records = _dedupe_legacy_counter_records(
            state.legacy_counter_records + adj.legacy_counter_records
        )

    # 3. Extract worked clinic assignments from adj.last_result & adj clinic locks
    adj_assigns: dict[str, list[str]] = {}
    adj_role_assigns: dict[str, list[str]] = {}
    if isinstance(adj.last_result, dict):
        raw_ca = adj.last_result.get("clinic_assignments")
        if isinstance(raw_ca, dict):
            adj_assigns = {str(k): [str(n) for n in (v or [])] for k, v in raw_ca.items()}
        raw_ra = adj.last_result.get("role_assignments")
        if isinstance(raw_ra, dict):
            adj_role_assigns = {str(k): [str(n) for n in (v or [])] for k, v in raw_ra.items()}

    existing_by_id = {c.id: c for c in state.clinics}
    existing_by_key = {
        (c.date, c.period, normalize_doctor_code(c.doctor_code), c.start_time, c.end_time): c
        for c in state.clinics
    }

    imported_clinics = 0
    locked_clinics = 0

    for ac in adj.clinics:
        ac_doc = normalize_doctor_code(ac.doctor_code)
        worked = _dedupe_preserve_order(
            [str(n).strip() for n in ac.locked_assistants if str(n).strip()]
            + [str(n).strip() for n in adj_assigns.get(ac.id, []) if str(n).strip()]
        )
        ckey = (ac.date, ac.period, ac_doc, ac.start_time, ac.end_time)
        existing = existing_by_key.get(ckey)
        if existing is None:
            by_id = existing_by_id.get(ac.id)
            if by_id is not None and (
                by_id.date,
                by_id.period,
                normalize_doctor_code(by_id.doctor_code),
                by_id.start_time,
                by_id.end_time,
            ) == ckey:
                existing = by_id
        if existing is not None:
            # Never overwrite existing clinic or already-locked shifts
            if not existing.locked_assistants and worked:
                existing.locked_assistants = list(worked)
                locked_clinics += 1
            continue

        cloned = ClinicSession.from_dict(ac.to_dict())
        if cloned.id in existing_by_id:
            base_id = cloned.id
            suffix = 2
            while f"{base_id}_{suffix}" in existing_by_id:
                suffix += 1
            cloned.id = f"{base_id}_{suffix}"
        if worked:
            cloned.locked_assistants = list(worked)
            locked_clinics += 1
        state.clinics.append(cloned)
        existing_by_id[cloned.id] = cloned
        existing_by_key[ckey] = cloned
        imported_clinics += 1
        if not cloned.cancelled and cloned.date in state.pending_dates:
            state.pending_dates = [d for d in state.pending_dates if d != cloned.date]

    # 3b. Import & lock worked duty shifts (active duty only, never counter) without overwriting existing locks
    imported_duty_count = 0
    candidate_duty_sids: set[str] = set()
    for sid in list(adj_role_assigns.keys()) + list(adj.role_locks.keys()) + list(adj.role_overrides.keys()) + list(adj.imported_duty_slots.keys()):
        sid_s = str(sid or "").strip()
        if not sid_s or _is_counter_slot_or_role(sid_s):
            continue
        if any(sid_s.endswith(f"_{rt}") for rt in ACTIVE_ROLE_TYPES):
            candidate_duty_sids.add(sid_s)

    for sid_s in sorted(candidate_duty_sids):
        parts = sid_s.split("_")
        if len(parts) < 3:
            continue
        d_str, period, rt = parts[0], parts[1], "_".join(parts[2:])
        if period not in PERIODS or rt not in ACTIVE_ROLE_TYPES:
            continue
        try:
            dt.date.fromisoformat(d_str)
        except ValueError:
            continue

        worked_duty = _dedupe_preserve_order(
            [str(n).strip() for n in adj.get_role_locks(sid_s) if str(n).strip()]
            + [str(n).strip() for n in adj_role_assigns.get(sid_s, []) if str(n).strip()]
            + [str(n).strip() for n in (adj.imported_duty_slots.get(sid_s, {}).get("assistants") or []) if str(n).strip()]
        )
        if not worked_duty:
            continue

        if sid_s in adj.imported_duty_slots:
            s_t = adj.imported_duty_slots[sid_s]["start_time"]
            e_t = adj.imported_duty_slots[sid_s]["end_time"]
        else:
            rr = adj.role_rules.get(f"{period}_{rt}")
            if rr is not None:
                s_t, e_t = rr.start_time, rr.end_time
            else:
                s_t, e_t = DEFAULT_PERIOD_TIMES.get(period, ("09:00", "12:00"))

        if not state.role_locks.get(sid_s):
            state.role_locks[sid_s] = list(worked_duty)
        if sid_s not in state.imported_duty_slots:
            state.imported_duty_slots[sid_s] = {
                "id": sid_s,
                "date": d_str,
                "period": period,
                "role_type": rt,
                "start_time": s_t,
                "end_time": e_t,
                "assistants": list(state.role_locks.get(sid_s, worked_duty)),
            }
            imported_duty_count += 1

    state.imported_duty_slots = _normalize_imported_duty_slots(state.imported_duty_slots)

    # 4. Merge confirmed closed dates, national holidays, and assistant leaves (non-destructive)
    for d_iso in adj.confirmed_closed_dates:
        confirm_date_closed(state, d_iso, closed=True)

    for d_iso, lbl in adj.holiday_dates.items():
        if d_iso not in state.holiday_dates:
            set_national_holiday(state, d_iso, True, label=lbl)
    sync_national_holidays(state)

    for name, adj_a in adj.assistants.items():
        if name in state.assistants:
            cur_a = state.assistants[name]
            cur_a.scheduled_off_dates = _dedupe_sorted_iso_dates(
                cur_a.scheduled_off_dates + adj_a.scheduled_off_dates
            )
            cur_a.annual_leave_dates = _dedupe_sorted_iso_dates(
                cur_a.annual_leave_dates + adj_a.annual_leave_dates
            )

    for wk, locked in adj.weekly_off_locks.items():
        if locked and wk not in state.weekly_off_locks:
            state.weekly_off_locks[wk] = True

    period_rank = {p: idx for idx, p in enumerate(PERIODS)}
    ordered_docs = list(state.doctor_rules.keys()) or list(DOCTOR_ORDER)
    doc_rank = {d: idx for idx, d in enumerate(ordered_docs)}
    state.clinics.sort(
        key=lambda c: (c.date, period_rank.get(c.period, 9), doc_rank.get(c.doctor_code, 99), c.id)
    )

    return {
        "source_ym": f"{adj.year:04d}-{adj.month:02d}",
        "imported_clinics": imported_clinics,
        "locked_clinics": locked_clinics,
        "imported_duty_slots": imported_duty_count,
        "archived_counter_records": len(adj.legacy_counter_records),
    }


ROSTER_AUTHORITY_FILENAME = "portal_authority.json"


def roster_authority_path(state_dir: Union[str, Path]) -> Path:
    """Return path to the authoritative shared roster & credentials record."""
    return Path(state_dir) / ROSTER_AUTHORITY_FILENAME


def load_roster_authority(state_dir: Union[str, Path]) -> Optional[dict[str, Any]]:
    """Load authoritative roster & credentials JSON if present, else None."""
    p = roster_authority_path(state_dir)
    if not p.exists():
        return None
    with p.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise ValueError("portal_authority.json 格式錯誤：根節點必須為物件")
    leader_pin = _migrate_loaded_leader_pin(raw.get("leader_pin", DEFAULT_LEADER_PIN))
    raw_assts = raw.get("assistants", {})
    if not isinstance(raw_assts, dict):
        raise ValueError("portal_authority.json 格式錯誤：assistants 必須為物件")
    assistants: dict[str, Assistant] = {}
    for name, a_data in raw_assts.items():
        if not isinstance(a_data, dict):
            raise ValueError(f"portal_authority.json 格式錯誤：assistants[{name!r}] 必須為物件")
        merged = dict(a_data)
        merged["name"] = str(name)
        merged.setdefault("scheduled_off_dates", [])
        merged.setdefault("annual_leave_dates", [])
        merged.setdefault("leave_locked", False)
        a_obj = Assistant.from_dict(merged)
        a_obj.scheduled_off_dates = []
        a_obj.annual_leave_dates = []
        a_obj.leave_locked = False
        assistants[a_obj.name] = a_obj
    return {
        "revision": int(raw.get("revision", 1) or 1),
        "leader_pin": leader_pin,
        "assistants": assistants,
    }


def _write_roster_authority_payload(
    p: Path,
    *,
    prev_rev: int,
    leader_pin: str,
    assistants_map: dict[str, Assistant],
) -> Path:
    norm_leader_pin = validate_pin(leader_pin, 8, "老闆密碼 leader_pin")
    assts_payload: dict[str, dict[str, Any]] = {}
    for name, asst in sorted(assistants_map.items()):
        d = asst.to_dict()
        d["pin"] = validate_pin(asst.pin, 4, f"assistants[{name}].pin")
        d["scheduled_off_dates"] = []
        d["annual_leave_dates"] = []
        d["leave_locked"] = False
        assts_payload[name] = d
    payload = {
        "schema_version": 1,
        "revision": prev_rev + 1,
        "leader_pin": norm_leader_pin,
        "assistants": assts_payload,
    }
    tmp_path = p.with_suffix(p.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    tmp_path.replace(p)
    return p


def _read_roster_authority_revision(p: Path) -> int:
    if not p.exists():
        return 0
    try:
        with p.open("r", encoding="utf-8") as f:
            old_raw = json.load(f)
        if isinstance(old_raw, dict):
            return int(old_raw.get("revision", 0) or 0)
    except Exception:
        pass
    return 0


def save_roster_authority(state_dir: Union[str, Path], state: AppState) -> Path:
    """Persist authoritative roster & credentials record atomically."""
    p = roster_authority_path(state_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    prev_rev = _read_roster_authority_revision(p)
    return _write_roster_authority_payload(
        p,
        prev_rev=prev_rev,
        leader_pin=state.leader_pin,
        assistants_map=state.assistants,
    )


def patch_roster_authority(
    state_dir: Union[str, Path],
    fallback_state: AppState,
    *,
    leader_pin: Optional[str] = None,
    updated_assistants: Optional[dict[str, Assistant]] = None,
    updated_assistant_fields: Optional[dict[str, dict[str, Any]]] = None,
) -> Path:
    """Patch only changed credentials/assistants in portal_authority.json without overwriting newer entries."""
    p = roster_authority_path(state_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    existing = load_roster_authority(state_dir)
    if existing is not None:
        prev_rev = int(existing["revision"])
        base_leader_pin = str(existing["leader_pin"])
        base_assistants = copy.deepcopy(existing["assistants"])
    else:
        prev_rev = _read_roster_authority_revision(p)
        base_leader_pin = str(fallback_state.leader_pin)
        base_assistants = copy.deepcopy(fallback_state.assistants)

    if leader_pin is not None:
        base_leader_pin = validate_pin(leader_pin, 8, "老闆密碼 leader_pin")
    if updated_assistants is not None:
        for name, asst in updated_assistants.items():
            cloned = copy.deepcopy(asst)
            cloned.pin = validate_pin(cloned.pin, 4, f"assistants[{name}].pin")
            cloned.scheduled_off_dates = []
            cloned.annual_leave_dates = []
            cloned.leave_locked = False
            base_assistants[name] = cloned
    if updated_assistant_fields is not None:
        for name, fields in updated_assistant_fields.items():
            target = base_assistants.get(name)
            if target is None:
                fallback_a = fallback_state.assistants.get(name)
                if fallback_a is None:
                    continue
                target = copy.deepcopy(fallback_a)
                target.scheduled_off_dates = []
                target.annual_leave_dates = []
                target.leave_locked = False
                base_assistants[name] = target
            for k, v in fields.items():
                if hasattr(target, k) and k not in ("scheduled_off_dates", "annual_leave_dates", "leave_locked"):
                    setattr(target, k, copy.deepcopy(v))
            target.pin = validate_pin(target.pin, 4, f"assistants[{name}].pin")

    return _write_roster_authority_payload(
        p,
        prev_rev=prev_rev,
        leader_pin=base_leader_pin,
        assistants_map=base_assistants,
    )


def reconcile_team_locks_on_eligibility_expansion(
    target_state: AppState,
    prev_eligible: set[str],
) -> bool:
    """When scheduling eligibility expands, preserve prior members' individual locks and clear team locks."""
    new_eligible = {
        a.name for a in target_state.active_assistants() if not getattr(a, "is_trainee", False)
    }
    if not (new_eligible - prev_eligible):
        return False
    changed = False
    locked_cycles = sorted(
        {
            cycle_index_for_date(wk)
            for wk, is_lk in (target_state.weekly_off_locks or {}).items()
            if is_lk
        }
    )
    for c_idx in locked_cycles:
        cyc_weeks = weeks_in_cycle(c_idx)
        if cyc_weeks and all(is_week_locked(target_state, wk) for wk in cyc_weeks):
            for prev_name in prev_eligible:
                cur = set(target_state.assistant_cycle_locks.get(prev_name) or [])
                cur.add(c_idx)
                target_state.assistant_cycle_locks[prev_name] = sorted(c for c in cur if c >= 1)
                if prev_name in target_state.assistants:
                    target_state.assistants[prev_name].leave_locked = True
            for wk in cyc_weeks:
                set_week_locked(target_state, wk, False)
            changed = True
    return changed


def apply_roster_and_credentials_to_state(
    target_state: AppState,
    *,
    leader_pin: str,
    src_assistants: dict[str, Assistant],
) -> bool:
    """Sync roster & PINs onto non-finalized `target_state` safely, preserving leave history and expanding team locks."""
    if target_state.finalized:
        return False

    changed = False
    norm_leader_pin = validate_pin(leader_pin, 8, "老闆密碼 leader_pin")
    if target_state.leader_pin != norm_leader_pin:
        target_state.leader_pin = norm_leader_pin
        changed = True

    prev_eligible = {
        a.name for a in target_state.active_assistants() if not getattr(a, "is_trainee", False)
    }

    for name, src_asst in src_assistants.items():
        if name not in target_state.assistants:
            cloned = copy.deepcopy(src_asst)
            cloned.scheduled_off_dates = []
            cloned.annual_leave_dates = []
            cloned.leave_locked = False
            target_state.assistants[name] = cloned
            changed = True
        else:
            dst_asst = target_state.assistants[name]
            shared_fields = (
                "active",
                "archived",
                "is_trainee",
                "pin",
                "qualified_doctors",
                "is_independent",
                "can_counter",
                "can_duty",
                "can_morning",
                "can_afternoon",
                "can_evening",
                "weekly_target_clinics",
                "daily_max_hours",
                "weekly_max_hours",
                "is_demo_profile",
                "pending_note",
                "preferred_doctors",
                "preferred_pairings",
            )
            for fld in shared_fields:
                src_val = getattr(src_asst, fld)
                if getattr(dst_asst, fld) != src_val:
                    setattr(dst_asst, fld, copy.deepcopy(src_val))
                    changed = True

    # Archive assistants omitted from authoritative roster while preserving leave history
    for name, dst_asst in target_state.assistants.items():
        if name not in src_assistants:
            if dst_asst.active or not dst_asst.archived:
                dst_asst.active = False
                dst_asst.archived = True
                changed = True

    # Reconcile orphaned assistant_cycle_locks entries not belonging to any assistant record
    for lock_name in list((target_state.assistant_cycle_locks or {}).keys()):
        if lock_name not in target_state.assistants:
            del target_state.assistant_cycle_locks[lock_name]
            changed = True

    # If scheduling eligibility expanded, preserve individual locks for previously-eligible
    # assistants and clear team-wide weekly_off_locks so newly eligible assistants are not locked.
    if reconcile_team_locks_on_eligibility_expansion(target_state, prev_eligible):
        changed = True

    return changed
