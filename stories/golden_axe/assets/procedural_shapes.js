/* gax_shapes — procedural drawing primitives (no images, no external assets).

   Every function draws with Canvas2D vector paths or gradients.  Colours are
   plain CSS strings so they can be lerped by the lighting system.
*/
(function (Gax) {
  "use strict";

  var M = Gax.M;

  function roundRect(ctx, x, y, w, h, r) {
    var rr = Math.min(r, Math.abs(w) / 2, Math.abs(h) / 2);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.lineTo(x + w - rr, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rr);
    ctx.lineTo(x + w, y + h - rr);
    ctx.quadraticCurveTo(x + w, y + h, x + w - rr, y + h);
    ctx.lineTo(x + rr, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - rr);
    ctx.lineTo(x, y + rr);
    ctx.quadraticCurveTo(x, y, x + rr, y);
    ctx.closePath();
  }

  function ellipse(ctx, x, y, rx, ry, rot) {
    ctx.beginPath();
    ctx.ellipse(x, y, Math.max(0.01, rx), Math.max(0.01, ry), rot || 0, 0, Math.PI * 2);
  }

  /* A soft radial glow (additive-friendly). */
  function glow(ctx, x, y, r, colour, alpha) {
    if (r <= 0 || alpha <= 0) { return; }
    var g = ctx.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, M.rgba(colour, alpha));
    g.addColorStop(0.35, M.rgba(colour, alpha * 0.62));
    g.addColorStop(0.72, M.rgba(colour, alpha * 0.18));
    g.addColorStop(1, M.rgba(colour, 0));
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
  }

  /* Lens flare: bright core + cross streaks. */
  function flare(ctx, x, y, r, colour, alpha, rot) {
    if (alpha <= 0.001) { return; }
    glow(ctx, x, y, r * 2.4, colour, alpha * 0.55);
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(rot || 0);
    ctx.globalCompositeOperation = "lighter";
    var g = ctx.createLinearGradient(-r * 3, 0, r * 3, 0);
    g.addColorStop(0, M.rgba(colour, 0));
    g.addColorStop(0.5, M.rgba(colour, alpha * 0.85));
    g.addColorStop(1, M.rgba(colour, 0));
    ctx.fillStyle = g;
    ctx.fillRect(-r * 3, -r * 0.045, r * 6, r * 0.09);
    ctx.fillRect(-r * 0.045, -r * 2.1, r * 0.09, r * 4.2);
    ctx.restore();
  }

  /* Polygon through points, optionally closed, with straight or smoothed edges. */
  function poly(ctx, pts, close) {
    if (!pts || !pts.length) { return; }
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (var i = 1; i < pts.length; i++) { ctx.lineTo(pts[i].x, pts[i].y); }
    if (close) { ctx.closePath(); }
  }

  /* Smooth closed blob via Catmull-Rom → bezier conversion. */
  function blob(ctx, pts, close) {
    var n = pts.length;
    if (n < 3) { poly(ctx, pts, true); return; }
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (var i = 0; i < n; i++) {
      var p0 = pts[(i - 1 + n) % n];
      var p1 = pts[i];
      var p2 = pts[(i + 1) % n];
      var p3 = pts[(i + 2) % n];
      var c1x = p1.x + (p2.x - p0.x) / 6;
      var c1y = p1.y + (p2.y - p0.y) / 6;
      var c2x = p2.x - (p3.x - p1.x) / 6;
      var c2y = p2.y - (p3.y - p1.y) / 6;
      ctx.bezierCurveTo(c1x, c1y, c2x, c2y, p2.x, p2.y);
    }
    if (close !== false) { ctx.closePath(); }
  }

  /* Wavy horizontal water band between y0 (top) and y1 (bottom). */
  function waveBand(ctx, x0, x1, y, amp, wavelength, phase, steps) {
    steps = steps || 40;
    ctx.beginPath();
    ctx.moveTo(x0, y);
    for (var i = 0; i <= steps; i++) {
      var u = i / steps;
      var x = M.lerp(x0, x1, u);
      var yy = y + Math.sin(u * (x1 - x0) / wavelength * Math.PI * 2 + phase) * amp;
      ctx.lineTo(x, yy);
    }
  }

  /* Vertical linear gradient from a colour list [[stop, css], ...]. */
  function vGradient(ctx, y0, y1, stops) {
    var g = ctx.createLinearGradient(0, y0, 0, y1);
    for (var i = 0; i < stops.length; i++) { g.addColorStop(stops[i][0], stops[i][1]); }
    return g;
  }

  function hGradient(ctx, x0, x1, stops) {
    var g = ctx.createLinearGradient(x0, 0, x1, 0);
    for (var i = 0; i < stops.length; i++) { g.addColorStop(stops[i][0], stops[i][1]); }
    return g;
  }

  /* Metallic linear gradient across an angle (used by blades and buckets). */
  function metal(ctx, x0, y0, x1, y1, stops) {
    var g = ctx.createLinearGradient(x0, y0, x1, y1);
    for (var i = 0; i < stops.length; i++) { g.addColorStop(stops[i][0], stops[i][1]); }
    return g;
  }

  function shadowBlob(ctx, x, y, rx, ry, alpha, colour) {
    var g = ctx.createRadialGradient(x, y, 0, x, y, Math.max(rx, ry));
    g.addColorStop(0, M.rgba(colour || "#0b160f", alpha));
    g.addColorStop(0.6, M.rgba(colour || "#0b160f", alpha * 0.55));
    g.addColorStop(1, M.rgba(colour || "#0b160f", 0));
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(1, ry / Math.max(1, rx));
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(0, 0, rx, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  /* --- leaf / canopy helpers (shared by the environment and the props) --- */
  function leafCluster(ctx, x, y, r, colour, alpha, seed, lobes) {
    var rand = M.rng(seed);
    lobes = lobes || 5;
    ctx.save();
    ctx.globalAlpha = alpha == null ? 1 : alpha;
    ctx.fillStyle = colour;
    for (var i = 0; i < lobes; i++) {
      var a = (i / lobes) * Math.PI * 2 + rand() * 0.6;
      var d = r * (0.28 + rand() * 0.42);
      ellipse(ctx, x + Math.cos(a) * d, y + Math.sin(a) * d * 0.78,
        r * (0.46 + rand() * 0.26), r * (0.36 + rand() * 0.22), a);
      ctx.fill();
    }
    ctx.restore();
  }

  /* Simple stylised leaf shape, anchored at (x, y) and pointing along angle. */
  function leaf(ctx, x, y, len, wid, angle, colour) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.fillStyle = colour;
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.quadraticCurveTo(len * 0.45, -wid, len, 0);
    ctx.quadraticCurveTo(len * 0.45, wid, 0, 0);
    ctx.fill();
    ctx.restore();
  }

  Gax.Shapes = {
    roundRect: roundRect,
    ellipse: ellipse,
    glow: glow,
    flare: flare,
    poly: poly,
    blob: blob,
    waveBand: waveBand,
    vGradient: vGradient,
    hGradient: hGradient,
    metal: metal,
    shadowBlob: shadowBlob,
    leafCluster: leafCluster,
    leaf: leaf
  };
})(window.Gax = window.Gax || {});
