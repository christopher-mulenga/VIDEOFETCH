"""Application paths and defaults."""
from pathlib import Path
import os
APP_NAME = "VideoFetch"
def data_directory() -> Path:
    base = os.environ.get("APPDATA") if os.name == "nt" else os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ("AppData/Roaming" if os.name == "nt" else ".local/share")
    path = root / APP_NAME; path.mkdir(parents=True, exist_ok=True); return path
def default_output_directory() -> Path:
    path = Path.home() / "Videos" / APP_NAME; path.mkdir(parents=True, exist_ok=True); return path
DATABASE_PATH = data_directory() / "videofetch.sqlite3"
