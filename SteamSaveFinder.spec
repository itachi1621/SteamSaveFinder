# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building SteamSaveFinder.exe on Windows."""

from pathlib import Path

ROOT = Path(SPECPATH)

a = Analysis(
    [str(ROOT / "run_windows.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "assets" / "steam-save-finder.ico"), "assets"),
        (
            str(ROOT / "assets" / "icons" / "hicolor" / "256x256" / "apps" / "io.github.steamsavefinder.SteamSaveFinder.png"),
            "assets/icons/hicolor/256x256/apps",
        ),
    ],
    hiddenimports=["yaml", "steam_save_finder.platform_win"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["gi", "tkinter", "PyQt5", "PyQt6"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SteamSaveFinder",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon=str(ROOT / "assets" / "steam-save-finder.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="SteamSaveFinder",
)
