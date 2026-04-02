# -*- mode: python ; coding: utf-8 -*-
"""
Windows onedir 打包設定。於專案根目錄執行：
  pyinstaller --noconfirm release.spec

產出：dist/Auto_POE2/Auto_POE2.exe（與 _internal、同層的 macros / presets / vision 等）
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

block_cipher = None

datas = [
    (str(ROOT / "macros"), "macros"),
    (str(ROOT / "presets"), "presets"),
    (str(ROOT / "vision" / "templates"), "vision/templates"),
    *_vgamepad_win_datas(),
]
binaries = []
hiddenimports = [
    "PIL._tkinter_finder",
    "pathfinding",
    "pathfinding.core",
    "pathfinding.core.diagonal_movement",
]

d_ctk, b_ctk, h_ctk = collect_all("customtkinter")
datas += d_ctk
binaries += b_ctk
hiddenimports += h_ctk

d_mss, b_mss, h_mss = collect_all("mss")
datas += d_mss
binaries += b_mss
hiddenimports += h_mss

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
