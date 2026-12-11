# Project Cortado - QC Suite (Windows)

A unified, 100% offline Windows desktop application combining **Static Asset QC** and **Video Script Verify** in the Color-Neutral Darkroom Studio interface (`PyQt6`), powered by **RapidOCR (`rapidocr-onnxruntime`)**, **OpenCV**, **Pillow**, **FFmpeg/FFprobe**, and **whisper-cpp**.

## Features Included (Static + Video Modes)
- **Unified Darkroom Studio (`Ctrl+1` Static Assets / `Ctrl+2` Video Script)**:
  - Compact 250 px collapsible sidebar with drag-and-drop input slots, workspace navigation, QC configuration dialogs, and pinned status footer.
  - 3-step onboarding drop canvas, clickable KPI filter pills, live search, and pinned headers/footers.
- **Static Assets Mode**:
  - Parses Excel Work Orders, `MTT - CTA`, and Special Instructions (`openpyxl`).
  - Pure-Python binary `8BPS` PSD/PSB inspector (live UTF-16 text layers, `EngineData` PostScript fonts, `ALLCTAS` `PRE`/`POST` group visibility).
  - Multi-pass offline **RapidOCR** (Source ROI crops, Full-Frame Raw, High-Contrast Luma, and Inverted Polarity) with character-level LCS diffs and Source-language bleed detection.
  - Built-in & custom Safe-Zone overlays, non-16:9 bottom CTA + Prime logo horizontal centering evaluator, Side-by-Side / Wipe / Final stage, Contact Sheet grid, interactive HTML/CSV reports, and Vendor Kickback `.zip` export.
- **Video Script Mode**:
  - Localization script grid + optional Expected Files manifest with `_R1`/`_R2` revision matching.
  - 25 preloaded Adobe Media Encoder (`.epr`) presets + `ffprobe` / `ffmpeg` EBU R128 loudness verification.
  - `.itt` and `.srt` burned-in subtitle verification + clean-file unexpected subtitle leak detection.
  - Offline `whisper-cli` voiceover language detection (5.1 center-channel isolation + stereo vocal bandpass).
  - Frame-accurate `#0B0C10` video scrubber with TikTok 9:16, Std 9:16, 1:1 95%, and Title 90% overlays plus drag-to-draw GFX Marker ROIs.

## Building the Standalone Windows `.exe`

### Option A: Automated GitHub Actions Build (No Windows PC Required)
1. Upload the contents of `ProjectCortadoQCSuite-Win` to a GitHub repository.
2. Open the **Actions** tab → **Build Project Cortado QC Suite (Windows EXE)** → **Run workflow** (or push to `main`).
3. GitHub Actions automatically installs Python dependencies + RapidOCR ONNX models, downloads Windows `ffmpeg.exe` & `ffprobe.exe`, compiles `Project Cortado - QC Suite.exe` via PyInstaller, and attaches **`ProjectCortado_QCSuite_Windows_x64.zip`** under **Artifacts**.

### Option B: Build Locally on Windows 10 / 11
1. Install Python 3.10–3.12 for Windows.
2. Optional: place `ffmpeg.exe`, `ffprobe.exe`, and `whisper-cli.exe` into `bin\` before building so they are bundled automatically.
3. Double-click **`build_windows.bat`** to generate `dist\Project Cortado - QC Suite\Project Cortado - QC Suite.exe`.
