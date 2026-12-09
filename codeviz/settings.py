"""Local app settings (D-018): currently just where Codeviz keeps its data.

The settings file always lives on this machine (`<CODEVIZ_HOME>/settings.json`), because it
says where everything else is. The data folder itself (indexes, diagram levels, chats; layout in
store.py) can live anywhere — e.g. iCloud Drive, to sync between Macs and, later, to a phone
viewer. Git clones and plugins deliberately stay local (size; synced executable code).
"""

from __future__ import annotations

import json
from pathlib import Path

ICLOUD_DRIVE = Path("~/Library/Mobile Documents/com~apple~CloudDocs").expanduser()


class AppSettings:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.path = self.home / "settings.json"
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    @property
    def default_data_dir(self) -> Path:
        return self.home / ".codeviz-data"

    @property
    def data_dir(self) -> Path:
        custom = self.data.get("data_dir")
        return Path(custom).expanduser() if custom else self.default_data_dir

    def set_data_dir(self, path: Path | None) -> None:
        if path is None or Path(path) == self.default_data_dir:
            self.data.pop("data_dir", None)
        else:
            self.data["data_dir"] = str(path)
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.replace(self.path)

    @staticmethod
    def icloud_suggestion() -> Path | None:
        return ICLOUD_DRIVE / "Codeviz" if ICLOUD_DRIVE.is_dir() else None


def describe_folder(path: Path) -> dict:
    """What's in a candidate data folder: used before switching to it."""
    repos = path / "repos"
    n = 0
    if repos.is_dir():
        for d in repos.iterdir():
            if (d / "meta.json").exists() or (d / ".meta.json.icloud").exists():
                n += 1
    return {"path": str(path), "exists": path.exists(), "has_data": n > 0, "codebases": n,
            "in_icloud": str(path).startswith(str(ICLOUD_DRIVE))}
