# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building standalone Xcode-compliant macOS 牙科助理智慧排班.app."""

import os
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

datas = [
    (str(ROOT_DIR / "assets" / "AppIcon_1024.png"), "assets"),
    (str(ROOT_DIR / "assets" / "AppIcon.icns"), "assets"),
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
]

a = Analysis(
    [str(ROOT_DIR / "main.py")],
    pathex=[str(ROOT_DIR)],
    binaries=ortools_binaries,
    datas=datas,
    hiddenimports=ortools_hidden,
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
    target_arch=os.environ.get("TARGET_ARCH") or None,
    codesign_identity=os.environ.get("CODESIGN_IDENTITY") or None,
    entitlements_file=str(SPEC_DIR / "entitlements.plist") if os.environ.get("CODESIGN_IDENTITY") else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="DentalScheduler",
)

app = BUNDLE(
    coll,
    name="牙科助理智慧排班.app",
    icon=str(ROOT_DIR / "assets" / "AppIcon.icns"),
    bundle_identifier="com.dentalclinic.assistant-scheduler",
    info_plist={
        "CFBundleName": "牙科助理智慧排班",
        "CFBundleDisplayName": "牙科助理智慧排班",
        "CFBundleIdentifier": "com.dentalclinic.assistant-scheduler",
        "CFBundleVersion": "1.0.0",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundlePackageType": "APPL",
        "CFBundleExecutable": "DentalScheduler",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSSupportsAutomaticGraphicsSwitching": True,
        "LSApplicationCategoryType": "public.app-category.productivity",
    },
)
