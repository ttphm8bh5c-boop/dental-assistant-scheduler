from __future__ import annotations

import calendar
import colorsys
import copy
import datetime as dt
import hashlib
import json
import random
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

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
DOCTOR_ORDER = ["K", "C", "N", "L", "P"]
DOCTOR_PALETTE: dict[str, dict[str, str]] = {
    "K": {
        "solid": "#018B00",
        "fg": "#FFFFFF",
        "tint": "#E6F5E6",
        "text": "#0B5E0E",
        "border": "#1B791B",
    },
    "C": {
        "solid": "#CE3178",
        "fg": "#FFFFFF",
        "tint": "#FCE8F2",
        "text": "#961C54",
        "border": "#AD2462",
    },
    "N": {
        "solid": "#CD8500",
        "fg": "#FFFFFF",
        "tint": "#FDF4E2",
        "text": "#8A5600",
        "border": "#A86B00",
    },
    "L": {
        "solid": "#EE7500",
        "fg": "#FFFFFF",
        "tint": "#FFF1E3",
        "text": "#A64D00",
        "border": "#C96000",
    },
    "P": {
        "solid": "#8EE5EE",
        "fg": "#0C4A56",
        "tint": "#E6F9FB",
        "text": "#0B5B6B",
        "border": "#0E8FA3",
    },
}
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
    "Dr.I": "L",
    "DR.I": "L",
    "dr.i": "L",
    "I": "L",
    "i": "L",
}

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

ACTIVE_ROLE_TYPES = ("duty",)
ROLE_TYPE_LABELS = {
    "counter": "櫃台",
    "duty": "值日生",
}
ROLE_STATUS_LABELS = {
    "unset": "未設定",
    "disabled": "不需要",
    "enabled": "需要",
}

SCHEMA_VERSION = 2
HARD_WEEKLY_CLINIC_CAP = 12
HARD_HOLIDAY_WEEKLY_CLINIC_CAP = 10
HARD_DAILY_MAX_HOURS = 9.0
HARD_WEEKLY_MAX_HOURS = 40.0
HOLIDAY_WEEKLY_CLINIC_CAP = HARD_HOLIDAY_WEEKLY_CLINIC_CAP
SUPPORTED_HOLIDAY_YEARS = frozenset({2026, 2027})
DEFAULT_NO_EVENING_ASSISTANTS = frozenset({"Ruby", "Lily"})

# Verified Taiwan National Holidays (2026-2027 official calendar + fixed annual holidays fallback)
TAIWAN_NATIONAL_HOLIDAYS: dict[str, str] = {
    # 2026
    "2026-01-01": "元旦",
    "2026-02-15": "小年夜",
    "2026-02-16": "農曆除夕",
    "2026-02-17": "春節初一",
    "2026-02-18": "春節初二",
    "2026-02-19": "春節初三",
    "2026-02-20": "春節補假",
    "2026-02-27": "228和平紀念日補假",
    "2026-02-28": "228和平紀念日",
    "2026-04-03": "兒童節補假",
    "2026-04-04": "兒童節",
    "2026-04-05": "清明節",
    "2026-04-06": "清明節補假",
    "2026-05-01": "勞動節",
    "2026-06-19": "端午節",
    "2026-09-25": "中秋節",
    "2026-09-28": "教師節",
    "2026-10-09": "國慶日補假",
    "2026-10-10": "國慶日",
    "2026-10-25": "臺灣光復節",
    "2026-10-26": "光復節補假",
    "2026-12-25": "行憲紀念日",
    # 2027
    "2027-01-01": "元旦",
    "2027-02-04": "小年夜",
    "2027-02-05": "農曆除夕",
    "2027-02-06": "春節初一",
    "2027-02-07": "春節初二",
    "2027-02-08": "春節初三",
    "2027-02-09": "春節補假",
    "2027-02-10": "春節補假",
    "2027-02-28": "228和平紀念日",
    "2027-03-01": "228和平紀念日補假",
    "2027-04-04": "兒童節",
    "2027-04-05": "清明節",
    "2027-04-06": "兒童節補假",
    "2027-04-30": "勞動節補假",
    "2027-05-01": "勞動節",
    "2027-06-09": "端午節",
    "2027-09-15": "中秋節",
    "2027-09-28": "教師節",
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
    "09-28": "教師節",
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

# Preloaded Jan 2027 Clinic Schedule (1/1 - 1/30, total = 136 clinics)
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
    "L": {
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


# ---------------------------------------------------------------------------
# Time & Normalization Helpers
# ---------------------------------------------------------------------------

def normalize_doctor_code(code: str) -> str:
    """Normalize doctor codes, including legacy Dr.I / I aliases -> L."""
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


SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2})


def is_clinic_slot_allowed(date_str: str, period: str) -> tuple[bool, str]:
    """Enforce clinic operating slot rules (e.g., Saturday evening is closed)."""
    if period not in PERIODS:
        return (False, f"無效診別：{period!r}")
    try:
        d = dt.date.fromisoformat(date_str)
    except ValueError:
        return (False, f"無效日期格式：{date_str!r}")
    if d.weekday() == 5 and period == "EVE":
        return (False, f"{date_str}（週六）依診所規範不開放晚診（EVE）")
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

    def to_dict(self) -> dict[str, Any]:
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

    @property
    def duration_min(self) -> int:
        return duration_minutes(self.start_time, self.end_time)

    @property
    def effective_desired_staff(self) -> int:
        return max(self.min_staff, self.desired_staff) + max(0, self.extra_support)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ClinicSession":
        _require_dict(data, "門診資料")
        cid = _require_nonempty_str(data.get("id"), "門診 id")
        date_str = _require_iso_date(data.get("date"), f"門診 {cid} date")
        period = _require_nonempty_str(data.get("period"), f"門診 {cid} period")
        if period not in PERIODS:
            raise ValueError(f"門診 {cid} 時段無效：{period!r}")
        doc_code = normalize_doctor_code(_require_nonempty_str(data.get("doctor_code"), f"門診 {cid} doctor_code"))
        s_t = _require_nonempty_str(data.get("start_time"), f"門診 {cid} start_time")
        e_t = _require_nonempty_str(data.get("end_time"), f"門診 {cid} end_time")
        hhmm_to_min(s_t)
        hhmm_to_min(e_t)
        is_high_load = _opt_strict_bool(data, "is_high_load", False, f"門診 {cid} is_high_load")
        cancelled = _opt_strict_bool(data, "cancelled", False, f"門診 {cid} cancelled")
        custom_rule = _opt_strict_bool(data, "custom_rule", False, f"門診 {cid} custom_rule")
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
            designated_candidates=list(data.get("designated_candidates", [])),
            designated_min_count=int(data.get("designated_min_count", 0)),
            preferred_assistants=list(data.get("preferred_assistants", [])),
            extra_support=int(data.get("extra_support", 0)),
            is_high_load=is_high_load,
            cancelled=cancelled,
            custom_rule=custom_rule,
            note=str(data.get("note", "")),
            locked_assistants=list(data.get("locked_assistants", [])),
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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RoleRule":
        period = str(data["period"])
        role_type = str(data["role_type"])
        default_start, default_end = DEFAULT_PERIOD_TIMES.get(period, ("09:00", "12:00"))
        return cls(
            role_type=role_type,
            label=str(data.get("label", ROLE_TYPE_LABELS.get(role_type, role_type))),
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

    def to_dict(self) -> dict[str, Any]:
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


@dataclass
class Assistant:
    name: str
    active: bool = True
    qualified_doctors: list[str] = field(default_factory=lambda: list(DOCTOR_ORDER))
    is_independent: bool = True
    can_counter: bool = True
    can_duty: bool = True
    can_morning: bool = True
    can_afternoon: bool = True
    can_evening: bool = True
    weekly_target_clinics: int = 12
    daily_max_hours: float = 9.0
    weekly_max_hours: float = 40.0
    leave_locked: bool = False
    is_demo_profile: bool = True
    archived: bool = False

    def can_work_period(self, period: str) -> bool:
        if period == "AM":
            return bool(self.can_morning)
        if period == "PM":
            return bool(self.can_afternoon)
        if period == "EVE":
            return bool(self.can_evening)
        return True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any], schema_version: int = 1) -> "Assistant":
        _require_dict(data, "助理資料")
        name = _require_nonempty_str(data.get("name"), "助理姓名 name")
        default_eve = (name not in DEFAULT_NO_EVENING_ASSISTANTS) if schema_version < SCHEMA_VERSION else True
        can_evening = _opt_strict_bool(data, "can_evening", default_eve, f"助理 {name} can_evening")
        quals_raw = data.get("qualified_doctors", list(DOCTOR_ORDER))
        _require_list(quals_raw, f"助理 {name} qualified_doctors")
        return cls(
            name=name,
            active=_opt_strict_bool(data, "active", True, f"助理 {name} active"),
            qualified_doctors=[normalize_doctor_code(c) for c in quals_raw],
            is_independent=_opt_strict_bool(data, "is_independent", True, f"助理 {name} is_independent"),
            can_counter=_opt_strict_bool(data, "can_counter", True, f"助理 {name} can_counter"),
            can_duty=_opt_strict_bool(data, "can_duty", True, f"助理 {name} can_duty"),
            can_morning=_opt_strict_bool(data, "can_morning", True, f"助理 {name} can_morning"),
            can_afternoon=_opt_strict_bool(data, "can_afternoon", True, f"助理 {name} can_afternoon"),
            can_evening=can_evening,
            weekly_target_clinics=int(data.get("weekly_target_clinics", 12)),
            daily_max_hours=float(data.get("daily_max_hours", 9.0)),
            weekly_max_hours=float(data.get("weekly_max_hours", 40.0)),
            leave_locked=_opt_strict_bool(data, "leave_locked", False, f"助理 {name} leave_locked"),
            is_demo_profile=_opt_strict_bool(data, "is_demo_profile", True, f"助理 {name} is_demo_profile"),
            archived=_opt_strict_bool(data, "archived", False, f"助理 {name} archived"),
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

    def to_dict(self) -> dict[str, Any]:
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


@dataclass
class AppState:
    year: int = YEAR
    month: int = MONTH
    is_demo_data: bool = True
    pending_dates: list[str] = field(default_factory=lambda: ["2027-01-31"])
    doctor_rules: dict[str, DoctorRule] = field(default_factory=dict)
    clinics: list[ClinicSession] = field(default_factory=list)
    role_rules: dict[str, RoleRule] = field(default_factory=dict)
    role_locks: dict[str, list[str]] = field(default_factory=dict)
    role_overrides: dict[str, RoleSlotOverride] = field(default_factory=dict)
    assistants: dict[str, Assistant] = field(default_factory=dict)
    unavailabilities: list[Unavailability] = field(default_factory=list)
    last_result: Optional[dict[str, Any]] = None
    prev_result: Optional[dict[str, Any]] = None
    finalized: bool = False
    finalized_at: str = ""
    carryover_balance: dict[str, float] = field(default_factory=dict)
    carryover_source_ym: str = ""
    carryover_source_fp: str = ""
    holiday_dates: dict[str, str] = field(default_factory=dict)
    holiday_weekly_clinic_cap: int = HARD_HOLIDAY_WEEKLY_CLINIC_CAP
    holidays_confirmed: bool = True
    schema_version: int = SCHEMA_VERSION
    approved_overtime_exceptions: dict[str, dict[str, Any]] = field(default_factory=dict)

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

    def active_clinics(self) -> list[ClinicSession]:
        return [
            c
            for c in self.clinics
            if not c.cancelled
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": int(self.schema_version),
            "year": self.year,
            "month": self.month,
            "is_demo_data": self.is_demo_data,
            "pending_dates": list(self.pending_dates),
            "doctor_rules": {k: v.to_dict() for k, v in self.doctor_rules.items()},
            "clinics": [c.to_dict() for c in self.clinics],
            "role_rules": {k: v.to_dict() for k, v in self.role_rules.items()},
            "role_locks": {k: list(v) for k, v in self.role_locks.items()},
            "role_overrides": {k: v.to_dict() for k, v in self.role_overrides.items()},
            "assistants": {k: v.to_dict() for k, v in self.assistants.items()},
            "unavailabilities": [u.to_dict() for u in self.unavailabilities],
            "last_result": copy.deepcopy(self.last_result),
            "prev_result": copy.deepcopy(self.prev_result),
            "finalized": self.finalized,
            "finalized_at": self.finalized_at,
            "carryover_balance": {str(k): float(v) for k, v in self.carryover_balance.items()},
            "carryover_source_ym": self.carryover_source_ym,
            "carryover_source_fp": self.carryover_source_fp,
            "holiday_dates": {str(k): str(v) for k, v in sorted(self.holiday_dates.items())},
            "holiday_weekly_clinic_cap": int(self.holiday_weekly_clinic_cap),
            "holidays_confirmed": bool(self.holidays_confirmed),
            "approved_overtime_exceptions": copy.deepcopy(self.approved_overtime_exceptions),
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

        raw_docs = _require_dict(data["doctor_rules"], "doctor_rules")
        doctor_rules: dict[str, DoctorRule] = {}
        for k, v in raw_docs.items():
            key_norm = normalize_doctor_code(_require_nonempty_str(k, "doctor_rules key"))
            rule = DoctorRule.from_dict(v)
            if rule.code != key_norm:
                raise ValueError(f"doctor_rules key {k!r} 與代號 {rule.code!r} 不一致")
            doctor_rules[key_norm] = rule

        raw_clinics = _require_list(data["clinics"], "clinics")
        clinics = [ClinicSession.from_dict(c) for c in raw_clinics]

        raw_roles = data.get("role_rules", {})
        _require_dict(raw_roles, "role_rules")
        role_rules = {str(k): RoleRule.from_dict(v) for k, v in raw_roles.items()}
        for k, default_rule in _default_role_rules().items():
            role_rules.setdefault(k, default_rule)

        raw_locks = data.get("role_locks", {})
        _require_dict(raw_locks, "role_locks")
        role_locks = {str(k): list(_require_list(v, f"role_locks[{k}]")) for k, v in raw_locks.items()}

        raw_overrides = data.get("role_overrides", {})
        _require_dict(raw_overrides, "role_overrides")
        role_overrides = {
            str(k): RoleSlotOverride.from_dict(v) for k, v in raw_overrides.items()
        }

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

        pending_raw = data.get("pending_dates", ["2027-01-31"] if (year_val, month_val) == (YEAR, MONTH) else [])
        _require_list(pending_raw, "pending_dates")

        last_res = data.get("last_result")
        if last_res is not None:
            _require_dict(last_res, "last_result")
        prev_res = data.get("prev_result")
        if prev_res is not None:
            _require_dict(prev_res, "prev_result")

        if "finalized" in data and data["finalized"] is not None and not isinstance(data["finalized"], bool):
            raise ValueError("finalized 必須為布林值")

        carry_raw = data.get("carryover_balance", {})
        _require_dict(carry_raw, "carryover_balance")

        if "holiday_dates" in data and data["holiday_dates"] is not None:
            _require_dict(data["holiday_dates"], "holiday_dates")
            holiday_dates = {
                _require_iso_date(str(k), "holiday_dates key"): str(v)
                for k, v in data["holiday_dates"].items()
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

        exc_raw = data.get("approved_overtime_exceptions") or {}
        _require_dict(exc_raw, "approved_overtime_exceptions")

        return cls(
            year=year_val,
            month=month_val,
            is_demo_data=_opt_strict_bool(data, "is_demo_data", True, "is_demo_data"),
            pending_dates=[str(d) for d in pending_raw],
            doctor_rules=doctor_rules,
            clinics=clinics,
            role_rules=role_rules,
            role_locks=role_locks,
            role_overrides=role_overrides,
            assistants=assistants,
            unavailabilities=unavailabilities,
            last_result=copy.deepcopy(last_res),
            prev_result=copy.deepcopy(prev_res),
            finalized=bool(data.get("finalized") or False),
            finalized_at=str(data.get("finalized_at", "")),
            carryover_balance={str(k): float(v) for k, v in carry_raw.items()},
            carryover_source_ym=str(data.get("carryover_source_ym", "")),
            carryover_source_fp=str(data.get("carryover_source_fp", "")),
            holiday_dates=holiday_dates,
            holiday_weekly_clinic_cap=int(data.get("holiday_weekly_clinic_cap", HARD_HOLIDAY_WEEKLY_CLINIC_CAP)),
            holidays_confirmed=holidays_confirmed,
            schema_version=SCHEMA_VERSION,
            approved_overtime_exceptions=copy.deepcopy(exc_raw),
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
            name="K 醫師",
            color="#018B00",
            min_staff=2,
            desired_staff=3,
            min_independent=1,
            designated_candidates=["Emily", "Zoey", "Anny", "Ruby"],
            designated_min_count=1,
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
            name="C 醫師",
            color="#CE3178",
            min_staff=2,
            desired_staff=2,
            min_independent=1,
            designated_candidates=[],
            designated_min_count=0,
            preferred_assistants=["Aria", "Mia"],
            default_times=std_times(),
        ),
        "N": DoctorRule(
            code="N",
            name="N 醫師",
            color="#CD8500",
            min_staff=2,
            desired_staff=2,
            min_independent=1,
            designated_candidates=[],
            designated_min_count=0,
            preferred_assistants=["Oreo", "Nora"],
            default_times=std_times(),
        ),
        "L": DoctorRule(
            code="L",
            name="L 醫師",
            color="#EE7500",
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
            name="P 醫師",
            color="#8EE5EE",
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
    rules: dict[str, RoleRule] = {}
    for period in PERIODS:
        start_t, end_t = DEFAULT_PERIOD_TIMES[period]
        key = f"{period}_duty"
        rules[key] = RoleRule(
            role_type="duty",
            label="值日生",
            period=period,
            status="unset",
            required_count=1,
            allow_concurrent_chairside=True,
            start_time=start_t,
            end_time=end_t,
        )
    return rules


def _default_assistants() -> dict[str, Assistant]:
    # 11 active assistants
    # Demo profile defaults: 9 independent + 2 non-independent (Linda, Tina)
    specs = [
        ("Aria", True, True, 12),
        ("Emily", True, True, 12),
        ("Oreo", True, True, 12),
        ("Anny", True, True, 12),
        ("Mia", True, True, 12),
        ("Linda", True, False, 12),
        ("Ruby", True, True, 12),
        ("Lily", True, True, 12),
        ("Nora", True, True, 12),
        ("Zoey", True, True, 12),
        ("Tina", True, False, 12),
    ]
    no_evening_names = {"Ruby", "Lily"}
    assistants: dict[str, Assistant] = {}
    for name, active, is_indep, target in specs:
        assistants[name] = Assistant(
            name=name,
            active=active,
            qualified_doctors=list(DOCTOR_ORDER),
            is_independent=is_indep,
            can_counter=True,
            can_duty=True,
            can_evening=(name not in no_evening_names),
            weekly_target_clinics=target,
            daily_max_hours=9.0,
            weekly_max_hours=40.0,
            leave_locked=False,
            is_demo_profile=True,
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

    for doc_code in DOCTOR_ORDER:
        rule = doctor_rules[doc_code]
        schedule_map = PRELOAD_JAN_2027[doc_code]
        for pattern, days in schedule_map.items():
            for day in days:
                date_str = f"{YEAR:04d}-{MONTH:02d}-{day:02d}"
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

    # Programmatic integrity verification
    expected = {"K": 33, "C": 38, "N": 27, "L": 22, "P": 16}
    assert len(clinics) == 136, f"Expected 136 preloaded clinics, got {len(clinics)}"
    assert counts == expected, f"Expected doctor counts {expected}, got {counts}"

    period_rank = {p: idx for idx, p in enumerate(PERIODS)}
    doc_rank = {d: idx for idx, d in enumerate(DOCTOR_ORDER)}
    clinics.sort(
        key=lambda c: (c.date, period_rank.get(c.period, 9), doc_rank.get(c.doctor_code, 9), c.id)
    )
    return clinics


def create_demo_state() -> AppState:
    """Create a fresh Jan 2027 demo AppState with 136 clinics and 11+1 assistants."""
    doctor_rules = _default_doctor_rules()
    clinics = _build_preloaded_clinics(doctor_rules)
    return AppState(
        year=YEAR,
        month=MONTH,
        is_demo_data=True,
        pending_dates=["2027-01-31"],
        doctor_rules=doctor_rules,
        clinics=clinics,
        role_rules=_default_role_rules(),
        role_locks={},
        role_overrides={},
        assistants=_default_assistants(),
        unavailabilities=[],
        last_result=None,
        prev_result=None,
        holiday_dates=default_holidays_for_month(YEAR, MONTH),
        holiday_weekly_clinic_cap=HOLIDAY_WEEKLY_CLINIC_CAP,
    )


def reset_demo_data() -> AppState:
    """Return a clean restored demo AppState (136 clinics, zero leaves/locks)."""
    return create_demo_state()


# ---------------------------------------------------------------------------
# Persistence Helpers
# ---------------------------------------------------------------------------

def compute_state_fingerprint(state: AppState) -> str:
    """Compute a deterministic SHA-256 fingerprint of all schedule-affecting inputs."""
    active_duty_keys = {f"{p}_{rt}" for p in PERIODS for rt in ACTIVE_ROLE_TYPES}
    active_duty_suffixes = tuple(f"_{rt}" for rt in ACTIVE_ROLE_TYPES)

    payload = {
        "year": state.year,
        "month": state.month,
        "doctor_rules": {
            k: state.doctor_rules[k].to_dict() for k in sorted(state.doctor_rules)
        },
        "clinics": [
            c.to_dict()
            for c in sorted(state.clinics, key=lambda x: x.id)
        ],
        "role_rules": {
            k: state.role_rules[k].to_dict()
            for k in sorted(state.role_rules)
            if k in active_duty_keys
        },
        "role_locks": {
            k: list(state.role_locks[k])
            for k in sorted(state.role_locks)
            if k.endswith(active_duty_suffixes) and state.role_locks[k]
        },
        "role_overrides": {
            k: state.role_overrides[k].to_dict()
            for k in sorted(state.role_overrides)
            if k.endswith(active_duty_suffixes)
        },
        "assistants": {
            k: {
                ak: av
                for ak, av in state.assistants[k].to_dict().items()
                if ak not in ("leave_locked", "is_demo_profile", "can_counter")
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
        "holiday_weekly_clinic_cap": int(state.holiday_weekly_clinic_cap),
        "approved_overtime_exceptions": state.approved_overtime_exceptions,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compute_external_week_loads(
    state: AppState,
    adjacent_states: Optional[list[AppState]] = None,
) -> dict[tuple[str, str], tuple[int, int]]:
    """Compute fixed (ext_clinics, ext_union_minutes) from adjacent months for weeks overlapping `state`."""
    if not adjacent_states:
        return {}
    target_real_weeks = set(month_real_weeks(state.year, state.month))
    by_asst_date_intervals: dict[tuple[str, str], list[tuple[int, int]]] = {}
    clinic_counts: dict[tuple[str, str], int] = {}

    for adj in adjacent_states:
        if (adj.year, adj.month) == (state.year, state.month):
            continue
        res = adj.last_result if isinstance(adj.last_result, dict) else None
        clinic_asgn = (res.get("clinic_assignments") or {}) if res else {}
        role_asgn = (res.get("role_assignments") or {}) if res else {}

        for c in adj.active_clinics():
            ws = real_week_start(c.date)
            if ws not in target_real_weeks:
                continue
            names = clinic_asgn.get(c.id) if res else None
            if names is None:
                names = c.locked_assistants
            s_m, e_m = hhmm_to_min(c.start_time), hhmm_to_min(c.end_time)
            for name in dict.fromkeys(names or []):
                key_cw = (name, ws)
                clinic_counts[key_cw] = clinic_counts.get(key_cw, 0) + 1
                by_asst_date_intervals.setdefault((name, c.date), []).append((s_m, e_m))

        for date_str in month_days(adj.year, adj.month):
            ws = real_week_start(date_str)
            if ws not in target_real_weeks:
                continue
            for period in PERIODS:
                for rt in ACTIVE_ROLE_TYPES:
                    rr = adj.role_rules.get(f"{period}_{rt}")
                    if not rr or rr.status != "enabled":
                        continue
                    sid = f"{date_str}_{period}_{rt}"
                    r_names = role_asgn.get(sid) if res else None
                    if r_names is None:
                        r_names = adj.get_role_locks(sid)
                    s_m, e_m = hhmm_to_min(rr.start_time), hhmm_to_min(rr.end_time)
                    for name in dict.fromkeys(r_names or []):
                        by_asst_date_intervals.setdefault((name, date_str), []).append((s_m, e_m))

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


def compute_external_fingerprint(
    state: AppState,
    adjacent_states: Optional[list[AppState]] = None,
) -> str:
    """Compute SHA-256 of cross-month external week loads and boundary-week holidays."""
    loads = compute_external_week_loads(state, adjacent_states)
    hol_rw = state.holiday_real_weeks(adjacent_states=adjacent_states)
    payload = {
        "loads": {f"{n}|{ws}": [cnt, mins] for (n, ws), (cnt, mins) in sorted(loads.items())},
        "holiday_real_weeks": {ws: items for ws, items in sorted(hol_rw.items())},
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def check_result_freshness(
    state: AppState,
    result_or_dict: Any,
    adjacent_states: Optional[list[AppState]] = None,
) -> tuple[str, str]:
    """Return ('fresh' | 'stale' | 'unverified' | 'none', reason) for a ScheduleResult or dict."""
    if not result_or_dict:
        return ("none", "尚未排班")
    if isinstance(result_or_dict, dict):
        fp = str(result_or_dict.get("input_fingerprint") or "")
        ext_fp = str(result_or_dict.get("external_fingerprint") or "")
    else:
        fp = str(getattr(result_or_dict, "input_fingerprint", "") or "")
        ext_fp = str(getattr(result_or_dict, "external_fingerprint", "") or "")

    if not fp:
        return ("unverified", "舊版排班結果缺少驗證指紋，請重新排班或確認後再使用")

    expected_fp = compute_state_fingerprint(state)
    if fp != expected_fp:
        return ("stale", "排班條件已修改，尚未重算")

    if not ext_fp:
        return ("unverified", "排班結果缺少跨月外部驗證指紋，請重新排班後再使用")

    if adjacent_states is not None:
        expected_ext = compute_external_fingerprint(state, adjacent_states)
        if ext_fp != expected_ext:
            return ("stale", "相鄰月份跨週班表或國定假日已異動，尚未重算")

    return ("fresh", "符合目前排班條件")


def save_state(state: AppState, path: Union[str, Path] = DEFAULT_STATE_PATH) -> Path:
    """Persist AppState to JSON atomically."""
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = file_path.with_suffix(file_path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(state.to_dict(), f, ensure_ascii=False, indent=2)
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


def create_month_state_from_template(
    source: AppState,
    year: int,
    month: int,
    copy_weekday_pattern: bool = False,
) -> AppState:
    """Create a fresh AppState for (year, month) inheriting doctor rules, roles, and active assistants."""
    doctor_rules = {k: DoctorRule.from_dict(v.to_dict()) for k, v in source.doctor_rules.items()}
    role_rules = {k: RoleRule.from_dict(v.to_dict()) for k, v in source.role_rules.items()}
    assistants = {}
    for k, a in source.assistants.items():
        copied = Assistant.from_dict(a.to_dict(), schema_version=source.schema_version)
        copied.leave_locked = False
        assistants[k] = copied

    carryover, src_ym, src_fp = compute_carryover_from_state(source, assistants=assistants)

    new_state = AppState(
        year=year,
        month=month,
        is_demo_data=source.is_demo_data,
        pending_dates=[],
        doctor_rules=doctor_rules,
        clinics=[],
        role_rules=role_rules,
        role_locks={},
        assistants=assistants,
        unavailabilities=[],
        last_result=None,
        prev_result=None,
        carryover_balance=carryover,
        carryover_source_ym=src_ym,
        carryover_source_fp=src_fp,
        holiday_dates=default_holidays_for_month(year, month),
        holiday_weekly_clinic_cap=min(HARD_HOLIDAY_WEEKLY_CLINIC_CAP, source.holiday_weekly_clinic_cap),
        holidays_confirmed=is_holiday_calendar_supported(year),
        schema_version=SCHEMA_VERSION,
    )

    if copy_weekday_pattern:
        # Count occurrences of each weekday (0..5) in source month and each (doc, weekday, period)
        weekday_totals: dict[int, int] = {wd: 0 for wd in range(6)}
        for d_str in month_days(source.year, source.month):
            wd = dt.date.fromisoformat(d_str).weekday()
            if wd < 6:
                weekday_totals[wd] += 1

        dp_counts: dict[tuple[str, int, str], int] = {}
        for c in source.active_clinics():
            wd = dt.date.fromisoformat(c.date).weekday()
            if wd < 6:
                key = (c.doctor_code, wd, c.period)
                dp_counts[key] = dp_counts.get(key, 0) + 1

        for d_str in month_days(year, month):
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
                    if cnt * 2 >= denom and cnt > 0:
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

    return new_state


def set_doctor_day_shifts(
    state: AppState,
    doctor_code: str,
    date_str: str,
    periods: set[str],
) -> None:
    """Set exact active periods ('AM','PM','EVE') for (doctor_code, date_str); empty set = doctor leave."""
    doc = normalize_doctor_code(doctor_code)
    target_periods = {p for p in periods if p in PERIODS}
    for p in target_periods:
        validate_clinic_slot(date_str, p)
    rule = state.doctor_rules.get(doc)

    # Keep clinics for other doctors/dates; for matching (doc, date_str), keep only target_periods
    kept: list[ClinicSession] = []
    existing_periods: set[str] = set()
    for c in state.clinics:
        if c.doctor_code == doc and c.date == date_str:
            if c.period in target_periods:
                c.cancelled = False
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
                )
            )

    state.clinics = kept
    if target_periods and date_str in state.pending_dates:
        state.pending_dates = [d for d in state.pending_dates if d != date_str]


def set_doctor_archived(state: AppState, code: str, archived: bool) -> None:
    """Hide/archive or restore a doctor while preserving historical records."""
    rule = state.doctor_rules.get(code)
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
    state.doctor_rules.pop(code, None)
    state.clinics = [c for c in state.clinics if c.doctor_code != code]
    for asst in state.assistants.values():
        asst.qualified_doctors = [d for d in asst.qualified_doctors if d != code]


def delete_assistant_permanently(state: AppState, name: str) -> None:
    """Permanently delete an assistant profile, their leaves, and their locks in current state."""
    state.assistants.pop(name, None)
    state.unavailabilities = [u for u in state.unavailabilities if u.assistant_name != name]
    for c in state.clinics:
        c.locked_assistants = [n for n in c.locked_assistants if n != name]
    for k in list(state.role_locks.keys()):
        state.role_locks[k] = [n for n in state.role_locks[k] if n != name]


def finalize_month_state(state: AppState, now: Optional[dt.datetime] = None) -> None:
    """Mark a month's schedule as finalized/locked so past months cannot be accidentally altered."""
    ts = (now or dt.datetime.now()).isoformat(timespec="seconds")
    state.finalized = True
    if not state.finalized_at:
        state.finalized_at = ts


def auto_finalize_past_months(
    state_dir: Union[str, Path],
    today: Optional[dt.date] = None,
) -> list[tuple[int, int]]:
    """Automatically finalize any saved month strictly before (today.year, today.month)."""
    ref = today or dt.date.today()
    cur_ym = (ref.year, ref.month)
    newly_finalized: list[tuple[int, int]] = []
    root = Path(state_dir)
    if not root.exists():
        return newly_finalized

    for y, m in list_saved_months(root):
        if (y, m) >= cur_ym:
            continue
        p = state_path_for_month(root, y, m)
        if not p.exists():
            continue
        try:
            st = load_state(str(p))
        except Exception:
            # Never touch or overwrite unreadable/corrupt files
            continue
        if not st.finalized:
            finalize_month_state(st)
            save_state(st, str(p))
            newly_finalized.append((y, m))
    return newly_finalized
