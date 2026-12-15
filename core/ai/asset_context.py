"""Asset-aware generation context: asset inventory for the AI prompt.

Builds the inventory block injected into the generation prompt so the model
knows every uploaded asset (path, type, content, recommended usage) and the
rules for using them. Also builds the reference-validation and repair step of
the generation pipeline.
"""
from __future__ import annotations

from typing import Dict, List

from core.ai.asset_registry import AssetRecord, AssetRegistry
from utils.logger import get_logger

log = get_logger("asset-context")

USAGE_LABELS = {
    "background": "Background",
    "foreground": "Foreground layer",
    "logo": "Logo branding",
    "main-subject": "Main subject / hero object",
    "reference-only": "Visual reference only (do not place as a layer)",
    "ai-decide": "Let the AI decide",
}

ASSET_RULES = (
    "ASSET USAGE RULES (mandatory):\n"
    "1. These assets were supplied by the user. Inspect their descriptions and use the actual "
    "project asset references wherever they improve the requested motion graphics.\n"
    "2. Reference assets by the EXACT relative path given in the inventory (they already exist in "
    "the project folder). Never invent other asset paths and never reference files outside the list.\n"
    "3. Reference them with relative URLs (e.g. src=\"assets/logos/brand_logo.png\"), which resolve "
    "when the project is opened, moved or exported.\n"
    "4. Do not force every asset into every scene; place each asset only where it serves the "
    "user's request and the composition.\n"
    "5. Respect each asset's stated user preference. For logos: preserve the original design, keep "
    "transparency, do not crop, do not change brand colors unless explicitly asked, and prefer "
    "clean reveal, rotation, scale, particle or mask animations that keep the logo recognizable.\n"
    "6. Respect the canvas bounds and safe margins: size assets with contain-fit logic so nothing "
    "important is cropped, and center hero subjects.\n"
    "7. Do not download remote copies of the assets; the listed files are already in the project."
)


def asset_inventory(records: List[AssetRecord]) -> str:
    """Human/LLM-readable inventory of the selected assets."""
    if not records:
        return ""
    lines = ["UPLOADED ASSETS (already inside the project folder):"]
    for index, record in enumerate(records, 1):
        lines.append(f"{index}. {record.filename}")
        parts = [f"Type: {_type_label(record)}"]
        if record.width and record.height:
            parts.append(f"Dimensions: {record.width}×{record.height}")
        if record.duration:
            parts.append(f"Duration: {record.duration:.1f}s at {record.fps:.0f} fps")
        if record.aspect_ratio:
            parts.append(f"Aspect: {record.aspect_ratio}")
        if record.transparent:
            parts.append("Transparency: yes")
        if record.description:
            parts.append(f"Visual description: {record.description}")
        if record.subject:
            parts.append(f"Main subject: {record.subject}")
        if record.classification:
            parts.append(f"Classification: {record.classification}")
        if record.dominant_colors:
            parts.append("Dominant colors: " + ", ".join(record.dominant_colors[:4]))
        if record.usage_hint != "ai-decide":
            parts.append(f"User preference: {USAGE_LABELS.get(record.usage_hint, record.usage_hint)}")
        parts.append(f"Recommended usage: {record.recommended_usage or 'let the AI decide'}")
        lines.append("   " + " · ".join(parts))
    return "\n".join(lines)


def _type_label(record: AssetRecord) -> str:
    if record.kind == "logo":
        base = "Transparent logo" if record.transparent else "Logo"
    elif record.kind == "video":
        base = "Video footage"
    elif record.kind == "audio":
        base = "Audio"
    elif record.kind == "font":
        base = "Font"
    else:
        base = "Image"
    return base + (" (validated SVG)" if record.svg_validated else "")


def build_asset_block(registry: AssetRegistry) -> str:
    """Complete prompt block for the selected assets (empty when none)."""
    selected = registry.selected() if registry is not None else []
    if not selected:
        return ""
    inventory = asset_inventory(selected)
    return f"{inventory}\n\n{ASSET_RULES}"


# ---------------------------------------------------------------------------
# Reference validation + automatic repair of invalid asset references
# ---------------------------------------------------------------------------
def validate_generated_references(registry: AssetRegistry, files: Dict[str, str]) -> List[str]:
    """Return asset-relative paths referenced by generated code that do NOT exist.

    Detects references like "assets/logos/brand_logo.png" (and url()/src/href
    forms) and checks them against the actual project files.
    """
    import re
    problems: List[str] = []
    pattern = re.compile(
        r"""(?:src\s*=|href\s*=|url\(\s*|new\s+URL\(\s*|fetch\(\s*)['"]([^'"]+)['"]""", re.I)
    referenced = set()
    for _name, text in files.items():
        for match in pattern.finditer(text):
            ref = match.group(1).strip().replace("\\", "/")
            if ref.startswith(("data:", "#", "http://", "https://", "mailto:", "javascript:", "blob:")):
                continue
            referenced.add(ref.split("?")[0].split("#")[0])
    if registry.root is None:
        return sorted(referenced)[:20] if referenced else []
    for ref in referenced:
        target = registry.root / ref
        if ref not in ("assets",) and not target.is_file() and _looks_like_asset_ref(ref):
            problems.append(ref)
    return problems


def _looks_like_asset_ref(ref: str) -> bool:
    lower = ref.lower()
    return lower.startswith("assets/") or lower.endswith(
        (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".mp4", ".webm", ".mov",
         ".mp3", ".wav", ".ogg", ".woff", ".woff2", ".ttf", ".otf"))


def repair_reference_prompt(problems: List[str], registry: AssetRegistry) -> str:
    """Correction request for the AI listing valid asset paths."""
    available = [r.filename for r in registry.records]
    return (
        "The generated project references files that do not exist in the project folder:\n"
        + "\n".join(f"- {ref}" for ref in problems)
        + "\n\nOnly these uploaded asset files actually exist:\n"
        + "\n".join(f"- {rel}" for rel in available)
        + "\n\nReturn the complete corrected JSON project object with every invalid reference "
        "replaced by the matching existing asset path (or the reference removed). "
        "Do not remove the uploaded assets; fix the references."
    )
