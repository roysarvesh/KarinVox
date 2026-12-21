# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for KarinVox v1.5.0 native windowed desktop application.

Bundles:
  - apps/native/karinvox_app.py (entrypoint)
  - apps/native/core_engine.py
  - apps/native/overlay_window.py
  - apps/native/app_catalog.py

Build on target OS with:
  pyinstaller --clean packaging/karinvox.spec
"""

from pathlib import Path
import sys

block_cipher = None

REPO_ROOT = Path(SPECPATH).resolve().parent if "SPECPATH" in globals() else Path.cwd()
NATIVE_DIR = REPO_ROOT / "apps" / "native"
ENTRYPOINT = str(NATIVE_DIR / "karinvox_app.py")

sibling_modules = [
    "core_engine.py",
    "overlay_window.py",
    "app_catalog.py",
]

datas = []
for filename in sibling_modules:
    src = NATIVE_DIR / filename
    if src.is_file():
        datas.append((str(src), "."))

manifest = REPO_ROOT / "models" / "MANIFEST.sha256.json"
if manifest.is_file():
    datas.append((str(manifest), "models"))

hiddenimports = [
    "core_engine",
    "overlay_window",
    "app_catalog",
    "PyQt5.QtCore",
    "PyQt5.QtGui",
    "PyQt5.QtWidgets",
    "PIL",
    "mss",
    "faster_whisper",
]

if sys.platform.startswith("linux"):
    hiddenimports.extend(["Xlib", "Xlib.display", "Xlib.ext.xtest"])
elif sys.platform == "win32":
    hiddenimports.append("pyautogui")

a = Analysis(
    [ENTRYPOINT],
    pathex=[str(NATIVE_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "pandas"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="KarinVox",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="KarinVox",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="KarinVox.app",
        icon=None,
        bundle_identifier="local.karinvox.desktop",
        info_plist={
            "CFBundleDisplayName": "KarinVox",
            "CFBundleShortVersionString": "1.5.0",
            "CFBundleVersion": "1.5.0",
            "NSHighResolutionCapable": True,
            "NSMicrophoneUsageDescription": (
                "KarinVox uses your microphone locally for offline voice commands."
            ),
            "NSScreenCaptureUsageDescription": (
                "KarinVox reads screen pixels locally to draw guidance overlays offline."
            ),
        },
    )
