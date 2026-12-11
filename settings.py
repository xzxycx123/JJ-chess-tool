import json
import os
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from automation import AutoOptions


LOCAL_DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
SETTINGS_PATH = LOCAL_DATA / "JJ-Chess-Tool" / "settings.json"


def load_settings(path: Path | None = None) -> tuple[AutoOptions, bool]:
    if path is None:
        path = SETTINGS_PATH
    defaults = AutoOptions()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults, True
    if not isinstance(data, dict):
        return defaults, True

    arrow = data.get("show_arrow", True)
    show_arrow = arrow if isinstance(arrow, bool) else True
    stored = data.get("auto")
    if not isinstance(stored, dict):
        return defaults, show_arrow

    values = asdict(defaults)
    for key, default in values.items():
        value = stored.get(key, default)
        if key == "play_red":
            valid = value is None or isinstance(value, bool)
        elif isinstance(default, bool):
            valid = isinstance(value, bool)
        else:
            valid = type(value) in (int, float)
        if valid:
            values[key] = value
    try:
        return AutoOptions(**values), show_arrow
    except (ValueError, OverflowError):
        return defaults, show_arrow


def save_settings(options: AutoOptions, show_arrow: bool, path: Path | None = None):
    if path is None:
        path = SETTINGS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump({"auto": asdict(options), "show_arrow": show_arrow}, stream, indent=2, allow_nan=False)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
