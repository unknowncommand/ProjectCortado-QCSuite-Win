# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

datas = [
    ("resources/Media_Encoder_Presets", "resources/Media_Encoder_Presets"),
    ("resources/ReferenceSafeZones", "resources/ReferenceSafeZones"),
]

# Bundle Windows ffmpeg.exe / ffprobe.exe / whisper-cli.exe if present in bin/
if os.path.isdir("bin"):
    datas.append(("bin", "bin"))

# Collect RapidOCR ONNX models & config files so OCR works 100% offline
datas += collect_data_files("rapidocr_onnxruntime")

hiddenimports = (
    collect_submodules("rapidocr_onnxruntime")
    + collect_submodules("onnxruntime")
    + ["openpyxl", "PIL", "cv2", "numpy"]
)

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=[],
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
    name="Project Cortado - QC Suite",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="Project Cortado - QC Suite",
)
