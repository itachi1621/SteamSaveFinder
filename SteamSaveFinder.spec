# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building a single-file SteamSaveFinder.exe on Windows."""

from pathlib import Path

ROOT = Path(SPECPATH)

a = Analysis(
    [str(ROOT / "run_windows.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "assets" / "steam-save-finder.ico"), "assets"),
        (
            str(
                ROOT
                / "assets"
                / "icons"
                / "hicolor"
                / "256x256"
                / "apps"
                / "io.github.steamsavefinder.SteamSaveFinder.png"
            ),
            "assets/icons/hicolor/256x256/apps",
        ),
    ],
    hiddenimports=[
        "yaml",
        "steam_save_finder.platform_win",
        "steam_save_finder.gdrive",
        "steam_save_finder.updater",
        "steam_save_finder.agent",
        "steam_save_finder.remote",
    ],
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
    a.binaries,
    a.datas,
    [],
    name="SteamSaveFinder",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ROOT / "assets" / "steam-save-finder.ico"),
)
