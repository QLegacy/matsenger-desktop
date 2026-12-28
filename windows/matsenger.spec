# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PySide6.QtCore import QLibraryInfo

root = Path(SPECPATH).parent
qml_root = Path(QLibraryInfo.path(QLibraryInfo.QmlImportsPath))

datas = [(str(root / "fonts"), "fonts")]
if (root / "tilcayo").is_dir():
    datas.append((str(root / "tilcayo"), "tilcayo"))

# QML в main.py встроен в Python-строку, поэтому явно добавляем нужные каталоги QML-плагинов.
for qml_sub in ("QtCore", "QtQuick", "QtMultimedia"):
    src = qml_root / qml_sub
    if src.is_dir():
        datas.append((str(src), f"PySide6/qml/{qml_sub}"))

icon_file = root / "windows" / "matsenger.ico"

a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "accounts",
        "calls",
        "devices",
        "filestore",
        "recorder",
        "splash",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickControls2",
        "PySide6.QtMultimedia",
        "PySide6.QtNetwork",
        "PySide6.QtWebSockets",
        "PySide6.QtWebChannel",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MatSenger",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(icon_file) if icon_file.is_file() else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MatSenger",
)
