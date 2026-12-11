import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional


APP_DISPLAY_NAME = "Project Cortado - QC Suite"
APP_SHORT_NAME = "ProjectCortadoQCSuite"


def app_base_dir() -> Path:
    """Returns the runtime root directory (PyInstaller _MEIPASS or repo root)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[2]


def executable_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resource_path(*parts: str) -> Path:
    """Locates bundled resources (e.g. resources/Media_Encoder_Presets) both in source and frozen builds."""
    candidates = [
        app_base_dir().joinpath(*parts),
        executable_dir().joinpath(*parts),
        executable_dir().joinpath("_internal", *parts),
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def app_data_dir() -> Path:
    """Persistent user configuration directory (%APPDATA% on Windows, Application Support on macOS)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    target = base / APP_DISPLAY_NAME
    target.mkdir(parents=True, exist_ok=True)
    return target


def locate_cli_binary(names: List[str]) -> Optional[str]:
    """Finds bundled Windows/macOS CLI tools (ffmpeg, ffprobe, whisper-cli) before falling back to PATH."""
    exts = [".exe", ""] if sys.platform == "win32" else ["", ".exe"]
    search_dirs = [
        executable_dir() / "bin",
        app_base_dir() / "bin",
        executable_dir(),
        app_base_dir(),
        app_data_dir() / "bin",
    ]
    if sys.platform == "darwin":
        search_dirs.extend([Path("/opt/homebrew/bin"), Path("/usr/local/bin")])

    for name in names:
        for ext in exts:
            filename = name if name.lower().endswith(ext) and ext else f"{name}{ext}"
            for d in search_dirs:
                cand = d / filename
                if cand.is_file():
                    return str(cand)
        found_on_path = shutil.which(name)
        if found_on_path:
            return found_on_path
    return None


def subprocess_no_window_kwargs() -> dict:
    """Prevents console windows from flashing when spawning ffmpeg/ffprobe/whisper-cli on Windows."""
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return {
            "startupinfo": si,
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        }
    return {}


def reveal_in_file_manager(path: str) -> None:
    p = Path(path)
    if not p.exists():
        return
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(p.resolve())])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(p.resolve())])
    else:
        subprocess.Popen(["xdg-open", str(p.parent.resolve())])


def open_externally(path: str) -> None:
    p = Path(path)
    if not p.exists():
        return
    if sys.platform == "win32":
        os.startfile(str(p.resolve()))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p.resolve())])
    else:
        subprocess.Popen(["xdg-open", str(p.resolve())])
