# -*- mode: python ; coding: utf-8 -*-
import os
from PIL import Image, ImageDraw
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

# Auto-generate Windows .ico icon if not present in the repo
if not os.path.exists("skyglide.ico"):
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [12, 12, size - 12, size - 12],
        radius=52,
        fill=(15, 23, 42, 255),
        outline=(6, 182, 212, 255),
        width=10,
    )
    draw.ellipse([54, 54, size - 54, size - 54], outline=(56, 189, 248, 255), width=12)
    draw.polygon(
        [(92, 82), (186, 124), (138, 140), (122, 188)],
        fill=(52, 211, 153, 255),
        outline=(255, 255, 255, 255),
    )
    draw.ellipse([166, 70, 190, 94], fill=(251, 191, 36, 255))
    img.save(
        "skyglide.ico",
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )

hidden_imports = (
    collect_submodules("google.genai")
    + collect_submodules("pydantic")
    + [
        "pynput.keyboard._win32",
        "pynput.mouse._win32",
        "pystray._win32",
        "sounddevice",
        "PIL._tkinter_finder",
    ]
)

binaries = collect_dynamic_libs("_sounddevice_data")
datas = [("skyglide.ico", ".")] + collect_data_files("_sounddevice_data")

a = Analysis(
    ["skyglide.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "scipy", "pandas", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SkyGlide",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    icon="skyglide.ico",
)
