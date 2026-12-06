"""Cross-platform (Windows + macOS) PySide6 Theme, Stylesheet, and Custom Widgets."""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
import sys
from typing import Optional

from PySide6 import QtCore, QtGui, QtWidgets


def app_base_dir() -> Path:
    """Return workspace root or PyInstaller executable directory for portable .exe/.app data."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def app_resource_dir() -> Path:
    """Return read-only bundled resource root (supports PyInstaller _MEIPASS and .app Resources)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        return Path(meipass)
    return app_base_dir()


def app_data_dir() -> Path:
    """Return writable data directory; Windows frozen builds store data in <install_dir>/data when writable."""
    if getattr(sys, "frozen", False) and sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "牙科助理智慧排班" / "data"
    if getattr(sys, "frozen", False) and sys.platform.startswith("win"):
        install_data = app_base_dir() / "data"
        try:
            install_data.mkdir(parents=True, exist_ok=True)
            probe = install_data / ".write_test"
            probe.write_text("", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return install_data
        except OSError:
            local_app_data = os.environ.get("LOCALAPPDATA")
            base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
            return base / "DentalAssistantScheduler" / "data"
    return app_base_dir() / "data"


def app_export_dir() -> Path:
    """Return default export directory for Excel/PDF/HTML files."""
    if getattr(sys, "frozen", False) and sys.platform == "darwin":
        desktop = Path.home() / "Desktop"
        return desktop if desktop.exists() else Path.home()
    if getattr(sys, "frozen", False) and sys.platform.startswith("win"):
        candidates: list[Path] = []
        qt_desktop = QtCore.QStandardPaths.writableLocation(
            QtCore.QStandardPaths.StandardLocation.DesktopLocation
        )
        if qt_desktop:
            candidates.append(Path(qt_desktop))
        candidates.append(Path.home() / "Desktop")
        for cand in candidates:
            try:
                if cand.exists():
                    return cand
            except OSError:
                continue
        return Path.home()
    return app_base_dir()


def app_icon_path() -> Path:
    """Return best available bundled app icon (high-res PNG first, then ICO)."""
    assets_dir = app_resource_dir() / "assets"
    for candidate in ("AppIcon_1024.png", "app_icon.ico"):
        p = assets_dir / candidate
        if p.exists():
            return p
    return assets_dir / "app_icon.ico"


def ui_font_family() -> str:
    """Return crisp native Traditional Chinese UI font for Windows, macOS, or Linux."""
    if sys.platform == "darwin":
        return "PingFang TC"
    if sys.platform.startswith("win"):
        return "Microsoft JhengHei UI"
    return "Noto Sans CJK TC"


COLORS = {
    "bg": "#F4F6FA",
    "surface": "#FFFFFF",
    "surface_alt": "#F8FAFC",
    "border": "#CBD5E1",
    "grid_line": "#94A3B8",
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
    "ALL_DAY": {"short": "全天", "badge": "全天", "bg": "#FEE2E2", "fg": "#991B1B", "border": "#EF4444"},
    "AM": {"short": "早診", "badge": "早", "bg": "#FEF3C7", "fg": "#92400E", "border": "#F59E0B"},
    "PM": {"short": "午診", "badge": "午", "bg": "#FFEDD5", "fg": "#9A3412", "border": "#F97316"},
    "EVE": {"short": "晚診", "badge": "晚", "bg": "#EDE9FE", "fg": "#5B21B6", "border": "#7C3AED"},
    "CUSTOM": {"short": "自訂", "badge": "自訂", "bg": "#E0E7FF", "fg": "#3730A3", "border": "#6366F1"},
}


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.strip().lstrip("#")
    if len(h) != 6:
        return (71, 85, 105)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _mix_with_white(rgb: tuple[int, int, int], ratio: float) -> str:
    r, g, b = rgb
    mr = int(round(255 * (1.0 - ratio) + r * ratio))
    mg = int(round(255 * (1.0 - ratio) + g * ratio))
    mb = int(round(255 * (1.0 - ratio) + b * ratio))
    return f"#{mr:02X}{mg:02X}{mb:02X}"


def _darken_hex(rgb: tuple[int, int, int], factor: float = 0.65) -> str:
    r, g, b = rgb
    return f"#{int(r * factor):02X}{int(g * factor):02X}{int(b * factor):02X}"


def _normalize_theme_doctor_code(code: str) -> str:
    c = (code or "").strip().upper()
    if c.startswith("DR."):
        c = c[3:].strip()
    if c == "L":
        return "I"
    return c


def get_doctor_style(code: str, color_hex: Optional[str] = None) -> dict[str, str]:
    norm_code = _normalize_theme_doctor_code(code)
    preset = DOCTOR_COLORS.get(norm_code)
    if preset and (not color_hex or color_hex.strip().upper() == preset["solid_bg"].upper()):
        return preset
    if color_hex and color_hex.strip():
        solid_bg = color_hex.strip()
        rgb = _hex_to_rgb(solid_bg)
        luminance = (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255.0
        solid_fg = "#0C4A56" if luminance > 0.72 else "#FFFFFF"
        border_col = _mix_with_white(rgb, 0.35)
        return {
            "solid_bg": solid_bg,
            "solid_fg": solid_fg,
            "bg": _mix_with_white(rgb, 0.12),
            "fg": _darken_hex(rgb, 0.62),
            "accent": solid_bg,
            "border": border_col,
            "primary": solid_bg,
            "name": preset["name"] if preset else norm_code,
        }
    return {
        "solid_bg": "#475569",
        "solid_fg": "#FFFFFF",
        "bg": "#E2E8F0",
        "fg": "#334155",
        "accent": "#475569",
        "border": "#CBD5E1",
        "primary": "#475569",
        "name": norm_code or code,
    }


def format_weekday_zh(date_str: str) -> str:
    d = dt.date.fromisoformat(date_str)
    return ["週一", "週二", "週三", "週四", "週五", "週六", "週日"][d.weekday()]


def format_short_date(date_str: str) -> str:
    parts = date_str.split("-")
    return f"{int(parts[1])}/{int(parts[2])} ({format_weekday_zh(date_str)})"


def clear_layout(layout: QtWidgets.QLayout) -> None:
    """Detach and schedule deletion of all child widgets immediately (prevents ghost overlays)."""
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def popups_enabled(widget: Optional[QtWidgets.QWidget]) -> bool:
    """Return False when parent MainWindow suppresses modal popups (e.g. automated tests)."""
    cur = widget
    while cur is not None:
        if hasattr(cur, "show_error_popup"):
            return bool(getattr(cur, "show_error_popup"))
        cur = cur.parentWidget()
    return True


def show_finalized_locked_info(
    widget: Optional[QtWidgets.QWidget],
    title: str = "已定案鎖死",
    message: str = "本月班表已定案鎖死，僅供查閱，無法修改。",
) -> None:
    """Show finalized-lock popup only when popups are enabled."""
    if popups_enabled(widget):
        QtWidgets.QMessageBox.information(widget, title, message)


def build_app_stylesheet(scale: float = 1.0) -> str:
    """Return lightweight, crisp, zero-blur Qt stylesheet scaled gracefully by `scale`."""
    font = ui_font_family()
    pt_body = max(8, round(9.5 * scale))
    pt_small = max(7, round(8.5 * scale))
    pt_title = max(11, round(13.0 * min(scale, 1.12)))
    pt_section = max(9, round(10.5 * scale))
    pt_tab_unsel = max(8, round(9.5 * min(scale, 1.10)))
    pt_tab_sel = max(11, round(12.5 * min(scale, 1.12)))
    tab_pad_v_unsel = max(4, round(5 * scale))
    tab_pad_h_unsel = max(9, round(11 * min(scale, 1.05)))
    tab_pad_v_sel = max(9, round(10 * scale))
    tab_pad_h_sel = max(15, round(18 * min(scale, 1.08)))

    return f"""
    QWidget {{
        font-family: "{font}";
        font-size: {pt_body}pt;
        color: {COLORS["text"]};
    }}
    QMainWindow, QDialog {{
        background-color: {COLORS["bg"]};
    }}
    QFrame#HeaderBar {{
        background-color: {COLORS["header_bg"]};
    }}
    QLabel#HeaderTitle {{
        color: {COLORS["header_fg"]};
        font-size: {pt_title}pt;
        font-weight: 700;
    }}
    QFrame#StatusStrip {{
        background-color: {COLORS["surface"]};
        border-bottom: 1px solid {COLORS["border"]};
    }}
    QFrame#Card {{
        background-color: {COLORS["surface"]};
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
    }}
    QFrame#SubCard {{
        background-color: {COLORS["surface_alt"]};
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
    }}
    QLabel#SectionTitle {{
        font-size: {pt_section}pt;
        font-weight: 700;
        color: {COLORS["text"]};
    }}
    QLabel#MutedText {{
        font-size: {pt_small}pt;
        color: {COLORS["text_muted"]};
    }}
    QTabWidget::pane {{
        border: 1px solid {COLORS["grid_line"]};
        background-color: {COLORS["bg"]};
        top: -1px;
    }}
    QTabBar::tab {{
        background-color: #E2E8F0;
        color: #475569;
        border: 1px solid #94A3B8;
        border-bottom: none;
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
        padding: {tab_pad_v_unsel}px {tab_pad_h_unsel}px;
        margin-top: 10px;
        margin-right: 4px;
        font-size: {pt_tab_unsel}pt;
        font-weight: 600;
    }}
    QTabBar::tab:selected {{
        background-color: #FFFFFF;
        color: {COLORS["primary"]};
        border: 2px solid {COLORS["primary"]};
        border-top: 4px solid {COLORS["primary"]};
        border-bottom: 2px solid #FFFFFF;
        border-top-left-radius: 8px;
        border-top-right-radius: 8px;
        padding: {tab_pad_v_sel}px {tab_pad_h_sel}px;
        margin-top: 0px;
        font-size: {pt_tab_sel}pt;
        font-weight: 800;
    }}
    QTabBar::tab:hover:!selected {{
        background-color: #CBD5E1;
        color: #0F172A;
    }}
    QPushButton {{
        background-color: {COLORS["surface"]};
        color: {COLORS["text"]};
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        padding: 4px 10px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background-color: #EEF2FF;
        border-color: {COLORS["primary"]};
    }}
    QPushButton#PrimaryBtn {{
        background-color: {COLORS["primary"]};
        color: #FFFFFF;
        border: 1px solid {COLORS["primary"]};
        font-weight: 700;
    }}
    QPushButton#PrimaryBtn:hover {{
        background-color: {COLORS["primary_hover"]};
    }}
    QPushButton#SuccessBtn {{
        background-color: {COLORS["success"]};
        color: #FFFFFF;
        border: 1px solid {COLORS["success"]};
        font-weight: 700;
    }}
    QPushButton#SuccessBtn:hover {{
        background-color: {COLORS["success_hover"]};
    }}
    QPushButton#DangerBtn {{
        background-color: {COLORS["danger"]};
        color: #FFFFFF;
        border: 1px solid {COLORS["danger"]};
        font-weight: 700;
    }}
    QPushButton#DangerBtn:hover {{
        background-color: {COLORS["danger_hover"]};
    }}
    QPushButton#DarkBtn {{
        background-color: #334155;
        color: #FFFFFF;
        border: 1px solid #475569;
        font-weight: 700;
    }}
    QPushButton#DarkBtn:hover {{
        background-color: #475569;
    }}
    QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
        background-color: {COLORS["surface"]};
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        padding: 3px 6px;
    }}
    QTableWidget {{
        background-color: {COLORS["surface"]};
        gridline-color: {COLORS["border"]};
        border: 1px solid {COLORS["border"]};
        selection-background-color: {COLORS["primary_soft"]};
        selection-color: {COLORS["text"]};
    }}
    QHeaderView::section {{
        background-color: #EEF2F6;
        color: {COLORS["text"]};
        font-weight: 700;
        border: none;
        border-right: 1px solid {COLORS["border"]};
        border-bottom: 1px solid {COLORS["border"]};
        padding: 4px 6px;
    }}
    QGroupBox {{
        background-color: {COLORS["surface"]};
        border: 1px solid {COLORS["border"]};
        border-radius: 4px;
        margin-top: 10px;
        padding-top: 8px;
        font-weight: 700;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 4px;
    }}
    QScrollArea {{
        border: none;
        background: transparent;
    }}
    """


class ToggleSwitch(QtWidgets.QAbstractButton):
    """Smooth native QPainter pill switch: Checked = Red (#DC2626), Unchecked = Gray (#CBD5E1)."""

    def __init__(
        self,
        parent: Optional[QtWidgets.QWidget] = None,
        initial: bool = False,
        on_text: str = "已鎖定 🔒",
        off_text: str = "未鎖定 🔓",
        on_color: str = COLORS["danger"],
    ):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(bool(initial))
        self._on_text = on_text
        self._off_text = off_text
        self._on_color = on_color
        self._scale = 1.0
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(112, 26)

    def set_scale(self, scale: float) -> None:
        self._scale = max(0.85, min(1.25, float(scale)))
        self.setFixedSize(round(112 * self._scale), round(26 * self._scale))
        self.update()

    def set_on_color(self, color: str) -> None:
        if self._on_color != color:
            self._on_color = color
            self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        r = h / 2.0
        checked = self.isChecked()

        track_color = QtGui.QColor(self._on_color if checked else "#CBD5E1")
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(track_color)
        p.drawRoundedRect(QtCore.QRectF(0, 0, w, h), r, r)

        pad = max(2.0, 3.0 * self._scale)
        knob_d = h - pad * 2.0
        knob_x = (w - pad - knob_d) if checked else pad

        p.setPen(QtGui.QPen(QtGui.QColor("#E2E8F0"), 1.0))
        p.setBrush(QtGui.QColor("#FFFFFF"))
        p.drawEllipse(QtCore.QRectF(knob_x, pad, knob_d, knob_d))

        f = QtGui.QFont(ui_font_family(), max(7, round(8.5 * self._scale)), QtGui.QFont.Weight.Bold)
        p.setFont(f)
        p.setPen(QtGui.QColor("#FFFFFF" if checked else "#334155"))
        if checked:
            text_rect = QtCore.QRectF(pad + 2, 0, knob_x - pad - 4, h)
            p.drawText(text_rect, QtCore.Qt.AlignmentFlag.AlignCenter, self._on_text)
        else:
            text_rect = QtCore.QRectF(knob_x + knob_d + 2, 0, w - (knob_x + knob_d) - pad - 4, h)
            p.drawText(text_rect, QtCore.Qt.AlignmentFlag.AlignCenter, self._off_text)
