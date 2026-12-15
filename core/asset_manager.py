"""Asset discovery for imported projects (browse, preview, drag & drop import)."""
from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from config.settings import (
    SUPPORTED_AUDIO_EXTENSIONS,
    SUPPORTED_FONT_EXTENSIONS,
    SUPPORTED_IMAGE_EXTENSIONS,
    SUPPORTED_VIDEO_EXTENSIONS,
)
from core.project_loader import classify_asset, extract_dependencies, scan_folder
from utils.logger import get_logger

log = get_logger("assets")

ASSET_DIRS = {
    "image": "images",
    "video": "videos",
    "audio": "audio",
    "font": "fonts",
    "script": "scripts",
    "style": "styles",
    "other": "assets",
}

CATEGORY_BY_EXT = {
    **{ext: "image" for ext in SUPPORTED_IMAGE_EXTENSIONS},
    **{ext: "video" for ext in SUPPORTED_VIDEO_EXTENSIONS},
    **{ext: "audio" for ext in SUPPORTED_AUDIO_EXTENSIONS},
    **{ext: "font" for ext in SUPPORTED_FONT_EXTENSIONS},
}


@dataclass
class AssetItem:
    path: Path
    kind: str
    size: int = 0
    rel: str = ""
    used_in_html: bool = False
    info: Dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def size_text(self) -> str:
        size = float(self.size)
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024
        return f"{self.size} B"


class AssetManager:
    def __init__(self, project_root: Optional[Path] = None):
        self.project_root = Path(project_root).resolve() if project_root else None
        self.assets: List[AssetItem] = []
        self.missing: List[str] = []
        self.remote: List[str] = []

    # ------------------------------------------------------------------
    def refresh(self, project_root: Optional[Path] = None, entry: Optional[Path] = None) -> List[AssetItem]:
        if project_root is not None:
            self.project_root = Path(project_root).resolve()
        if self.project_root is None:
            self.assets = []
            return self.assets
        files = scan_folder(self.project_root)
        local_missing: List[str] = []
        self.remote = []
        if entry and entry.is_file():
            local_missing, self.remote = extract_dependencies(self.project_root, entry)
        # Every referenced local file counts as "used"; unresolvable refs are missing.
        self.missing = local_missing
        self.assets = []
        for f in files:
            kind = classify_asset(f)
            if kind not in ("image", "video", "audio", "font", "script", "style"):
                continue
            rel = str(f.relative_to(self.project_root)).replace("\\", "/")
            self.assets.append(
                AssetItem(path=f, kind=kind, size=f.stat().st_size, rel=rel)
            )
        self.assets.sort(key=lambda a: (a.kind, a.rel.lower()))
        return self.assets

    def by_kind(self, kind: str) -> List[AssetItem]:
        return [a for a in self.assets if a.kind == kind]

    def categories(self) -> Dict[str, List[AssetItem]]:
        out: Dict[str, List[AssetItem]] = {"image": [], "video": [], "audio": [], "font": [],
                                           "script": [], "style": []}
        for a in self.assets:
            out.setdefault(a.kind, []).append(a)
        return out

    def find_by_rel(self, rel: str) -> Optional[AssetItem]:
        for a in self.assets:
            if a.rel == rel or a.name == rel:
                return a
        return None

    # ------------------------------------------------------------------
    def import_files(self, source_paths: List[str]) -> List[Path]:
        """Copy external files into the project's asset folders (explicit user action)."""
        if self.project_root is None:
            raise RuntimeError("No project loaded")
        imported: List[Path] = []
        for src in source_paths:
            path = Path(src)
            if not path.is_file():
                continue
            kind = CATEGORY_BY_EXT.get(path.suffix.lower(), "other")
            target_dir = self.project_root / ASSET_DIRS.get(kind, "assets")
            target_dir.mkdir(parents=True, exist_ok=True)
            dest = target_dir / path.name
            counter = 1
            while dest.exists():
                dest = target_dir / f"{path.stem}_{counter}{path.suffix}"
                counter += 1
            shutil.copy2(path, dest)
            imported.append(dest)
            log.info("Imported asset %s -> %s", path, dest)
        self.refresh()
        return imported

    # ------------------------------------------------------------------
    # Future asset discovery integration point (explicit user action only).
    # ------------------------------------------------------------------
    def discovery_sources(self) -> Dict[str, str]:
        return {
            "local": "Local file system (enabled)",
            "url": "Remote URL download (requires explicit user action, not implemented)",
            "library": "Stock asset provider API (interface placeholder)",
        }

    def prepare_discovery_request(self, provider: str, query: str) -> Dict:
        """Build a request descriptor for a future discovery provider.

        Nothing is downloaded automatically: callers must show the results to the
        user and pass the chosen files to :meth:`import_files`.
        """
        return {
            "provider": provider,
            "query": query,
            "project": str(self.project_root) if self.project_root else None,
            "status": "pending-user-approval",
        }
