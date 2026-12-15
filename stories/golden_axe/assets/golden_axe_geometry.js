/* golden_axe_geometry — the one procedural layout source shared by every scene.

   Attaches `Gax.Geo` in the browser and exports the same object to Node, so the
   scene code, the standalone geometry check and the automated tests all measure
   the exact same pond, tree, rock and prop coordinates.

   World coordinates are 1440 x 2200 "story units".  A 9:16 frame shows a
   1080 x 1920 window of that world, so the camera has real room to pan and
   push in without ever revealing empty margins.
*/
(function (root) {
  "use strict";

  var SEED = 20261125;

  var C = {
    W: 1080,
    H: 1920,
    worldW: 1440,
    worldH: 2200,
    seed: SEED,

    // ---- sky / distance -------------------------------------------------
    horizonY: 600,
    sun: { x: 330, y: 360, r: 96 },

    // ---- pond -----------------------------------------------------------
    pond: { cx: 900, cy: 1210, rx: 380, ry: 190 },
    waterTopY: 1020,
    waterBottomY: 1400,

    // ---- ground ---------------------------------------------------------
    bankFarY: 1020,
    shoreNearY: 1400,
    groundY: 1530,          // y where the woodcutter's feet plant

    // ---- hero staging ---------------------------------------------------
    tree: { x: 300, y: 1532 },
    treeRight: { x: 1338, y: 1462 },
    stump: { x: 606, y: 1530, w: 162, h: 68 },
    woodcutter: { x: 520, y: 1530, scale: 1.0 },
    woodcutterStartX: 120,
    woodcutterStopX: 520,
    woodcutterSitX: 566,
    woodcutterSitY: 1478,
    fairyHome: { x: 900, y: 1118 },
    goldenHome: { x: 900, y: 1064 },

    // ---- axes -----------------------------------------------------------
    axeScale: 1.42,
    axeFall: {
      release: { x: 664, y: 1312 },
      impact: { x: 884, y: 1272 },
      flight: 0.80,          // seconds release → splash
      g: 2050,
      releaseAt: 2.95,       // scene-2 local time of the slip
      spin: 8.6              // radians/second
    },

    // ---- camera ---------------------------------------------------------
    homeCamera: { cx: 600, cy: 1240, zoom: 1.0 },

    // ---- woodcutter proportions (all distances above the feet, at scale 1) --
    body: {
      height: 360,
      headR: 40,
      headY: 322,        // head centre above the feet
      neckY: 286,
      shoulderY: 276,
      chestY: 230,
      hipY: 160,
      kneeY: 80,
      upperArm: 66,
      foreArm: 60,
      handR: 11,
      shoulderHalf: 34
    },
    fairyBody: {
      height: 168,
      headR: 25,
      headY: 148,
      shoulderY: 122,
      hipY: 76,
      armLen: 40
    },

    // ---- fixed decorative layout (identical in every scene) -------------
    rocks: [
      { x: 176, y: 1608, rx: 58, ry: 31, tone: 0.15, seed: 11 },
      { x: 1216, y: 1612, rx: 46, ry: 26, tone: 0.45, seed: 12 },
      { x: 1012, y: 1046, rx: 40, ry: 21, tone: 0.72, seed: 13 },
      { x: 702, y: 1040, rx: 30, ry: 16, tone: 0.24, seed: 14 },
      { x: 1244, y: 1588, rx: 68, ry: 35, tone: 0.62, seed: 15 },
      { x: 560, y: 1054, rx: 27, ry: 15, tone: 0.88, seed: 16 },
      { x: 1104, y: 1412, rx: 23, ry: 12, tone: 0.36, seed: 17 },
      { x: 268, y: 1494, rx: 35, ry: 19, tone: 0.55, seed: 18 }
    ],
    reeds: [
      { x: 548, y: 1400, h: 96, lean: -0.10, seed: 21 },
      { x: 584, y: 1406, h: 74, lean: 0.06, seed: 22 },
      { x: 1132, y: 1396, h: 88, lean: 0.12, seed: 23 },
      { x: 1172, y: 1404, h: 70, lean: -0.05, seed: 24 },
      { x: 1236, y: 1410, h: 82, lean: 0.09, seed: 25 },
      { x: 524, y: 1404, h: 66, lean: 0.04, seed: 26 }
    ]
  };

  // ---------------------------------------------------------------- helpers
  function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }
  function lerp(a, b, t) { return a + (b - a) * t; }
  function inv(v, a, b) { return clamp((v - a) / (b - a || 1e-6), 0, 1); }
  function smoothstep(a, b, v) {
    var t = inv(v, a, b);
    return t * t * (3 - 2 * t);
  }
  function hash1(n) {
    var s = Math.sin(n * 127.1 + 311.7) * 43758.5453123;
    return s - Math.floor(s);
  }
  function hash2(x, y) {
    var s = Math.sin(x * 127.1 + y * 311.7 + 74.7) * 43758.5453123;
    return s - Math.floor(s);
  }
  function noise1(x) {
    var i = Math.floor(x), f = x - i, u = f * f * (3 - 2 * f);
    return lerp(hash1(i), hash1(i + 1), u);
  }
  function rng(seed) {
    var a = seed >>> 0;
    var f = function () {
      a = (a + 0x6D2B79F5) >>> 0;
      var t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
    f.range = function (lo, hi) { return lo + (hi - lo) * f(); };
    f.int = function (lo, hi) { return Math.floor(lo + (hi - lo + 1) * f()); };
    f.sign = function () { return f() < 0.5 ? -1 : 1; };
    return f;
  }

  // ---------------------------------------------------------------- shapes
  /* Wobbly pond polygon — the single silhouette used by the water clip. */
  function pondPolygon(steps) {
    steps = steps || 96;
    var p = C.pond;
    var pts = [];
    for (var i = 0; i < steps; i++) {
      var a = (i / steps) * Math.PI * 2;
      var wob = 1
        + 0.036 * Math.sin(a * 3 + 0.7)
        + 0.024 * Math.sin(a * 5 + 2.1)
        + 0.016 * Math.sin(a * 7 + 4.0)
        + 0.018 * (noise1(i * 0.37) - 0.5);
      pts.push({ x: p.cx + Math.cos(a) * p.rx * wob, y: p.cy + Math.sin(a) * p.ry * wob });
    }
    return pts;
  }

  /* Near shoreline polyline (front bank edge), used for the shore highlight. */
  function shorePolyline(steps) {
    steps = steps || 64;
    var p = C.pond;
    var pts = [];
    for (var i = 0; i <= steps; i++) {
      var u = i / steps;
      var a = Math.PI * (0.02 + 0.96 * u);
      pts.push({
        x: p.cx + Math.cos(a) * p.rx * 1.035,
        y: p.cy + Math.sin(a) * p.ry * 1.05 + 6 * Math.sin(u * 9.3)
      });
    }
    return pts;
  }

  /* Point inside the pond (used by the splash test). */
  function pointInPond(x, y) {
    var p = C.pond;
    var dx = (x - p.cx) / p.rx;
    var dy = (y - p.cy) / p.ry;
    return (dx * dx + dy * dy) <= 1.0;
  }

  /* Full tree footprint, bottom-anchored at (x, y). */
  function treeRect(x, y, h, w) {
    return {
      x: x - w / 2, y: y - h, w: w, h: h,
      trunk: { x: x - w * 0.17, y: y - h * 0.60, w: w * 0.34, h: h * 0.60 },
      canopy: { x: x - w * 0.95, y: y - h * 1.00, w: w * 1.90, h: h * 0.68 },
      branches: [
        { x: x - w * 0.64, y: y - h * 0.72, w: w * 0.50, h: h * 0.10 },
        { x: x + w * 0.14, y: y - h * 0.82, w: w * 0.52, h: h * 0.09 }
      ]
    };
  }

  function axeBounds(scale) {
    var s = scale || C.axeScale;
    return { w: 172 * s, h: 236 * s, handleW: 24 * s, headW: 104 * s, headH: 78 * s };
  }

  function worldBounds() {
    return { x: 0, y: 0, w: C.worldW, h: C.worldH };
  }

  /* Keep a camera inside the world and return the visible world rect. */
  function clampCamera(cam) {
    var zoom = clamp(cam.zoom || 1, 0.9, 2.4);
    var vw = C.W / zoom;
    var vh = C.H / zoom;
    var cx = clamp(cam.cx == null ? C.homeCamera.cx : cam.cx, vw / 2, C.worldW - vw / 2);
    var cy = clamp(cam.cy == null ? C.homeCamera.cy : cam.cy, vh / 2, C.worldH - vh / 2);
    return { cx: cx, cy: cy, zoom: zoom, vw: vw, vh: vh, x: cx - vw / 2, y: cy - vh / 2 };
  }

  /* Convert a world point to stage pixels for a clamped camera. */
  function worldToStage(cam, x, y) {
    var c = cam.vw ? cam : clampCamera(cam);
    return { x: (x - c.x) * c.zoom, y: (y - c.y) * c.zoom };
  }

  /* Convert a stage pixel back to world coordinates. */
  function stageToWorld(cam, x, y) {
    var c = cam.vw ? cam : clampCamera(cam);
    return { x: c.x + x / c.zoom, y: c.y + y / c.zoom };
  }

  var Geo = {
    C: C,
    SEED: SEED,
    clamp: clamp,
    lerp: lerp,
    inv: inv,
    smoothstep: smoothstep,
    hash1: hash1,
    hash2: hash2,
    noise1: noise1,
    rng: rng,
    pondPolygon: pondPolygon,
    shorePolyline: shorePolyline,
    pointInPond: pointInPond,
    treeRect: treeRect,
    axeBounds: axeBounds,
    worldBounds: worldBounds,
    clampCamera: clampCamera,
    worldToStage: worldToStage,
    stageToWorld: stageToWorld
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = Geo;
  }
  root.Gax = root.Gax || {};
  root.Gax.Geo = Geo;
})(typeof globalThis !== "undefined" ? globalThis : this);
