# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building standalone Windows 64-bit 牙科助理智慧排班系統."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
ROOT_DIR = SPEC_DIR.parents[1]

ortools_binaries = collect_dynamic_libs("ortools")
ortools_hidden = (
    collect_submodules("ortools.sat")
    + collect_submodules("ortools.util")
    + ["ortools.init.python.init"]
)
openpyxl_hidden = collect_submodules("openpyxl")

datas = [
    (str(ROOT_DIR / "assets" / "AppIcon_1024.png"), "assets"),
    (str(ROOT_DIR / "assets" / "app_icon.ico"), "assets"),
]

excludes = [
    "tkinter",
    "_tkinter",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQml",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "matplotlib",
    "scipy",
    "IPython",
    "jupyter",
]

a = Analysis(
    [str(ROOT_DIR / "main.py")],
    pathex=[str(ROOT_DIR)],
    binaries=ortools_binaries,
    datas=datas,
    hiddenimports=ortools_hidden + openpyxl_hidden + ["dental_scheduler.qt_ui.guided_portal"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DentalScheduler",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    icon=str(ROOT_DIR / "assets" / "app_icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="DentalScheduler",
)
