"""Visual theme, HiDPI awareness, ResponsiveScaleManager, and reusable modern Tkinter widgets."""

from __future__ import annotations

import ctypes
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Optional


# ---------------------------------------------------------------------------
# Windows Per-Monitor HiDPI Awareness (call BEFORE tk.Tk())
# ---------------------------------------------------------------------------
_HIDPI_INITIALIZED = False


def enable_hidpi_awareness() -> None:
    """Enable crisp Windows Per-Monitor DPI awareness so OS never blurry-bitmaps the GUI."""
    global _HIDPI_INITIALIZED
    if _HIDPI_INITIALIZED:
        return
    _HIDPI_INITIALIZED = True
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Color Palette (Clean Medical / Modern SaaS Light Theme)
# ---------------------------------------------------------------------------
COLORS = {
    "bg": "#F4F6FA",
    "surface": "#FFFFFF",
    "surface_alt": "#F8FAFC",
    "surface_hover": "#EEF2FF",
    "border": "#DCE3EE",
    "border_strong": "#CBD5E1",
    "text": "#0F172A",
    "text_muted": "#475569",
    "text_subtle": "#64748B",
    "primary": "#2563EB",
    "primary_hover": "#1D4ED8",
    "primary_soft": "#DBEAFE",
    "success": "#059669",
    "success_hover": "#047857",
    "success_soft": "#D1FAE5",
    "warning": "#D97706",
    "warning_soft": "#FEF3C7",
    "warning_border": "#F59E0B",
    "danger": "#DC2626",
    "danger_hover": "#B91C1C",
    "danger_soft": "#FEE2E2",
    "purple": "#7C3AED",
    "purple_soft": "#EDE9FE",
    "header_bg": "#0F172A",
    "header_fg": "#F8FAFC",
    "weekend_bg": "#F8FAFC",
    "today_bg": "#EFF6FF",
    "locked_bg": "#FFF7ED",
    "locked_border": "#FB923C",
}

DOCTOR_COLORS = {
    "K": {
        "solid_bg": "#15803D",
        "solid_fg": "#FFFFFF",
        "bg": "#DCFCE7",
        "fg": "#166534",
        "accent": "#86EFAC",
        "border": "#86EFAC",
        "primary": "#15803D",
        "name": "郭俊良",
    },
    "C": {
        "solid_bg": "#DB2777",
        "solid_fg": "#FFFFFF",
        "bg": "#FCE7F3",
        "fg": "#9D174D",
        "accent": "#F9A8D4",
        "border": "#F9A8D4",
        "primary": "#DB2777",
        "name": "張齡之",
    },
    "N": {
        "solid_bg": "#EA580C",
        "solid_fg": "#FFFFFF",
        "bg": "#FFEDD5",
        "fg": "#9A3412",
        "accent": "#FDBA74",
        "border": "#FDBA74",
        "primary": "#EA580C",
        "name": "鈕憶華",
    },
    "I": {
        "solid_bg": "#7E22CE",
        "solid_fg": "#FFFFFF",
        "bg": "#F3E8FF",
        "fg": "#6B21A8",
        "accent": "#D8B4FE",
        "border": "#D8B4FE",
        "primary": "#7E22CE",
        "name": "林依靜",
    },
    "P": {
        "solid_bg": "#0284C7",
        "solid_fg": "#FFFFFF",
        "bg": "#E0F2FE",
        "fg": "#075985",
        "accent": "#7DD3FC",
        "border": "#7DD3FC",
        "primary": "#0284C7",
        "name": "張沛縈",
    },
    "X": {
        "solid_bg": "#0F766E",
        "solid_fg": "#FFFFFF",
        "bg": "#CCFBF1",
        "fg": "#115E59",
        "accent": "#5EEAD4",
        "border": "#5EEAD4",
        "primary": "#0F766E",
        "name": "林宜萱",
    },
}

LEAVE_CATEGORY_STYLES = {
    "scheduled_off": {
        "label": "排休",
        "button_text": "排休日",
        "bg": "#EDE9FE",
        "fg": "#5B21B6",
        "solid_bg": "#7C3AED",
        "solid_fg": "#FFFFFF",
        "border": "#A78BFA",
        "credit": 0,
    },
    "annual_leave": {
        "label": "特休",
        "button_text": "特休日",
        "bg": "#FEE2E2",
        "fg": "#991B1B",
        "solid_bg": "#DC2626",
        "solid_fg": "#FFFFFF",
        "border": "#F87171",
        "credit": 2,
    },
}

TIER_COLORS = {
    1: {"bg": "#D1FAE5", "fg": "#065F46", "border": "#10B981"},
    2: {"bg": "#FEF3C7", "fg": "#92400E", "border": "#F59E0B"},
    3: {"bg": "#DBEAFE", "fg": "#1E40AF", "border": "#3B82F6"},
    4: {"bg": "#EDE9FE", "fg": "#5B21B6", "border": "#8B5CF6"},
}

LEAVE_SCOPE_STYLES = {
    "ALL_DAY": {"short": "全天", "bg": "#FEE2E2", "fg": "#991B1B", "border": "#EF4444"},
    "AM": {"short": "早診", "bg": "#FEF3C7", "fg": "#92400E", "border": "#F59E0B"},
    "PM": {"short": "午診", "bg": "#FFEDD5", "fg": "#9A3412", "border": "#F97316"},
    "EVE": {"short": "晚診", "bg": "#EDE9FE", "fg": "#5B21B6", "border": "#7C3AED"},
    "CUSTOM": {"short": "自訂", "bg": "#E0E7FF", "fg": "#3730A3", "border": "#6366F1"},
}

FONT_FAMILY = "Microsoft JhengHei UI"

# Base point sizes at scale = 1.00 (scaled gently by active_font_scale ONLY — never double-scaled with DPI)
BASE_FONT_SPECS: dict[str, tuple[float, str]] = {
    "title": (14.5, "bold"),
    "h1": (11.0, "bold"),
    "subtitle": (11.0, "bold"),
    "h2": (10.0, "bold"),
    "section": (10.0, "bold"),
    "body": (9.0, "normal"),
    "body_bold": (9.0, "bold"),
    "small": (8.2, "normal"),
    "small_bold": (8.2, "bold"),
    "pill": (8.0, "bold"),
    "day_num": (8.0, "bold"),
    "tiny": (7.4, "normal"),
    "kpi": (15.5, "bold"),
}

ZOOM_CHOICES: list[tuple[str, str]] = [
    ("auto", "自動"),
    ("0.90", "90%"),
    ("1.00", "100%"),
    ("1.10", "110%"),
    ("1.20", "120%"),
]
ZOOM_LABEL_TO_MODE = {label: mode for mode, label in ZOOM_CHOICES}
ZOOM_MODE_TO_LABEL = {mode: label for mode, label in ZOOM_CHOICES}

MIN_FONT_SCALE = 0.85
MAX_FONT_SCALE = 1.20

# Live font map — populated with real named tkfont.Font instances on apply_theme(root)
FONTS: dict[str, object] = {
    name: (FONT_FAMILY, max(7, round(size)), weight)
    for name, (size, weight) in BASE_FONT_SPECS.items()
}


def compute_auto_font_scale(logical_w: float, logical_h: float) -> float:
    """Compute a gentle, clamped typography scale factor based on logical viewport dimensions.

    Because Tkinter point-based fonts already scale with monitor DPI (`tk scaling = dpi/72`),
    this factor ONLY adapts cleanly to compact vs spacious logical viewports without ugly blow-up.
    """
    if logical_h < 780 or logical_w < 1200:
        scale = 0.88
    elif logical_h < 880 or logical_w < 1360:
        scale = 0.94
    elif logical_h < 1180 and logical_w < 1850:
        scale = 1.00
    elif logical_h < 1380:
        scale = 1.08
    else:
        scale = 1.15
    return max(MIN_FONT_SCALE, min(MAX_FONT_SCALE, round(scale, 2)))


class ResponsiveScaleManager:
    """Centralized DPI-aware typography & pixel-metric scale manager without double-scaling."""

    def __init__(self, root: tk.Misc, style: Optional[ttk.Style] = None):
        self.root = root
        self.style = style
        self.mode: str = "auto"  # "auto" or numeric string like "0.90", "1.00", "1.10", "1.20"

        self.dpi: float = self._read_dpi()
        self.dpi_ratio: float = max(1.0, self.dpi / 96.0)
        self.screen_w: int = max(800, root.winfo_screenwidth())
        self.screen_h: int = max(600, root.winfo_screenheight())
        self.logical_screen_w: float = self.screen_w / self.dpi_ratio
        self.logical_screen_h: float = self.screen_h / self.dpi_ratio

        self.active_font_scale: float = compute_auto_font_scale(self.logical_screen_w, self.logical_screen_h)
        self.px_scale: float = self.dpi_ratio * self.active_font_scale

        self.fonts: dict[str, tkfont.Font] = {}
        self._listeners: list[Callable[[ResponsiveScaleManager], None]] = []
        self._init_named_fonts()

    def _read_dpi(self) -> float:
        try:
            dpi = float(self.root.winfo_fpixels("1i"))
            return dpi if 72.0 <= dpi <= 480.0 else 96.0
        except Exception:
            return 96.0

    def _init_named_fonts(self) -> None:
        self.fonts.clear()
        for key, (base_pt, weight) in BASE_FONT_SPECS.items():
            pt = self._scaled_pt(base_pt, self.active_font_scale)
            self.fonts[key] = tkfont.Font(root=self.root, family=FONT_FAMILY, size=pt, weight=weight)
        # Update shared FONTS dict so all modules reference the active root's named tkfont.Font instances
        FONTS.clear()
        FONTS.update(self.fonts)

    @staticmethod
    def _scaled_pt(base_pt: float, font_scale: float) -> int:
        return max(7, int(round(base_pt * font_scale)))

    def px(self, base_px: float, minimum: int = 1) -> int:
        """Scale a 96-DPI pixel metric cleanly by dpi_ratio * active_font_scale."""
        return max(minimum, int(round(base_px * self.px_scale)))

    def register_listener(self, callback: Callable[[ResponsiveScaleManager], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def current_label(self) -> str:
        if self.mode == "auto":
            return "自動"
        return ZOOM_MODE_TO_LABEL.get(self.mode, f"{int(round(self.active_font_scale * 100))}%")

    def set_mode(self, mode: str, viewport_w: Optional[int] = None, viewport_h: Optional[int] = None) -> bool:
        """Set scaling mode ('auto' or '0.90'/'1.00'/'1.10'/'1.20') and apply live if changed."""
        if mode in ZOOM_LABEL_TO_MODE:
            mode = ZOOM_LABEL_TO_MODE[mode]
        self.mode = mode
        if mode == "auto":
            return self.update_for_viewport(
                viewport_w or self._current_viewport_w(),
                viewport_h or self._current_viewport_h(),
                force=True,
            )
        try:
            target = float(mode)
        except ValueError:
            target = 1.0
        return self._apply_font_scale(target)

    def step_zoom(self, delta: float) -> bool:
        """Adjust manual zoom smoothly by +/- delta (e.g. +0.10 or -0.10), clamped to [0.85, 1.20]."""
        target = max(MIN_FONT_SCALE, min(MAX_FONT_SCALE, round(self.active_font_scale + delta, 2)))
        self.mode = f"{target:.2f}"
        return self._apply_font_scale(target)

    def update_for_viewport(self, width_px: int, height_px: int, force: bool = False) -> bool:
        """Recalculate auto scale for a physical window viewport (only when mode == 'auto')."""
        if self.mode != "auto" and not force:
            return False
        self.dpi = self._read_dpi()
        self.dpi_ratio = max(1.0, self.dpi / 96.0)
        logical_w = max(640.0, width_px / self.dpi_ratio)
        logical_h = max(480.0, height_px / self.dpi_ratio)
        target = compute_auto_font_scale(logical_w, logical_h)
        return self._apply_font_scale(target, force=force)

    def _current_viewport_w(self) -> int:
        try:
            w = self.root.winfo_width()
            return w if w > 200 else self.screen_w
        except Exception:
            return self.screen_w

    def _current_viewport_h(self) -> int:
        try:
            h = self.root.winfo_height()
            return h if h > 200 else self.screen_h
        except Exception:
            return self.screen_h

    def _apply_font_scale(self, target_scale: float, force: bool = False) -> bool:
        clamped = max(MIN_FONT_SCALE, min(MAX_FONT_SCALE, round(target_scale, 2)))
        new_px = self.dpi_ratio * clamped
        if not force and abs(clamped - self.active_font_scale) < 0.005 and abs(new_px - self.px_scale) < 0.005:
            return False

        self.active_font_scale = clamped
        self.px_scale = new_px

        for key, (base_pt, _weight) in BASE_FONT_SPECS.items():
            f = self.fonts.get(key)
            if f is not None:
                f.configure(size=self._scaled_pt(base_pt, self.active_font_scale))

        if self.style is not None:
            configure_ttk_metrics(self.style, self)

        for cb in list(self._listeners):
            try:
                cb(self)
            except Exception:
                pass
        return True

    def compute_initial_geometry(self) -> tuple[int, int, int, int, int, int]:
        """Return (w, h, x, y, min_w, min_h) clamped safely to <=92% of screen bounds."""
        max_w = int(self.screen_w * 0.92)
        max_h = int(self.screen_h * 0.90)
        ideal_w = int(round(1420 * self.dpi_ratio))
        ideal_h = int(round(880 * self.dpi_ratio))
        w = max(860, min(max_w, ideal_w))
        h = max(600, min(max_h, ideal_h))
        x = max(10, (self.screen_w - w) // 2)
        y = max(10, (self.screen_h - h) // 2 - 12)
        min_w = min(w, max(780, min(int(round(860 * self.dpi_ratio)), int(self.screen_w * 0.82))))
        min_h = min(h, max(520, min(int(round(560 * self.dpi_ratio)), int(self.screen_h * 0.80))))
        return (w, h, x, y, min_w, min_h)

    def clamp_dialog_size(self, base_w: int, base_h: int) -> tuple[int, int]:
        """Scale a dialog's desired size by px_scale and clamp to <=90% of screen."""
        w = min(int(self.screen_w * 0.90), self.px(base_w, minimum=320))
        h = min(int(self.screen_h * 0.88), self.px(base_h, minimum=240))
        return (w, h)


def get_scale_manager(widget: Optional[tk.Misc] = None) -> Optional[ResponsiveScaleManager]:
    if widget is None:
        return None
    try:
        top = widget.winfo_toplevel()
        mgr = getattr(top, "_scale_manager", None)
        if mgr is not None:
            return mgr
        master = getattr(top, "master", None)
        if master is not None:
            return getattr(master.winfo_toplevel(), "_scale_manager", None)
    except Exception:
        pass
    return None


def get_doctor_style(code: str) -> dict[str, str]:
    norm_code = (code or "").strip().upper()
    if norm_code.startswith("DR."):
        norm_code = norm_code[3:].strip()
    if norm_code == "L":
        norm_code = "I"
    return DOCTOR_COLORS.get(
        norm_code,
        {
            "solid_bg": "#475569",
            "solid_fg": "#FFFFFF",
            "bg": "#E2E8F0",
            "fg": "#334155",
            "accent": "#475569",
            "border": "#CBD5E1",
            "primary": "#475569",
            "name": norm_code or code,
        },
    )


def configure_ttk_metrics(style: ttk.Style, mgr: ResponsiveScaleManager) -> None:
    """Update pixel-based ttk metrics (Treeview rowheight, paddings) cleanly for current px_scale."""
    row_h = mgr.px(25, minimum=20)
    tab_px = mgr.px(12, minimum=8)
    tab_py_unsel = mgr.px(4, minimum=2)
    tab_py_sel = mgr.px(7, minimum=4)
    tab_rise = mgr.px(5, minimum=3)
    btn_px = mgr.px(9, minimum=6)
    btn_py = mgr.px(4, minimum=2)

    style.configure("TNotebook", tabmargins=[4, tab_rise + 2, 4, 0])
    style.configure("TNotebook.Tab", padding=[tab_px, tab_py_unsel], font=mgr.fonts["body_bold"])
    style.map(
        "TNotebook.Tab",
        expand=[("selected", [1, tab_rise, 1, 0]), ("!selected", [0, 0, 0, 0])],
        padding=[
            ("selected", [tab_px + 2, tab_py_sel, tab_px + 2, tab_py_sel]),
            ("!selected", [tab_px, tab_py_unsel, tab_px, tab_py_unsel]),
        ],
    )
    style.configure("TButton", padding=[btn_px, btn_py], font=mgr.fonts["body"])
    style.configure("Primary.TButton", padding=[btn_px + 2, btn_py + 1], font=mgr.fonts["body_bold"])
    style.configure("Success.TButton", padding=[btn_px + 2, btn_py + 1], font=mgr.fonts["body_bold"])
    style.configure("Danger.TButton", padding=[btn_px, btn_py], font=mgr.fonts["body_bold"])
    style.configure("Treeview", rowheight=row_h, font=mgr.fonts["body"])
    style.configure("Treeview.Heading", padding=[mgr.px(6, 4), mgr.px(4, 3)], font=mgr.fonts["body_bold"])


def apply_theme(root: tk.Misc, scale_manager: Optional[ResponsiveScaleManager] = None) -> tuple[ttk.Style, ResponsiveScaleManager]:
    """Configure ttk styles & ResponsiveScaleManager for a cohesive, crisp HiDPI desktop app."""
    style = ttk.Style(root)
    available = style.theme_names()
    if "clam" in available:
        style.theme_use("clam")

    mgr = scale_manager if scale_manager is not None else ResponsiveScaleManager(root, style=style)
    mgr.style = style
    setattr(root, "_scale_manager", mgr)

    root.option_add("*Font", mgr.fonts["body"])

    style.configure(".", background=COLORS["bg"], foreground=COLORS["text"], font=mgr.fonts["body"])
    style.configure("TFrame", background=COLORS["bg"])
    style.configure("Card.TFrame", background=COLORS["surface"], relief="flat")
    style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["text"], font=mgr.fonts["body"])
    style.configure("Card.TLabel", background=COLORS["surface"], foreground=COLORS["text"])
    style.configure("Muted.TLabel", background=COLORS["surface"], foreground=COLORS["text_muted"], font=mgr.fonts["small"])
    style.configure("Section.TLabel", background=COLORS["surface"], foreground=COLORS["text"], font=mgr.fonts["section"])
    style.configure("TPanedwindow", background=COLORS["bg"])
    style.configure("Sash", sashthickness=max(5, mgr.px(6)), gripcount=0, background=COLORS["border"])

    # Notebook tabs: selected tab is taller & pure white; unselected tabs are shorter & gray
    style.configure("TNotebook", background=COLORS["bg"], borderwidth=0, tabmargins=[4, 7, 4, 0])
    style.configure(
        "TNotebook.Tab",
        background="#D1D5DB",
        foreground="#4B5563",
        borderwidth=1,
        bordercolor="#9CA3AF",
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", "#FFFFFF"), ("active", "#E5E7EB")],
        foreground=[("selected", "#0F172A"), ("active", "#1F2937")],
        bordercolor=[("selected", "#94A3B8")],
    )

    # Buttons
    style.configure(
        "TButton",
        background=COLORS["surface"],
        foreground=COLORS["text"],
        bordercolor=COLORS["border_strong"],
        lightcolor=COLORS["surface"],
        darkcolor=COLORS["border"],
    )
    style.map("TButton", background=[("active", COLORS["surface_hover"])])

    style.configure(
        "Primary.TButton",
        background=COLORS["primary"],
        foreground="#FFFFFF",
        bordercolor=COLORS["primary"],
    )
    style.map(
        "Primary.TButton",
        background=[("active", COLORS["primary_hover"]), ("disabled", "#94A3B8")],
        foreground=[("disabled", "#F8FAFC")],
    )

    style.configure(
        "Success.TButton",
        background=COLORS["success"],
        foreground="#FFFFFF",
        bordercolor=COLORS["success"],
    )
    style.map("Success.TButton", background=[("active", COLORS["success_hover"])])

    style.configure(
        "Danger.TButton",
        background=COLORS["danger"],
        foreground="#FFFFFF",
        bordercolor=COLORS["danger"],
    )
    style.map("Danger.TButton", background=[("active", COLORS["danger_hover"])])

    # Treeview
    style.configure(
        "Treeview",
        background=COLORS["surface"],
        fieldbackground=COLORS["surface"],
        foreground=COLORS["text"],
        bordercolor=COLORS["border"],
    )
    style.configure(
        "Treeview.Heading",
        background="#EEF2F6",
        foreground=COLORS["text"],
        relief="flat",
    )
    style.map("Treeview", background=[("selected", COLORS["primary_soft"])], foreground=[("selected", COLORS["text"])])

    style.configure("TCombobox", fieldbackground=COLORS["surface"], padding=[4, 2])
    style.configure("TEntry", fieldbackground=COLORS["surface"], padding=[4, 2])
    style.configure("TSpinbox", fieldbackground=COLORS["surface"], padding=[4, 2])
    style.configure("TLabelframe", background=COLORS["surface"], bordercolor=COLORS["border"])
    style.configure("TLabelframe.Label", background=COLORS["surface"], foreground=COLORS["text"], font=mgr.fonts["section"])

    configure_ttk_metrics(style, mgr)
    return style, mgr


class ToggleSwitch(tk.Canvas):
    """Modern pill-shaped visual toggle switch that adapts smoothly to HiDPI / zoom scale."""

    def __init__(
        self,
        parent: tk.Misc,
        initial: bool = False,
        command: Optional[Callable[[bool], None]] = None,
        on_text: str = "已鎖定 🔒",
        off_text: str = "未鎖定 🔓",
        width: int = 114,
        height: int = 26,
        bg: str = COLORS["surface"],
        px_scale: Optional[float] = None,
        on_color: str = COLORS["danger"],
    ):
        mgr = get_scale_manager(parent)
        scale = px_scale if px_scale is not None else (mgr.px_scale if mgr is not None else 1.0)
        self._base_width = width
        self._base_height = height
        self._px_scale = scale
        self._on_color = on_color
        sw_w = max(84, int(round(width * scale)))
        sw_h = max(22, int(round(height * scale)))

        super().__init__(
            parent,
            width=sw_w,
            height=sw_h,
            bg=bg,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self._value = bool(initial)
        self._command = command
        self._on_text = on_text
        self._off_text = off_text
        self._sw_width = sw_w
        self._sw_height = sw_h
        self.bind("<Button-1>", self._on_click)
        self.bind("<space>", self._on_click)
        self._redraw()

    def set_scale(self, px_scale: float) -> None:
        """Rescale switch dimensions cleanly for live DPI/zoom changes."""
        self._px_scale = max(0.75, float(px_scale))
        self._sw_width = max(84, int(round(self._base_width * self._px_scale)))
        self._sw_height = max(22, int(round(self._base_height * self._px_scale)))
        self.configure(width=self._sw_width, height=self._sw_height)
        self._redraw()

    def get(self) -> bool:
        return self._value

    def set(self, value: bool, trigger: bool = False) -> None:
        self._value = bool(value)
        self._redraw()
        if trigger and self._command is not None:
            self._command(self._value)

    def _on_click(self, _event: Optional[tk.Event] = None) -> None:
        self._value = not self._value
        self._redraw()
        if self._command is not None:
            self._command(self._value)

    def _redraw(self) -> None:
        self.delete("all")
        w, h = self._sw_width, self._sw_height
        r = h // 2
        track_color = self._on_color if self._value else "#CBD5E1"
        text_color = "#FFFFFF" if self._value else "#334155"

        # Rounded pill background
        self.create_oval(1, 1, h - 1, h - 1, fill=track_color, outline=track_color)
        self.create_oval(w - h + 1, 1, w - 1, h - 1, fill=track_color, outline=track_color)
        self.create_rectangle(r, 1, w - r, h - 1, fill=track_color, outline=track_color)

        # Sliding white knob + label
        pad = max(2, int(round(3 * self._px_scale)))
        knob_d = h - pad * 2
        if self._value:
            kx = w - pad - knob_d
            self.create_text(
                (kx + pad) / 2,
                h / 2,
                text=self._on_text,
                fill=text_color,
                font=FONTS["small_bold"],
            )
        else:
            kx = pad
            self.create_text(
                (kx + knob_d + w - pad) / 2,
                h / 2,
                text=self._off_text,
                fill=text_color,
                font=FONTS["small_bold"],
            )
        self.create_oval(kx, pad, kx + knob_d, pad + knob_d, fill="#FFFFFF", outline="#E2E8F0", width=1)


class ScrollableFrame(tk.Frame):
    """Reusable vertically scrollable container with smart mousewheel support."""

    def __init__(self, parent: tk.Misc, bg: str = COLORS["bg"], auto_hide_scrollbar: bool = False, **kwargs):
        super().__init__(parent, bg=bg, **kwargs)
        self._auto_hide = auto_hide_scrollbar
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.v_scroll = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._window_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self._on_yscroll)

        self.canvas.pack(side="left", fill="both", expand=True)
        if not auto_hide_scrollbar:
            self.v_scroll.pack(side="right", fill="y")

        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)

    def _on_yscroll(self, first: str, last: str) -> None:
        self.v_scroll.set(first, last)
        if self._auto_hide:
            if float(first) <= 0.001 and float(last) >= 0.999:
                if self.v_scroll.winfo_ismapped():
                    self.v_scroll.pack_forget()
            else:
                if not self.v_scroll.winfo_ismapped():
                    self.v_scroll.pack(side="right", fill="y")

    def _on_inner_configure(self, _event: tk.Event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self._window_id, width=event.width)

    def _bind_wheel(self, _event: tk.Event) -> None:
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)

    def _unbind_wheel(self, _event: tk.Event) -> None:
        self.canvas.unbind_all("<MouseWheel>")

    def _on_mousewheel(self, event: tk.Event) -> None:
        if self.canvas.winfo_exists():
            first, last = self.canvas.yview()
            if first <= 0.0 and last >= 1.0:
                return
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")


def make_pill(
    parent: tk.Misc,
    text: str,
    bg: str,
    fg: str,
    font: object = None,
    padx: int = 8,
    pady: int = 2,
) -> tk.Label:
    return tk.Label(
        parent,
        text=text,
        bg=bg,
        fg=fg,
        font=font if font is not None else FONTS["pill"],
        padx=padx,
        pady=pady,
    )


def format_weekday_zh(date_str: str) -> str:
    """Return Traditional Chinese weekday label like '週五' for YYYY-MM-DD."""
    import datetime as _dt

    dt = _dt.date.fromisoformat(date_str)
    names = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]
    return names[dt.weekday()]


def format_short_date(date_str: str) -> str:
    """Format '2027-01-05' -> '1/5 (週二)'."""
    parts = date_str.split("-")
    m = int(parts[1])
    d = int(parts[2])
    return f"{m}/{d} ({format_weekday_zh(date_str)})"
