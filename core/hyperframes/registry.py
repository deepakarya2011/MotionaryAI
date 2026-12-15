"""Lazy-loaded Unified Motion Graphics Registry for Voiceover to Motion.

Strictly isolated to ``core/hyperframes`` (Voiceover to Motion). Provides
meaning-based semantic search across 1,400+ license-verified motion definitions,
transitions, cards, and styles imported/adapted from OSS repositories.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parent / "data"
CATALOG_FILE = DATA_DIR / "motion_catalog.json"
STYLES_FILE = DATA_DIR / "visual_styles.json"

_SYNONYMS: Dict[str, tuple[str, ...]] = {
    "agent": ("ai", "agent", "orchestration", "workflow", "node", "diagram", "pipeline", "tool", "llm", "mcp"),
    "tools": ("tool", "api", "connector", "plugin", "hub", "integration", "agent", "node"),
    "api": ("api", "request", "response", "endpoint", "webhook", "network", "flow", "client", "server"),
    "code": ("code", "terminal", "diff", "syntax", "ide", "editor", "script", "function", "snippet"),
    "bug": ("bug", "fix", "debug", "issue", "patch", "error", "warning", "release"),
    "github": ("github", "git", "repo", "repository", "commit", "release", "open", "source", "branch"),
    "prompt": ("prompt", "chat", "interface", "input", "typing", "command", "ui", "generate"),
    "video": ("video", "render", "motion", "animation", "export", "preview", "timeline", "reel"),
    "free": ("free", "badge", "highlight", "callout", "feature", "label", "offer"),
    "product": ("product", "showcase", "device", "app", "mockup", "spotlight", "brand", "logo"),
    "image": ("image", "photo", "screenshot", "picture", "card", "frame", "mockup"),
    "chart": ("chart", "bar", "line", "graph", "data", "metric", "stat", "kpi", "dashboard"),
    "map": ("map", "route", "location", "globe", "travel", "geo", "pin"),
    "follow": ("follow", "social", "profile", "subscribe", "comment", "cta", "handle"),
    "transition": ("transition", "wipe", "iris", "glitch", "blur", "cut", "morph", "split"),
}

_STOP_WORDS = frozenset({"the", "a", "an", "and", "or", "is", "are", "to", "for", "of", "in", "on", "with", "this", "that"})


@lru_cache(maxsize=1)
def _load_catalog() -> tuple[Dict, ...]:
    if not CATALOG_FILE.is_file():
        return ()
    data = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    return tuple(data) if isinstance(data, list) else ()


@lru_cache(maxsize=1)
def _load_index() -> Dict[str, Dict]:
    return {str(item["id"]): item for item in _load_catalog() if isinstance(item, dict) and item.get("id")}


@lru_cache(maxsize=1)
def list_visual_styles() -> List[Dict]:
    if not STYLES_FILE.is_file():
        return []
    data = json.loads(STYLES_FILE.read_text(encoding="utf-8"))
    return list(data) if isinstance(data, list) else []


def get_motion_entry(entry_id: str) -> Optional[Dict]:
    """Return a copy of one motion catalog entry by exact ID, or None."""
    item = _load_index().get(str(entry_id or "").strip())
    return dict(item) if item is not None else None


def _expand_query(query: str) -> tuple[set[str], set[str]]:
    tokens = {
        tok for tok in re.findall(r"[a-z0-9]+", str(query or "").lower())
        if len(tok) >= 2 and tok not in _STOP_WORDS
    }
    expanded: set[str] = set()
    for tok in tokens:
        expanded.add(tok)
        for key, group in _SYNONYMS.items():
            if tok == key or tok in group:
                expanded.update(group)
    return tokens, expanded


def search_motion_registry(
    query: str,
    *,
    category: str = "",
    aspect_ratio: str = "",
    has_assets: bool = False,
    limit: int = 12,
) -> List[Dict]:
    """Semantic search over the unified motion registry (returns lightweight matches)."""
    catalog = _load_catalog()
    if not catalog:
        return []
    direct, expanded = _expand_query(query)
    cat_filter = str(category or "").strip().lower()
    ar_filter = str(aspect_ratio or "").strip()

    scored: List[tuple[float, Dict]] = []
    for item in catalog:
        if cat_filter and str(item.get("category") or "").lower() != cat_filter:
            continue
        if ar_filter:
            ars = item.get("aspect_ratios") or ()
            if ars and ar_filter not in ars:
                continue

        name_l = str(item.get("name") or "").lower()
        desc_l = str(item.get("description") or "").lower()
        tags = [str(t).lower() for t in (item.get("tags") or ())]
        cat_l = str(item.get("category") or "").lower()

        score = 0.0
        for tok in direct:
            if tok in name_l:
                score += 4.5
            if any(tok == tg or tok in tg for tg in tags):
                score += 3.5
            if tok in desc_l:
                score += 2.0
            if tok == cat_l:
                score += 2.5
        for tok in expanded - direct:
            if tok in name_l:
                score += 1.6
            if any(tok == tg or tok in tg for tg in tags):
                score += 1.4
            if tok in desc_l:
                score += 0.8

        if has_assets and item.get("image_fields"):
            score += 2.2
        if item.get("compatibility") == "hyperframes-native":
            score += 0.5
        if score > 0 or not direct:
            scored.append((score, item))

    scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("id") or "")))
    return [dict(item) for _s, item in scored[:max(1, int(limit))]]


def list_transitions(aspect_ratio: str = "") -> List[Dict]:
    """Return adapted/native transitions compatible with ``aspect_ratio``."""
    return search_motion_registry("transition wipe cut", category="transition", aspect_ratio=aspect_ratio, limit=150)


def registry_summary() -> Dict:
    """Exact counts by source repository, license, category, and validation status."""
    catalog = _load_catalog()
    by_repo: Dict[str, int] = {}
    by_cat: Dict[str, int] = {}
    by_lic: Dict[str, int] = {}
    for item in catalog:
        repo = str(item.get("source_repo") or "unknown")
        cat = str(item.get("category") or "general")
        lic = str(item.get("license") or "unknown")
        by_repo[repo] = by_repo.get(repo, 0) + 1
        by_cat[cat] = by_cat.get(cat, 0) + 1
        by_lic[lic] = by_lic.get(lic, 0) + 1
    return {
        "total_motions": len(catalog),
        "visual_styles": len(list_visual_styles()),
        "transitions": by_cat.get("transition", 0),
        "by_repo": by_repo,
        "by_category": dict(sorted(by_cat.items(), key=lambda kv: -kv[1])),
        "by_license": by_lic,
    }
