# -*- mode: python ; coding: utf-8 -*-
"""
Universal cross-platform PyInstaller spec for Jarvis Assistant (Windows, macOS, Linux, ChromeOS).
Bundles Python + all libraries + src/ + models/ + voices/ + piper/ into a completely standalone
executable that runs independently with NO Python installation required.

Build modes:
  - Windows / Linux / ChromeOS: JARVIS_ONEFILE=1 (default) -> single standalone binary
      Windows:        dist/JarvisAssistant.exe
      Linux/ChromeOS: dist/jarvis-assistant
  - macOS (darwin): standalone dist/JarvisAssistant.app bundle -> macos/JarvisAssistant.dmg
"""

import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
ENTRYPOINT = str(ROOT / "interactive_speech_assistant.py")
IS_DARWIN = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
ONEFILE = (os.environ.get("JARVIS_ONEFILE", "1") == "1") and (not IS_DARWIN)

APP_EXE_NAME = "jarvis-assistant" if IS_LINUX else "JarvisAssistant"

datas = [
    (str(ROOT / "src" / "web"), "src/web"),
]
for optional_file in ("prompt.txt",):
    p = ROOT / optional_file
    if p.exists():
        datas.append((str(p), "."))

if sys.platform == "win32":
    for ps1 in (ROOT / "src").glob("*.ps1"):
        datas.append((str(ps1), "src"))

for asset_dir in ("models", "voices"):
    ap = ROOT / asset_dir
    if ap.exists() and any(ap.iterdir()):
        datas.append((str(ap), asset_dir))

if sys.platform == "win32":
    piper_dir = ROOT / "piper"
    if piper_dir.exists() and any(piper_dir.iterdir()):
        datas.append((str(piper_dir), "piper"))

hiddenimports = [
    "platform_utils",
    "power_and_lifecycle",
    "platform_supervisor",
    "commands",
    "commands_apps",
    "commands_bluetooth",
    "commands_wifi",
    "asr",
    "audio",
    "tts",
    "translation",
    "database",
    "config",
    "web_ui",
    "overlay_ui",
    "mtp_gui",
    "memory_watchdog",
    "process_tree",
]
hiddenimports += collect_submodules("file_transfer")
hiddenimports += collect_submodules("device_manager")

binaries = []
for pkg in ("piper", "onnxruntime", "optimum", "optimum.onnxruntime", "sounddevice", "qrcode"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

a = Analysis(
    [ENTRYPOINT],
    pathex=[str(ROOT), str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

if ONEFILE:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        [],
        name=APP_EXE_NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        runtime_tmpdir=None,
        console=False,
        uac_admin=False,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name=APP_EXE_NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        uac_admin=False,
    )

    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        name=APP_EXE_NAME,
    )

    if IS_DARWIN:
        app = BUNDLE(
            coll,
            name="JarvisAssistant.app",
            bundle_identifier="com.jarvis.assistant",
        )
