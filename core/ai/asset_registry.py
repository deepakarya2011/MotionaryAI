"""AI asset-aware generation: asset registry, metadata and safe copying.

Uploaded assets become permanent project members (copied into the project
folder), with metadata persisted in the project's ``motionforge.json`` so the
project keeps working after restart, move or reopen.

Extended from the existing :mod:`core.asset_manager` (which scans project
folders); this module adds the AI-generation registry on top of it.
"""
from __future__ import annotations

import json
import re
import shutil
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

from config.settings import (
    PROJECT_FILE_NAME,
    SUPPORTED_AUDIO_EXTENSIONS,
    SUPPORTED_FONT_EXTENSIONS,
    SUPPORTED_IMAGE_EXTENSIONS,
    SUPPORTED_VIDEO_EXTENSIONS,
)
from utils.logger import get_logger

log = get_logger("asset-registry")

REGISTRY_KEY = "ai_assets"
ASSET_SUBDIRS = {
    "image": "assets/images",
    "logo": "assets/logos",
    "video": "assets/videos",
    "audio": "assets/audio",
    "font": "assets/fonts",
    "other": "assets/other",
}
MAX_ASSET_BYTES = 200 * 1024 * 1024          # 200 MB per file
ANALYSIS_MAX_BYTES = 15 * 1024 * 1024        # vision upload limit

LOGO_HINTS = ("logo", "brand", "mark", "icon")

USAGE_OPTIONS = ("background", "foreground", "logo", "main-subject", "reference-only", "ai-decide")


class AssetError(RuntimeError):
    """User-facing asset problem (validation, copy or registry failure)."""


@dataclass
class AssetRecord:
    """One uploaded asset: copied file + persisted metadata + AI analysis."""

    #: Unique stable id ("asset_1", …) used by prompts and generated code.
    asset_id: str
    filename: str                 # project-relative posix path of the copied file
    kind: str                     # image | logo | video | audio | font | other
    original_name: str
    size: int = 0
    selected: bool = True         # included in the next generation
    usage_hint: str = "ai-decide"
    #: Safe validated SVG flag (SVG only; SVGs are parsed, never executed).
    svg_validated: bool = False
    # analysis (filled by the analysis pipeline)
    description: str = ""
    subject: str = ""
    dominant_colors: List[str] = field(default_factory=list)
    background: str = ""
    transparent: bool = False
    width: int = 0
    height: int = 0
    duration: float = 0.0
    fps: float = 0.0
    aspect_ratio: str = ""
    classification: str = ""      # logo | product | portrait | background | illustration | footage | …
    recommended_usage: str = ""
    analysis_status: str = "pending"   # pending | analyzed | failed | skipped
    analysis_message: str = ""
    frames: List[str] = field(default_factory=list)   # extracted frame paths (project-relative)

    def to_dict(self) -> dict:
        data = asdict(self)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "AssetRecord":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    @property
    def is_video(self) -> bool:
        return self.kind == "video"

    @property
    def is_image_like(self) -> bool:
        return self.kind in ("image", "logo")


def sanitize_filename(name: str) -> str:
    """Safe cross-platform filename (no traversal, no control chars)."""
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    name = re.sub(r"[^\w.\- ]+", "_", name).strip(" ._") or "asset"
    return name[:120]


def unique_destination(directory: Path, filename: str) -> Path:
    """Never overwrite: brand_logo.png → brand_logo_1.png, brand_logo_2.png…"""
    dest = directory / filename
    counter = 1
    stem, suffix = Path(filename).stem, Path(filename).suffix
    while dest.exists():
        dest = directory / f"{stem}_{counter}{suffix}"
        counter += 1
    return dest


def detect_kind(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix not in (SUPPORTED_IMAGE_EXTENSIONS | SUPPORTED_VIDEO_EXTENSIONS
                      | SUPPORTED_AUDIO_EXTENSIONS | SUPPORTED_FONT_EXTENSIONS):
        raise AssetError(
            f"Unsupported file type '{path.suffix}'. Supported: images "
            f"(png/jpg/webp/gif/svg/bmp/avif), videos (mp4/mov/webm/mkv/m4v/avi/ogv), "
            f"audio, fonts.")
    if suffix in SUPPORTED_FONT_EXTENSIONS:
        return "font"
    if suffix in SUPPORTED_AUDIO_EXTENSIONS:
        return "audio"
    if suffix in SUPPORTED_VIDEO_EXTENSIONS:
        return "video"
    # Images: logo-like filenames default to the logos folder.
    name = path.stem.lower()
    if any(hint in name for hint in LOGO_HINTS) and suffix in (".png", ".svg", ".webp"):
        return "logo"
    return "image"


def _safe_svg(path: Path) -> bool:
    """Validate SVG markup (no scripts, no external references, parses cleanly)."""
    from xml.etree import ElementTree

    try:
        root = ElementTree.fromstring(path.read_bytes())
    except ElementTree.ParseError as exc:
        raise AssetError(f"SVG is not valid XML: {exc}") from exc
    if root.tag.rsplit("}", 1)[-1].lower() != "svg":
        raise AssetError("SVG file does not have an <svg> root element.")
    forbidden = ("script", "foreignObject", "handler")
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1].lower()
        if tag in forbidden:
            raise AssetError(f"SVG contains a <{tag}> element and was rejected for safety.")
        for attr, value in element.attrib.items():
            if attr.lower().replace(" ", "").startswith("on"):
                raise AssetError(f"SVG contains an event handler attribute ({attr}) and was rejected.")
            if "href" in attr.lower() and isinstance(value, str) and value.strip().lower().startswith(("http:", "https:", "javascript:")):
                raise AssetError("SVG contains an external/script reference and was rejected.")
    return True


def validate_asset(path: Path) -> tuple[str, bool]:
    """Type/size validation; returns (kind, svg_validated). Raises AssetError."""
    if not path.is_file():
        raise AssetError(f"File not found: {path}")
    size = path.stat().st_size
    if size == 0:
        raise AssetError("The file is empty.")
    if size > MAX_ASSET_BYTES:
        raise AssetError(f"File is {size / 1024 / 1024:.0f} MB — the limit is {MAX_ASSET_BYTES // 1024 // 1024} MB.")
    kind = detect_kind(path)
    svg_validated = False
    if path.suffix.lower() == ".svg":
        svg_validated = _safe_svg(path)
    return kind, svg_validated


class AssetRegistry:
    """Upload, register, persist and remove AI-generation assets of a project."""

    def __init__(self, project_root: Optional[Path] = None):
        self.root = Path(project_root).resolve() if project_root else None
        self.records: List[AssetRecord] = []

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------
    @property
    def config_path(self) -> Optional[Path]:
        return self.root / PROJECT_FILE_NAME if self.root else None

    def load(self) -> List[AssetRecord]:
        self.records = []
        if self.config_path and self.config_path.is_file():
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                raw = data.get(REGISTRY_KEY) or []
                if isinstance(raw, list):
                    self.records = [AssetRecord.from_dict(item) for item in raw if isinstance(item, dict)]
            except Exception as exc:   # noqa: BLE001 - corrupt metadata must not break the project
                log.warning("Asset registry could not be read: %s", exc)
        return self.records

    def save(self) -> None:
        if self.config_path is None:
            raise AssetError("No project loaded.")
        data = {}
        if self.config_path.is_file():
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
            except Exception:   # noqa: BLE001
                data = {}
        if not isinstance(data, dict):
            data = {}
        data[REGISTRY_KEY] = [r.to_dict() for r in self.records]
        self.config_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    # ------------------------------------------------------------------
    # upload
    # ------------------------------------------------------------------
    def upload(self, source: Path, usage_hint: str = "ai-decide",
               selected: bool = True) -> AssetRecord:
        """Validate, copy into the project (never overwrite) and register."""
        if self.root is None:
            raise AssetError("Open a project before uploading assets.")
        source = Path(source)
        kind, svg_validated = validate_asset(source)
        subdir = ASSET_SUBDIRS[kind]
        target_dir = self.root / subdir
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = unique_destination(target_dir, sanitize_filename(source.name))
        shutil.copy2(source, dest)                       # original preserved
        rel = dest.relative_to(self.root).as_posix()
        record = AssetRecord(
            asset_id=self._next_id(),
            filename=rel,
            kind=kind,
            original_name=source.name,
            size=dest.stat().st_size,
            selected=selected,
            usage_hint=usage_hint,
            svg_validated=svg_validated,
        )
        self.records.append(record)
        self.save()
        log.info("Asset uploaded: %s (%s)", rel, kind)
        return record

    def replace(self, asset_id: str, source: Path) -> AssetRecord:
        """Replace an asset's file, keeping its id and analysis slot.

        The record is updated in place (unique new filename, re-analysis
        pending); the previous file is deleted.
        """
        record = self.get(asset_id)
        if record is None:
            raise AssetError(f"Unknown asset id: {asset_id}")
        old = self.root / record.filename
        if old.is_file():
            old.unlink()
        kind, svg_validated = validate_asset(source)
        target_dir = self.root / ASSET_SUBDIRS[kind]
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = unique_destination(target_dir, sanitize_filename(source.name))
        shutil.copy2(source, dest)
        record.filename = dest.relative_to(self.root).as_posix()
        record.kind = kind
        record.original_name = source.name
        record.size = dest.stat().st_size
        record.svg_validated = svg_validated
        record.analysis_status = "pending"     # re-analyse the new file
        record.description = ""
        record.frames = []
        self.save()
        return record

    def remove(self, asset_id: str, delete_file: bool = True) -> None:
        record = self.get(asset_id)
        if record is None:
            return
        if delete_file:
            target = self.root / record.filename
            if target.is_file():
                target.unlink()
        self.records = [r for r in self.records if r.asset_id != asset_id]
        self.save()

    def get(self, asset_id: str) -> Optional[AssetRecord]:
        for record in self.records:
            if record.asset_id == asset_id:
                return record
        return None

    def by_filename(self, name: str) -> Optional[AssetRecord]:
        stem = Path(name).stem.lower()
        for record in self.records:
            if Path(record.filename).stem.lower() == stem or record.filename == name:
                return record
        return None

    def selected(self) -> List[AssetRecord]:
        return [r for r in self.records if r.selected]

    def _next_id(self) -> str:
        used = {r.asset_id for r in self.records}
        counter = 1
        while f"asset_{counter}" in used:
            counter += 1
        return f"asset_{counter}"

    # ------------------------------------------------------------------
    # checks
    # ------------------------------------------------------------------
    def missing_files(self) -> List[str]:
        """Assets whose file disappeared (project moved without them)."""
        if self.root is None:
            return []
        return [r.filename for r in self.records
                if not (self.root / r.filename).is_file()]

    def absolute_path(self, record: AssetRecord) -> Path:
        return self.root / record.filename
