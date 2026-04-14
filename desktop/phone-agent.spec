# PyInstaller spec for the Nethen desktop app.
# Build: pyinstaller desktop/phone-agent.spec --clean --noconfirm

# -*- mode: python ; coding: utf-8 -*-

import os
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

HERE = os.path.abspath(os.path.dirname(SPEC))
ROOT = os.path.dirname(HERE) if os.path.basename(HERE) == "desktop" else HERE

hidden = []
hidden += collect_submodules("flask")
hidden += collect_submodules("flask_sock")
hidden += collect_submodules("websockets")
hidden += collect_submodules("azure.communication.callautomation")
hidden += collect_submodules("dotenv")
# Whisper is optional at runtime; only bundle if installed.
try:
    import faster_whisper  # noqa: F401
    hidden += collect_submodules("faster_whisper")
    hidden += collect_submodules("ctranslate2")
except ImportError:
    pass

datas = [
    (os.path.join(ROOT, "templates"), "templates"),
    (os.path.join(ROOT, "static"), "static"),
]
try:
    datas += collect_data_files("azure.communication.callautomation")
except Exception:
    pass

block_cipher = None

a = Analysis(
    [os.path.join(ROOT, "desktop", "launcher.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PyQt5", "PyQt6", "PySide6"],
    noarchive=False,
    cipher=block_cipher,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="ai-phone-agent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,        # keep console so logs are visible
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
