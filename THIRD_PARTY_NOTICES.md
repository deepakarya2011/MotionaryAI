# Third-Party Notices & License Audit (Voiceover to Motion — HyperFrames Integration)

MotionForge Studio inspects licenses carefully before adapting or indexing external open-source work inside `core/hyperframes/` (Voiceover to Motion ONLY). Restricted, AGPL, or unlicensed source code is strictly excluded and never redistributed.

## 1. Directly Integrated / Adapted Permissive Sources

| Repository | URL | License & Copyright | Usage in MotionForge |
| --- | --- | --- | --- |
| HyperFrames | https://github.com/heygen-com/hyperframes | Apache-2.0 — HeyGen | Isolated Voiceover-to-Motion composition contract, CLI `check`/`render` bridge, bundled GSAP runtime, and `448` indexed catalog blocks/components (`hf:*`). |
| Opus Motion Library | https://github.com/GovinduSasanka/opus-motion-library | MIT — Copyright (c) 2026 Govindu Sasanka | Imported parameter metadata for `617` parameterized motions + `69` transition modules (`686` total `opus:*`/`opus-tr:*`) and `84` style tokens; adapted via native GSAP/SVG HyperFrames templates (`core/hyperframes/adapters.py`). No raw React/Remotion runtime bundled. |
| ANVEAI Motion Pack | https://github.com/ANVEAI/motion-pack | MIT (code) / CC0 1.0 (generated media) — Copyright (c) 2026 Anveshana Futurecorp Pvt Ltd | Indexed `40` template schemas (`anve:*`) and timing/cut patterns, rendered via native GSAP/SVG adapters. |
| HyperFrames Motion | https://github.com/2boysfromtown/hyperframes-motion | MIT — Copyright (c) 2026 2 Boys From Town (2BFT) | Indexed `4` native HTML+GSAP templates and `14` CSS/GSAP motion effects/transitions (`hfm:*`, `hfm-fx:*`). |
| HyperFrames Student Kit | https://github.com/alvin-ojoy/hyperframes | MIT (LICENSE) / ISC (`package.json`) — Copyright (c) 2026 Nate Herk | Studied `12` sample talking-head & promo compositions for face-safe bands and PiP layout design. No personal branding or private media copied. |
| TSCaps Presets (`presets/` ONLY) | https://github.com/francozanardi/tscaps | MIT (`presets/LICENSE`) — Copyright (c) 2026 Franco Zanardi | Adapted `26` talking-head graphic card schemas (`tscaps:*`) and caption design patterns. **`apps/studio` (AGPL-3.0) is strictly excluded and not used.** |
| CaptionCat | https://github.com/ItisShikhar/captioncat | MIT — Copyright (c) 2026 Shikhar Srivastava | Adapted MIT caption preset visual tokens (`font`, `weight`, `highlight`, `band`, `anchor`, `animation`) into native `CaptionPreset` definitions. Bundled font binaries with third-party font terms are excluded. |
| Remotion Captioneer | https://github.com/neutral-Stage/remotion-captioneer | MIT — Copyright (c) 2026 Shuvo Roy | Adapted caption animation modes (`word-highlight`, `karaoke`, `typewriter`, `bounce`, `wave`, `glow`, `pill`, `highlighter`, `spotlight`, etc.) into HyperFrames word-level GSAP caption timelines. |
| Remotion Subtitles | https://github.com/ahgsql/remotion-subtitles | MIT — Copyright (c) 2021 Juan Pablo Mejia Duque | Adapted caption visual effect concepts (`Bounce`, `Glitch`, `Neon`, `Fire`, `Lightning`, `3D`, `Tilt-Shift`, `Wave`, `Zoom`, `Shake`) cleanly into CSS/GSAP caption styles. |
| Amicro Micro-Transitions | https://github.com/Subhan-code/Amicro--Micro-transitions- | MIT — Copyright (c) 2026 Syed Subhan Uddin | Indexed `176` micro-transition & UI motion primitives (`amicro:*`) adapted to HyperFrames GSAP transitions/cards. |
| RenderComp Free Templates | https://github.com/RenderComp/free-remotion-templates | MIT — Copyright (c) 2026 Trimora Inc. | Indexed MIT component archetypes (`rendercomp:*`) adapted into native GSAP cards. |
| Map Motion | https://github.com/SpaceZephyr/map-motion | MIT — Copyright (c) 2026 SpaceZephyr | Indexed route/map example schemas (`mapmotion:*`) adapted to SVG stroke-draw route paths. |
| Awesome Motion & Animation | https://github.com/cheercheung/awesome-motion-animation | CC-BY-4.0 | Used strictly as curated discovery index for permissive animation tools (attribution kept here). |
| Awesome Code Video | https://github.com/imjszhang/awesome-code-video | CC0 1.0 Universal | Used strictly as curated discovery index to locate MIT projects above. |

## 2. Design Reference Only / Strictly Excluded from Code or Media Copy

| Repository | URL | License Status | Action Taken |
| --- | --- | --- | --- |
| Remotion Templates Collection | https://github.com/ali-abassi/remotion-templates | No repository `LICENSE` file (`package.json` has no license); contains Remotion dependencies & third-party references | **Excluded.** Inspected metadata (`1000` templates across `100` families) only; zero templates or MP4/PNG assets imported or redistributed. |
| Locomotion | https://github.com/locomotion-pro/locomotion | No repository `LICENSE` file; depends on Remotion | **Excluded.** Design reference only; zero source code or assets imported or redistributed. |
| Remotion Animated Captions | https://github.com/remotion-dev/animated-captions | `UNLICENSED` in `package.json`, no permissive OSS `LICENSE` | **Excluded / Design Reference Only.** Studied visual behavior (`Colored Active Words`, `Scaling Active Word`, `Animated Pill Backdrop`) and implemented 100% original HyperFrames GSAP equivalents without copying source code. |
| TSCaps Studio App (`apps/studio`) | https://github.com/francozanardi/tscaps/tree/main/apps/studio | AGPL-3.0 | **Excluded.** Zero AGPL code used anywhere in MotionForge. |
