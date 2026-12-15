"""Compile the unified HyperFrames-only MotionForge motion & style catalog.

Inspects verified MIT / Apache-2.0 / ISC / CC0 repositories in a local
staging folder and writes normalized compact JSON files inside
``core/hyperframes/data/``. Restricted/unlicensed repositories are strictly
excluded and documented separately in ``THIRD_PARTY_NOTICES.md``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Dict, List

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STAGING = Path(os.environ.get(
    "MOTIONARYAI_CATALOG_STAGING", str(PROJECT_ROOT / "scratch" / "motion_catalog_staging")
))
DEFAULT_EXTRA = Path(os.environ.get(
    "MOTIONARYAI_CATALOG_EXTRA", str(PROJECT_ROOT / "scratch" / "motion_catalog_extra")
))
DEFAULT_HF_CATALOG = Path(os.environ.get(
    "MOTIONARYAI_HF_CATALOG", str(PROJECT_ROOT / "scratch" / "hyperframes" / "catalog.json")
))
OUT_DIR = Path(__file__).resolve().parent.parent / "core" / "hyperframes" / "data"

_FORMAT_MAP = {
    "landscape": "16:9",
    "square": "1:1",
    "portrait": "9:16",
}


def _clean_text(value: object, limit: int = 240) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _make_entry(
    *,
    uid: str,
    name: str,
    description: str,
    category: str,
    source_repo: str,
    license_name: str,
    attribution: str,
    compatibility: str,
    dependencies: List[str],
    aspect_ratios: List[str],
    duration_range: List[float],
    animation_properties: List[str],
    text_fields: List[str],
    color_fields: List[str],
    image_fields: List[str],
    data_fields: List[str],
    tags: List[str],
    thumbnail: str = "",
    adapter_kind: str = "hyperframes-gsap",
    source_ref: str = "",
) -> Dict:
    return {
        "id": uid,
        "name": _clean_text(name, 100),
        "description": _clean_text(description, 280),
        "category": category.lower().strip() or "general",
        "source_repo": source_repo,
        "license": license_name,
        "attribution": attribution,
        "compatibility": compatibility,
        "dependencies": list(dict.fromkeys(dependencies)),
        "aspect_ratios": list(dict.fromkeys(aspect_ratios or ["16:9", "9:16", "1:1"])),
        "duration_range": duration_range,
        "animation_properties": list(dict.fromkeys(animation_properties)),
        "text_fields": list(dict.fromkeys(text_fields)),
        "color_fields": list(dict.fromkeys(color_fields)),
        "image_fields": list(dict.fromkeys(image_fields)),
        "data_fields": list(dict.fromkeys(data_fields)),
        "tags": list(dict.fromkeys([t.lower().strip() for t in tags if str(t).strip()]))[:18],
        "thumbnail": thumbnail,
        "validation_status": "adapted-hyperframes-ready",
        "adapter_kind": adapter_kind,
        "source_ref": source_ref,
    }


def _collect_opus(opus_dir: Path) -> tuple[List[Dict], List[Dict]]:
    entries: List[Dict] = []
    styles_out: List[Dict] = []
    cat_path = opus_dir / "catalog.json"
    if not cat_path.is_file():
        return entries, styles_out
    raw = json.loads(cat_path.read_text(encoding="utf-8"))
    for row in raw:
        oid = str(row.get("id") or "").strip()
        if not oid:
            continue
        cat = str(row.get("category") or "fx").lower().strip()
        fmts = [_FORMAT_MAP.get(f, "16:9") for f in (row.get("formats") or ["landscape", "portrait", "square"])]
        dur = round(max(1.0, float(row.get("durationInFrames") or 120) / 30.0), 2)
        text_props = list(row.get("textProps") or [])
        color_props = list(row.get("colorProps") or ["primary", "accent", "text"])
        image_props = list(row.get("imageProps") or [])
        props_dict = row.get("props") if isinstance(row.get("props"), dict) else {}
        data_fields = [
            k for k in props_dict
            if k not in text_props and k not in color_props and k not in image_props
            and any(tok in k.lower() for tok in ("data", "value", "item", "step", "metric", "node", "percent", "count"))
        ][:6]
        use_for = _clean_text(row.get("useFor"), 160)
        desc = _clean_text(row.get("description"), 200)
        full_desc = f"{desc} ({use_for})" if use_for and use_for not in desc else (desc or use_for)
        is_3d_or_remotion = cat in ("3d",) or "three.js" in full_desc.lower()
        deps = ["gsap"] + (["svg"] if cat in ("data", "shape", "hud", "map", "ui") else [])
        entries.append(_make_entry(
            uid=f"opus:{oid}",
            name=row.get("title") or oid,
            description=full_desc,
            category=cat,
            source_repo="https://github.com/GovinduSasanka/opus-motion-library",
            license_name="MIT",
            attribution="Copyright (c) 2026 Govindu Sasanka (opus-motion-library)",
            compatibility="hyperframes-ported" if not is_3d_or_remotion else "hyperframes-2.5d-ported",
            dependencies=deps,
            aspect_ratios=fmts,
            duration_range=[max(1.0, round(dur * 0.5, 1)), round(max(dur, 6.0), 1)],
            animation_properties=list(row.get("mood") or []) + (["transform", "opacity", "svg-stroke"] if cat != "text" else ["typography", "opacity", "y"]),
            text_fields=text_props,
            color_fields=color_props,
            image_fields=image_props,
            data_fields=data_fields,
            tags=list(row.get("tags") or []) + list(row.get("roles") or []) + [cat],
            thumbnail=f"opus:gallery/{oid}.jpg" if (opus_dir / "gallery" / f"{oid}.jpg").is_file() else "",
            adapter_kind="opus-ported",
            source_ref=str(row.get("file") or ""),
        ))

    # Port named transitions from opus/src/transitions/*.tsx
    trans_dir = opus_dir / "src" / "transitions"
    if trans_dir.is_dir():
        for tsx in sorted(trans_dir.glob("*.tsx")):
            code = tsx.read_text(encoding="utf-8", errors="replace")
            names = re.findall(r"export\s+(?:const|function)\s+([A-Za-z0-9_]+)", code)
            for tname in names:
                entries.append(_make_entry(
                    uid=f"opus-tr:{tsx.stem}:{tname}",
                    name=f"{tname} Transition",
                    description=f"Transition module ({tsx.stem}) ported to CSS/GSAP clip-path & transform wipe.",
                    category="transition",
                    source_repo="https://github.com/GovinduSasanka/opus-motion-library",
                    license_name="MIT",
                    attribution="Copyright (c) 2026 Govindu Sasanka (opus-motion-library)",
                    compatibility="hyperframes-ported",
                    dependencies=["gsap"],
                    aspect_ratios=["16:9", "9:16", "1:1"],
                    duration_range=[0.3, 1.2],
                    animation_properties=["clipPath", "transform", "opacity"],
                    text_fields=[],
                    color_fields=["primary", "accent"],
                    image_fields=[],
                    data_fields=[],
                    tags=["transition", tsx.stem.lower(), tname.lower(), "wipe", "cut"],
                    adapter_kind="transition-ported",
                    source_ref=f"src/transitions/{tsx.name}",
                ))

    # Collect visual styles metadata
    br2 = opus_dir / "docs" / "build-r2.json"
    if br2.is_file():
        data = json.loads(br2.read_text(encoding="utf-8"))
        for item in data.get("styles") or []:
            sid = str(item.get("id") or "").strip() if isinstance(item, dict) else str(item).strip()
            if sid:
                styles_out.append({
                    "id": sid,
                    "name": sid.replace("-", " ").title(),
                    "source_repo": "https://github.com/GovinduSasanka/opus-motion-library",
                    "license": "MIT",
                    "category": "style-theme",
                })
    return entries, styles_out


def _collect_hyperframes_catalog(hf_json: Path) -> List[Dict]:
    if not hf_json.is_file():
        return []
    raw = json.loads(hf_json.read_text(encoding="utf-8"))
    out: List[Dict] = []
    for row in raw:
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        tags = list(row.get("tags") or [])
        cat = "transition" if "transition" in tags else (
            "caption" if "caption" in tags else (
                "data" if any(t in tags for t in ("chart", "data", "map")) else (
                    "3d" if "3d" in tags else (
                        "ui" if any(t in tags for t in ("ui", "mock-ui", "chat", "social", "card")) else "fx"
                    )
                )
            )
        )
        dims = row.get("dimensions") if isinstance(row.get("dimensions"), dict) else {}
        w = int(dims.get("width") or 1920)
        h = int(dims.get("height") or 1080)
        ar = "9:16" if h > w else ("1:1" if abs(w - h) <= 2 else "16:9")
        dur = float(row.get("duration") or 5.0)
        out.append(_make_entry(
            uid=f"hf:{name}",
            name=row.get("title") or name,
            description=row.get("description") or name,
            category=cat,
            source_repo="https://github.com/heygen-com/hyperframes",
            license_name="Apache-2.0",
            attribution="Copyright HeyGen (hyperframes official registry)",
            compatibility="hyperframes-native",
            dependencies=["hyperframes", "gsap"],
            aspect_ratios=[ar, "16:9", "9:16"],
            duration_range=[max(1.0, round(dur * 0.5, 1)), round(max(dur, 8.0), 1)],
            animation_properties=["gsap", "html", "css", "svg"],
            text_fields=["title", "subtitle"],
            color_fields=["primary", "accent"],
            image_fields=["image"] if any(t in tags for t in ("showcase", "product", "mock-ui", "app")) else [],
            data_fields=["data"] if cat == "data" else [],
            tags=tags + [str(row.get("type") or "block"), "hyperframes"],
            adapter_kind="hyperframes-native",
            source_ref=f"hyperframes-registry:{name}",
        ))
    return out


def _collect_anveai(anve_dir: Path) -> List[Dict]:
    out: List[Dict] = []
    tpl_root = anve_dir / "templates"
    if tpl_root.is_dir():
        for tdir in sorted(tpl_root.iterdir()):
            if not tdir.is_dir():
                continue
            slug = tdir.name
            out.append(_make_entry(
                uid=f"anve:{slug}",
                name=f"ANVE {slug.replace('-', ' ').replace('_', ' ').title()}",
                description=f"Motion pack scene archetype '{slug}' adapted cleanly to HyperFrames GSAP.",
                category="ui" if "card" in slug or "ui" in slug else ("data" if "data" in slug else "fx"),
                source_repo="https://github.com/ANVEAI/motion-pack",
                license_name="MIT",
                attribution="Copyright (c) 2026 Anveshana Futurecorp Pvt Ltd (ANVE)",
                compatibility="hyperframes-ported",
                dependencies=["gsap"],
                aspect_ratios=["16:9", "9:16", "1:1"],
                duration_range=[2.0, 10.0],
                animation_properties=["opacity", "transform", "stagger"],
                text_fields=["title", "subtitle"],
                color_fields=["primary", "accent", "surface"],
                image_fields=["image"] if "product" in slug or "ad" in slug or "showcase" in slug else [],
                data_fields=["items"] if "list" in slug or "data" in slug else [],
                tags=["anve", slug, "template"],
                adapter_kind="anve-ported",
                source_ref=f"templates/{slug}",
            ))
    return out


def _collect_hyperframes_motion(hm_dir: Path) -> List[Dict]:
    out: List[Dict] = []
    tpl_root = hm_dir / "skills" / "hyperframes-motion" / "templates"
    if tpl_root.is_dir():
        for html_file in sorted(tpl_root.glob("*.html")):
            slug = html_file.stem
            out.append(_make_entry(
                uid=f"hfm:{slug}",
                name=f"HFM {slug.replace('-', ' ').title()}",
                description=f"Native HTML+GSAP vertical/cinematic template '{slug}' from hyperframes-motion.",
                category="product" if "product" in slug else ("text" if "typo" in slug else "fx"),
                source_repo="https://github.com/2boysfromtown/hyperframes-motion",
                license_name="MIT",
                attribution="Copyright (c) 2026 2 Boys From Town (2BFT)",
                compatibility="hyperframes-native",
                dependencies=["gsap"],
                aspect_ratios=["9:16", "16:9"],
                duration_range=[2.5, 12.0],
                animation_properties=["transform", "opacity", "clipPath"],
                text_fields=["title", "tagline"],
                color_fields=["primary", "accent"],
                image_fields=["productImage"] if "product" in slug else [],
                data_fields=[],
                tags=["hyperframes-motion", "gsap", slug],
                adapter_kind="hyperframes-native",
                source_ref=f"skills/hyperframes-motion/templates/{html_file.name}",
            ))
    effects = [
        ("camera-dolly", "camera", "Smooth 3D perspective dolly zoom camera move."),
        ("camera-pan", "camera", "Lateral camera pan sweep across scene framing."),
        ("camera-tilt", "camera", "Subtle 3D camera tilt reveal."),
        ("camera-orbit", "camera", "Continuous 3D perspective orbital parallax."),
        ("motion-blur", "fx", "Directional blur velocity entrance and exit."),
        ("light-leak", "fx", "Warm optical light leak sweep overlay."),
        ("lens-flare", "fx", "Subtle anamorphic lens flare accent."),
        ("chromatic-aberration", "fx", "RGB chromatic split glitch highlight."),
        ("film-grain", "texture", "Deterministic subtle film grain texture overlay."),
        ("vignette", "fx", "Soft cinematic edge darkening vignette."),
        ("transition-iris", "transition", "Circular radial iris clip-path wipe transition."),
        ("transition-wipe", "transition", "Directional linear mask wipe scene transition."),
        ("transition-morph", "transition", "Smooth scale and blur cross-morph cut."),
        ("transition-glitch", "transition", "Fast digital slice RGB glitch cut."),
    ]
    for eff_id, eff_cat, eff_desc in effects:
        out.append(_make_entry(
            uid=f"hfm-fx:{eff_id}",
            name=eff_id.replace("-", " ").title(),
            description=eff_desc,
            category=eff_cat,
            source_repo="https://github.com/2boysfromtown/hyperframes-motion",
            license_name="MIT",
            attribution="Copyright (c) 2026 2 Boys From Town (2BFT)",
            compatibility="hyperframes-native",
            dependencies=["gsap"],
            aspect_ratios=["16:9", "9:16", "1:1"],
            duration_range=[0.4, 8.0],
            animation_properties=["filter", "clipPath", "transform", "opacity"],
            text_fields=[],
            color_fields=["accent"],
            image_fields=[],
            data_fields=[],
            tags=["hyperframes-motion", eff_cat, eff_id],
            adapter_kind="effect-css",
            source_ref="skills/hyperframes-motion/css/motion-effects.css",
        ))
    return out


def _collect_tscaps_graphics(tscaps_dir: Path) -> List[Dict]:
    out: List[Dict] = []
    gfx = tscaps_dir / "presets" / "graphics"
    if not gfx.is_dir():
        return out
    for pjson in sorted(gfx.rglob("preset.json")):
        data = json.loads(pjson.read_text(encoding="utf-8"))
        gid = str(data.get("id") or pjson.parent.name)
        fields = [str(f.get("id") or "") for f in (data.get("fields") or []) if isinstance(f, dict)]
        color_fields = [str(f.get("id") or "") for f in (data.get("fields") or []) if isinstance(f, dict) and f.get("kind") == "color"]
        text_fields = [k for k in fields if k not in color_fields]
        out.append(_make_entry(
            uid=f"tscaps:{gid}",
            name=data.get("name") or gid,
            description=data.get("description") or gid,
            category=str(data.get("category") or "ui"),
            source_repo="https://github.com/francozanardi/tscaps",
            license_name="MIT (presets/ only; AGPL apps/studio excluded)",
            attribution="Copyright (c) 2026 Franco Zanardi (tscaps MIT presets)",
            compatibility="hyperframes-ported",
            dependencies=["gsap"],
            aspect_ratios=["9:16", "16:9", "1:1"],
            duration_range=[1.5, 8.0],
            animation_properties=["opacity", "y", "scale"],
            text_fields=text_fields or ["text"],
            color_fields=color_fields or ["accent"],
            image_fields=["avatar"] if "comment" in gid or "follow" in gid else [],
            data_fields=[],
            tags=["tscaps", "social", str(data.get("category") or "card"), gid],
            adapter_kind="card-ported",
            source_ref=f"presets/graphics/{pjson.parent.name}",
        ))
    return out


def _collect_amicro_and_extras(extra_dir: Path) -> List[Dict]:
    out: List[Dict] = []
    am_reg = extra_dir / "amicro" / "registry.json"
    if am_reg.is_file():
        data = json.loads(am_reg.read_text(encoding="utf-8"))
        for item in data.get("items") or []:
            nm = str(item.get("name") or "").strip()
            if not nm:
                continue
            cat = "transition" if any(k in nm for k in ("wipe", "slide", "fade", "zoom", "flip", "blur")) else "ui"
            out.append(_make_entry(
                uid=f"amicro:{nm}",
                name=nm.replace("-", " ").title(),
                description=item.get("description") or f"Micro-transition primitive '{nm}'.",
                category=cat,
                source_repo="https://github.com/Subhan-code/Amicro--Micro-transitions-",
                license_name="MIT",
                attribution="Copyright (c) 2026 Syed Subhan Uddin (Amicro)",
                compatibility="hyperframes-ported",
                dependencies=["gsap"],
                aspect_ratios=["16:9", "9:16", "1:1"],
                duration_range=[0.3, 2.5],
                animation_properties=["transform", "opacity"],
                text_fields=["title"],
                color_fields=["primary", "accent"],
                image_fields=[],
                data_fields=[],
                tags=["amicro", "micro-transition", cat, nm],
                adapter_kind="transition-ported" if cat == "transition" else "card-ported",
                source_ref=f"registry:{nm}",
            ))
    frt = extra_dir / "free-remotion-templates"
    if frt.is_dir():
        for tsx in sorted(frt.rglob("*.tsx"))[:30]:
            slug = tsx.stem
            if slug.lower() in ("index", "root"):
                continue
            out.append(_make_entry(
                uid=f"rendercomp:{slug}",
                name=f"RenderComp {slug}",
                description=f"Component archetype '{slug}' ported from RenderComp MIT collection.",
                category="ui" if "card" in slug.lower() else "fx",
                source_repo="https://github.com/RenderComp/free-remotion-templates",
                license_name="MIT",
                attribution="Copyright (c) 2026 Trimora Inc. (RenderComp)",
                compatibility="hyperframes-ported",
                dependencies=["gsap"],
                aspect_ratios=["16:9", "9:16"],
                duration_range=[2.0, 8.0],
                animation_properties=["transform", "opacity"],
                text_fields=["title"],
                color_fields=["primary", "accent"],
                image_fields=[],
                data_fields=[],
                tags=["rendercomp", slug.lower()],
                adapter_kind="card-ported",
                source_ref=str(tsx.relative_to(frt)).replace("\\", "/"),
            ))
    mm = extra_dir / "map-motion" / "assets" / "examples"
    if mm.is_dir():
        for ex in sorted(mm.glob("*.json")):
            out.append(_make_entry(
                uid=f"mapmotion:{ex.stem}",
                name=f"Map Motion {ex.stem.replace('_', ' ').title()}",
                description=f"Animated route & map flythrough preset '{ex.stem}'.",
                category="map",
                source_repo="https://github.com/SpaceZephyr/map-motion",
                license_name="MIT",
                attribution="Copyright (c) 2026 SpaceZephyr (map-motion)",
                compatibility="hyperframes-ported",
                dependencies=["gsap", "svg"],
                aspect_ratios=["16:9", "9:16"],
                duration_range=[3.0, 10.0],
                animation_properties=["strokeDashoffset", "transform", "opacity"],
                text_fields=["title", "location"],
                color_fields=["primary", "accent"],
                image_fields=[],
                data_fields=["coordinates"],
                tags=["map", "route", "travel", ex.stem],
                adapter_kind="opus-ported",
                source_ref=f"assets/examples/{ex.name}",
            ))
    return out


def build_all(staging: Path = DEFAULT_STAGING, extra: Path = DEFAULT_EXTRA, hf_json: Path = DEFAULT_HF_CATALOG) -> Dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    opus_entries, opus_styles = _collect_opus(staging / "opus-motion-library")
    hf_entries = _collect_hyperframes_catalog(hf_json)
    anve_entries = _collect_anveai(staging / "anveai-motion-pack")
    hfm_entries = _collect_hyperframes_motion(staging / "hyperframes-motion")
    ts_entries = _collect_tscaps_graphics(staging / "tscaps")
    extra_entries = _collect_amicro_and_extras(extra)

    all_entries: List[Dict] = []
    seen = set()
    for e in (opus_entries + hf_entries + hfm_entries + anve_entries + ts_entries + extra_entries):
        if e["id"] not in seen:
            seen.add(e["id"])
            all_entries.append(e)

    (OUT_DIR / "motion_catalog.json").write_text(
        json.dumps(all_entries, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    (OUT_DIR / "visual_styles.json").write_text(
        json.dumps(opus_styles, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    stats = {
        "total": len(all_entries),
        "opus_catalog_and_transitions": len(opus_entries),
        "opus_styles": len(opus_styles),
        "hyperframes_official": len(hf_entries),
        "anveai_motion_pack": len(anve_entries),
        "hyperframes_motion": len(hfm_entries),
        "tscaps_mit_graphics": len(ts_entries),
        "extra_mit_packs": len(extra_entries),
        "transitions": sum(1 for e in all_entries if e["category"] == "transition"),
    }
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--staging", type=Path, default=DEFAULT_STAGING)
    parser.add_argument("--extra", type=Path, default=DEFAULT_EXTRA)
    parser.add_argument("--hf", type=Path, default=DEFAULT_HF_CATALOG)
    args = parser.parse_args()
    print(json.dumps(build_all(args.staging, args.extra, args.hf), indent=2))
