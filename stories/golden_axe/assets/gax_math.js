/* GaxMath — easing, interpolation and deterministic randomness.

   Isolated helper for the Golden Axe story.  Every value that must be
   reproducible (easing, noise, pseudo random numbers, colour maths) lives here
   so the scenes never call Math.random or read the wall clock.
*/
(function (Gax) {
  "use strict";

  var PI = Math.PI;
  var TAU = PI * 2;

  function clamp(v, lo, hi) {
    return v < lo ? lo : (v > hi ? hi : v);
  }
  function lerp(a, b, t) { return a + (b - a) * t; }
  function inv(v, a, b) {
    if (b === a) { return 0; }
    return clamp((v - a) / (b - a), 0, 1);
  }
  function smoothstep(a, b, v) {
    var t = inv(v, a, b);
    return t * t * (3 - 2 * t);
  }
  function smoothstep2(a, b, v) {
    var t = inv(v, a, b);
    return t * t * t * (t * (t * 6 - 15) + 10);
  }
  // Smooth window: 0 → 1 between a..b, 1 → 0 between c..d (all eased).
  function window01(a, b, c, d, v) {
    return smoothstep(a, b, v) * (1 - smoothstep(c, d, v));
  }

  // ---------------------------------------------------------------- easing
  var ease = {
    linear: function (t) { return t; },
    inQuad: function (t) { return t * t; },
    outQuad: function (t) { return 1 - (1 - t) * (1 - t); },
    inOutQuad: function (t) { return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2; },
    inCubic: function (t) { return t * t * t; },
    outCubic: function (t) { return 1 - Math.pow(1 - t, 3); },
    inOutCubic: function (t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; },
    inQuart: function (t) { return t * t * t * t; },
    outQuart: function (t) { return 1 - Math.pow(1 - t, 4); },
    inOutQuart: function (t) { return t < 0.5 ? 8 * t * t * t * t : 1 - Math.pow(-2 * t + 2, 4) / 2; },
    outSine: function (t) { return Math.sin(t * PI / 2); },
    inSine: function (t) { return 1 - Math.cos(t * PI / 2); },
    inOutSine: function (t) { return -(Math.cos(PI * t) - 1) / 2; },
    outExpo: function (t) { return t === 1 ? 1 : 1 - Math.pow(2, -10 * t); },
    inExpo: function (t) { return t === 0 ? 0 : Math.pow(2, 10 * t - 10); },
    inOutExpo: function (t) {
      if (t === 0 || t === 1) { return t; }
      return t < 0.5 ? Math.pow(2, 20 * t - 10) / 2 : (2 - Math.pow(2, -20 * t + 10)) / 2;
    },
    outBack: function (t, s) {
      s = s == null ? 1.70158 : s;
      var c3 = s + 1;
      return 1 + c3 * Math.pow(t - 1, 3) + s * Math.pow(t - 1, 2);
    },
    inBack: function (t, s) {
      s = s == null ? 1.70158 : s;
      return (s + 1) * t * t * t - s * t * t;
    },
    outElastic: function (t) {
      if (t === 0 || t === 1) { return t; }
      var c4 = TAU / 3;
      return Math.pow(2, -10 * t) * Math.sin((t * 10 - 0.75) * c4) + 1;
    },
    outBounce: function (t) {
      var n1 = 7.5625, d1 = 2.75;
      if (t < 1 / d1) { return n1 * t * t; }
      if (t < 2 / d1) { t -= 1.5 / d1; return n1 * t * t + 0.75; }
      if (t < 2.5 / d1) { t -= 2.25 / d1; return n1 * t * t + 0.9375; }
      t -= 2.625 / d1;
      return n1 * t * t + 0.984375;
    }
  };

  /* eased interpolation between two values */
  function mix(a, b, t, fn) {
    var e = fn ? fn(clamp(t, 0, 1)) : clamp(t, 0, 1);
    return lerp(a, b, e);
  }

  /* Piecewise keyframe track: keys = [[time, value, easeName?], ...]
     The easing name applies to the segment that *ends* at that key. */
  function track(t, keys, defaultEase) {
    if (!keys || keys.length === 0) { return 0; }
    if (t <= keys[0][0]) { return keys[0][1]; }
    for (var i = 1; i < keys.length; i++) {
      var k = keys[i];
      if (t <= k[0]) {
        var p = keys[i - 1];
        var span = k[0] - p[0];
        var u = span <= 0 ? 1 : (t - p[0]) / span;
        var fn = ease[k[2] || defaultEase || "inOutCubic"];
        return lerp(p[1], k[1], fn(u));
      }
    }
    return keys[keys.length - 1][1];
  }

  // ---------------------------------------------------------------- noise
  function hash1(n) {
    var s = Math.sin(n * 127.1 + 311.7) * 43758.5453123;
    return s - Math.floor(s);
  }
  function hash2(x, y) {
    var s = Math.sin(x * 127.1 + y * 311.7 + 74.7) * 43758.5453123;
    return s - Math.floor(s);
  }
  function noise1(x) {
    var i = Math.floor(x);
    var f = x - i;
    var u = f * f * (3 - 2 * f);
    return lerp(hash1(i), hash1(i + 1), u);
  }
  function noise2(x, y) {
    var ix = Math.floor(x), iy = Math.floor(y);
    var fx = x - ix, fy = y - iy;
    var ux = fx * fx * (3 - 2 * fx);
    var uy = fy * fy * (3 - 2 * fy);
    return lerp(
      lerp(hash2(ix, iy), hash2(ix + 1, iy), ux),
      lerp(hash2(ix, iy + 1), hash2(ix + 1, iy + 1), ux),
      uy
    );
  }
  /* fractal brownian motion noise, range ~0..1 */
  function fbm2(x, y, octaves) {
    var total = 0, amp = 0.5, freq = 1, norm = 0;
    octaves = octaves || 4;
    for (var o = 0; o < octaves; o++) {
      total += noise2(x * freq, y * freq) * amp;
      norm += amp;
      amp *= 0.5;
      freq *= 2.03;
    }
    return total / norm;
  }

  /* Mulberry32 — deterministic seeded PRNG used for all layout randomness. */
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
    f.pick = function (arr) { return arr[Math.floor(f() * arr.length) % arr.length]; };
    f.sign = function () { return f() < 0.5 ? -1 : 1; };
    return f;
  }

  // ---------------------------------------------------------------- colour
  function hexToRgb(hex) {
    var h = String(hex || "").replace("#", "");
    if (h.length === 3) { h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2]; }
    var n = parseInt(h, 16);
    if (isNaN(n)) { return { r: 0, g: 0, b: 0 }; }
    return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
  }
  function rgba(hex, a) {
    var c = hexToRgb(hex);
    return "rgba(" + c.r + "," + c.g + "," + c.b + "," + a + ")";
  }
  function mixColour(a, b, t) {
    var ca = hexToRgb(a), cb = hexToRgb(b);
    var r = Math.round(lerp(ca.r, cb.r, t));
    var g = Math.round(lerp(ca.g, cb.g, t));
    var bl = Math.round(lerp(ca.b, cb.b, t));
    return "#" + ((1 << 24) + (r << 16) + (g << 8) + bl).toString(16).slice(1);
  }
  function shade(hex, amount) {
    return mixColour(hex, amount >= 0 ? "#ffffff" : "#000000", Math.abs(amount));
  }

  // ---------------------------------------------------------------- vectors
  function v(x, y) { return { x: x, y: y }; }
  function add(a, b) { return { x: a.x + b.x, y: a.y + b.y }; }
  function sub(a, b) { return { x: a.x - b.x, y: a.y - b.y }; }
  function mul(a, k) { return { x: a.x * k, y: a.y * k }; }
  function len(a) { return Math.sqrt(a.x * a.x + a.y * a.y); }
  function norm(a) {
    var l = len(a) || 1;
    return { x: a.x / l, y: a.y / l };
  }
  function dist(a, b) { return len(sub(a, b)); }
  function rotate(p, angle, origin) {
    origin = origin || { x: 0, y: 0 };
    var dx = p.x - origin.x, dy = p.y - origin.y;
    var c = Math.cos(angle), s = Math.sin(angle);
    return { x: origin.x + dx * c - dy * s, y: origin.y + dx * s + dy * c };
  }
  function deg(radians) { return radians * 180 / PI; }
  function rad(degrees) { return degrees * PI / 180; }

  // ---------------------------------------------------------------- physics
  /* Closed-form free fall used by the axe: returns distance fallen after t. */
  function gravity(seconds, g, v0) {
    v0 = v0 || 0;
    return v0 * seconds + 0.5 * (g == null ? 2100 : g) * seconds * seconds;
  }
  /* Ballistic velocity needed to reach a height h in t seconds. */
  function ballisticV0(h, seconds, g) {
    g = g == null ? 2100 : g;
    return (h - 0.5 * g * seconds * seconds) / Math.max(1e-6, seconds);
  }

  Gax.M = Gax.M || {};
  Gax.M.PI = PI;
  Gax.M.TAU = TAU;
  Gax.M.clamp = clamp;
  Gax.M.lerp = lerp;
  Gax.M.inv = inv;
  Gax.M.smoothstep = smoothstep;
  Gax.M.smoothstep2 = smoothstep2;
  Gax.M.window01 = window01;
  Gax.M.ease = ease;
  Gax.M.mix = mix;
  Gax.M.track = track;
  Gax.M.hash1 = hash1;
  Gax.M.hash2 = hash2;
  Gax.M.noise1 = noise1;
  Gax.M.noise2 = noise2;
  Gax.M.fbm2 = fbm2;
  Gax.M.rng = rng;
  Gax.M.hexToRgb = hexToRgb;
  Gax.M.rgba = rgba;
  Gax.M.mixColour = mixColour;
  Gax.M.shade = shade;
  Gax.M.v = v;
  Gax.M.add = add;
  Gax.M.sub = sub;
  Gax.M.mul = mul;
  Gax.M.len = len;
  Gax.M.norm = norm;
  Gax.M.dist = dist;
  Gax.M.rotate = rotate;
  Gax.M.deg = deg;
  Gax.M.rad = rad;
  Gax.M.gravity = gravity;
  Gax.M.ballisticV0 = ballisticV0;
})(window.Gax = window.Gax || {});
