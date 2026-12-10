# -*- mode: python ; coding: utf-8 -*-
"""
Windows onedir 打包設定。於專案根目錄執行：
  pip install -r requirements-build.txt
  pyinstaller --noconfirm release.spec

產出：dist/Auto_POE2/
  - Auto_POE2.exe
  - _internal/（依賴與 vgamepad/win 內 ViGEmClient.dll 等）
  - macros/、presets/、vision/templates/（與 exe 同層，供執行時讀取）

首次執行會在 exe 同層建立可寫入的 config/（含 profiles.json），不須預先打入套件。

一併 collect_all：mss、pygame；GUI 使用 PySide6-Essentials（排除 WebEngine / 3D / QML 保持輕量）。
"""
import vgamepad
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).resolve()

# vgamepad 以 ctypes 載入 win/vigem/client/{arch}/ViGEmClient.dll，須保留目錄結構
_VG_WIN = Path(vgamepad.__file__).resolve().parent / "win"


def _vgamepad_win_datas():
    """(src_file, dest_dir) 二元組，對應凍結後 _internal/vgamepad/win/..."""
    out = []
    for f in _VG_WIN.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(_VG_WIN)
        parent = rel.parent.as_posix()
        dest = "vgamepad/win" + ("/" + parent if parent != "." else "")
        out.append((str(f), dest))
    return out

def _sample_macro_datas():
    """僅打包範例巨集，避免將本機個人巨集誤打進公開 Release。"""
    out = []
    for name in ("sample_macro.json", "1.json"):
        p = ROOT / "macros" / name
        if p.is_file():
            out.append((str(p), "macros"))
    return out


def _optional_driver_datas():
    """若本機已有官方簽章 ViGEmBus 安裝檔，一併隨附至打包目錄 drivers/ 供離線一鍵安裝。"""
    drv = ROOT / "drivers" / "ViGEmBus_1.22.0_x64_x86_arm64.exe"
    if drv.is_file():
        return [(str(drv), "drivers")]
    return []


block_cipher = None

datas = [
    *_sample_macro_datas(),
    *_optional_driver_datas(),
    (str(ROOT / "assets"), "assets"),
    (str(ROOT / "config" / "rules"), "config/rules"),
    (str(ROOT / "presets"), "presets"),
    (str(ROOT / "vision" / "templates"), "vision/templates"),
    *_vgamepad_win_datas(),
]
binaries = []
hiddenimports = [
    "keyboard",
    "pygame._sdl2",
    "pygame._sdl2.controller",
]

d_mss, b_mss, h_mss = collect_all("mss")
datas += d_mss
binaries += b_mss
hiddenimports += h_mss

d_pg, b_pg, h_pg = collect_all("pygame")
datas += d_pg
binaries += b_pg
hiddenimports += h_pg

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "customtkinter",
        "PySide6.QtWebEngine",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtPdf",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "PySide6.QtMultimedia",
        "PySide6.QtCharts",
    ],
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
    name="Auto_POE2",
    icon=str(ROOT / "assets" / "app_icon.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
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
    upx=True,
    upx_exclude=[],
    name="Auto_POE2",
)
