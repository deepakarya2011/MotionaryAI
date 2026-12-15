/* gax_particles — deterministic particle systems.

   Three families are used by the story:
     embers      ambient forest motes drifting upward (always on)
     sparkles    golden magical motes released by the fairy / golden axe
     water       droplets flung by splashes and ripples

   All state is a pure function of (time), so seeking to any frame is exact and
   nothing accumulates between renders.
*/
(function (Gax) {
  "use strict";

  var M = Gax.M;
  var S = Gax.Shapes;

  /* ---------------------------------------------------------------- motes */
  function makeAmbient(count, bounds, seed) {
    var rand = M.rng(seed || 90210);
    var list = [];
    for (var i = 0; i < count; i++) {
      list.push({
        x0: bounds.x + rand() * bounds.w,
        y0: bounds.y + rand() * bounds.h,
        r: 1.1 + rand() * 3.4,
        rise: 5 + rand() * 22,
        drift: 6 + rand() * 26,
        phase: rand() * Math.PI * 2,
        freq: 0.25 + rand() * 0.8,
        alpha: 0.10 + rand() * 0.42,
        hue: rand() < 0.72 ? "#fff3c8" : "#d8eeb0"
      });
    }
    return list;
  }

  function drawAmbient(ctx, cam, list, time, bounds, density) {
    density = density == null ? 1 : density;
    if (density <= 0.001) { return; }
    ctx.save();
    ctx.globalCompositeOperation = "lighter";
    var span = bounds.h;
    for (var i = 0; i < list.length; i++) {
      var p = list[i];
      var y = p.y0 - (p.rise * time) % span;
      if (y < bounds.y) { y += span; }
      var x = p.x0 + Math.sin(time * p.freq + p.phase) * p.drift;
      var a = p.alpha * density * (0.55 + 0.45 * Math.sin(time * 1.7 + p.phase));
      var s = Gax.Geo.worldToStage(cam, x, y);
      var r = p.r * cam.zoom;
      S.glow(ctx, s.x, s.y, r * 3.4, p.hue, Math.max(0, a) * 0.85);
      ctx.fillStyle = M.rgba(p.hue, Math.max(0, a));
      ctx.beginPath();
      ctx.arc(s.x, s.y, Math.max(0.5, r * 0.7), 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  /* --------------------------------------------------------------- sparkle */
  /* A burst emitter: `births` is a list of {t, x, y, count, power, hue}. */
  function spawnSparkles(births, seed) {
    var rand = M.rng(seed || 31337);
    var parts = [];
    for (var b = 0; b < births.length; b++) {
      var birth = births[b];
      for (var i = 0; i < (birth.count || 12); i++) {
        var a = rand() * Math.PI * 2;
        var sp = (birth.power || 60) * (0.35 + rand() * 0.9);
        parts.push({
          t0: birth.t,
          life: 0.6 + rand() * 1.4,
          x0: birth.x + (rand() - 0.5) * 26,
          y0: birth.y + (rand() - 0.5) * 26,
          vx: Math.cos(a) * sp,
          vy: Math.sin(a) * sp * 0.72 - 30 - rand() * 50,
          size: 2.2 + rand() * 4.2,
          spin: (rand() - 0.5) * 6,
          hue: birth.hue || (rand() < 0.5 ? "#ffe27a" : "#fff6d0")
        });
      }
    }
    return parts;
  }

  function drawSparkles(ctx, cam, parts, time, opts) {
    opts = opts || {};
    var fade = opts.fade == null ? 1 : opts.fade;
    if (fade <= 0.001) { return; }
    ctx.save();
    ctx.globalCompositeOperation = "lighter";
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i];
      var age = time - p.t0;
      if (age < 0 || age > p.life) { continue; }
      var u = age / p.life;
      var x = p.x0 + p.vx * age;
      var y = p.y0 + p.vy * age + 0.5 * 120 * age * age;
      var a = (1 - u) * (1 - u) * fade;
      var s = Gax.Geo.worldToStage(cam, x, y);
      var r = p.size * (1 - u * 0.45) * cam.zoom;
      var tw = 0.65 + 0.35 * Math.sin(age * 18 + p.spin);
      S.glow(ctx, s.x, s.y, r * 4.2, p.hue, a * 0.55 * tw);
      // 4-point star
      ctx.save();
      ctx.translate(s.x, s.y);
      ctx.rotate(p.spin * age);
      ctx.fillStyle = M.rgba(p.hue, a * 0.95);
      ctx.beginPath();
      ctx.moveTo(0, -r * 1.6);
      ctx.lineTo(r * 0.34, 0);
      ctx.lineTo(0, r * 1.6);
      ctx.lineTo(-r * 0.34, 0);
      ctx.closePath();
      ctx.fill();
      ctx.beginPath();
      ctx.moveTo(-r * 1.2, 0);
      ctx.lineTo(0, r * 0.3);
      ctx.lineTo(r * 1.2, 0);
      ctx.lineTo(0, -r * 0.3);
      ctx.closePath();
      ctx.fill();
      ctx.restore();
    }
    ctx.restore();
  }

  /* Continuous fairy aura: motes orbiting a point. */
  function drawAura(ctx, cam, cx, cy, radius, count, time, alpha, hue, seed) {
    if (alpha <= 0.001) { return; }
    var rand = M.rng(seed || 4242);
    ctx.save();
    ctx.globalCompositeOperation = "lighter";
    for (var i = 0; i < count; i++) {
      var phase = rand() * Math.PI * 2;
      var orbit = radius * (0.55 + rand() * 0.65);
      var speed = 0.5 + rand() * 1.3;
      var bob = (rand() - 0.5) * 30;
      var a = time * speed + phase;
      var x = cx + Math.cos(a) * orbit;
      var y = cy + Math.sin(a) * orbit * 0.42 + bob * Math.sin(time * 1.4 + phase);
      var s = Gax.Geo.worldToStage(cam, x, y);
      var r = (1.6 + rand() * 2.6) * cam.zoom;
      var tw = 0.5 + 0.5 * Math.sin(time * 5 + phase * 2);
      S.glow(ctx, s.x, s.y, r * 5, hue, alpha * 0.42 * tw);
      ctx.fillStyle = M.rgba("#fffbe6", alpha * 0.8 * tw);
      ctx.beginPath();
      ctx.arc(s.x, s.y, r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  /* ----------------------------------------------------------- water drops */
  function spawnDrops(x, y, count, power, seed) {
    var rand = M.rng(seed || 777);
    var list = [];
    for (var i = 0; i < count; i++) {
      var a = -Math.PI / 2 + (rand() - 0.5) * Math.PI * 0.92;
      var sp = power * (0.45 + rand() * 0.9);
      list.push({
        t0: 0,
        life: 0.55 + rand() * 0.65,
        x0: x + (rand() - 0.5) * 18,
        y0: y,
        vx: Math.cos(a) * sp,
        vy: Math.sin(a) * sp,
        size: 2.2 + rand() * 4.6,
        stretch: 1.2 + rand() * 1.4
      });
    }
    return list;
  }

  function drawDrops(ctx, cam, drops, age0, alpha, gravity) {
    if (alpha <= 0.001) { return; }
    gravity = gravity || 1800;
    ctx.save();
    for (var i = 0; i < drops.length; i++) {
      var d = drops[i];
      var age = age0 - d.t0;
      if (age < 0 || age > d.life) { continue; }
      var u = age / d.life;
      var x = d.x0 + d.vx * age;
      var y = d.y0 + d.vy * age + 0.5 * gravity * age * age;
      var s = Gax.Geo.worldToStage(cam, x, y);
      var vx = d.vx;
      var vy = d.vy + gravity * age;
      var ang = Math.atan2(vy, vx);
      var r = d.size * cam.zoom;
      ctx.save();
      ctx.translate(s.x, s.y);
      ctx.rotate(ang);
      var g = ctx.createLinearGradient(-r * 2, 0, r * 2, 0);
      g.addColorStop(0, M.rgba("#cfefff", 0));
      g.addColorStop(0.5, M.rgba("#eaf9ff", alpha * (1 - u * 0.6)));
      g.addColorStop(1, M.rgba("#cfefff", 0));
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.ellipse(0, 0, r * d.stretch, Math.max(0.8, r * 0.42), 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
    ctx.restore();
  }

  /* Ripple rings on the water surface. */
  function drawRipples(ctx, cam, ripples, time, opts) {
    opts = opts || {};
    var count = opts.count || 5;
    for (var i = 0; i < ripples.length; i++) {
      var r = ripples[i];
      var age = time - r.t;
      if (age < 0 || age > r.life) { continue; }
      var u = age / r.life;
      var radius = M.lerp(r.r0 || 8, r.r1 || 180, M.ease.outCubic(u));
      var a = (1 - u) * (1 - u) * (r.alpha == null ? 0.75 : r.alpha) * (opts.fade == null ? 1 : opts.fade);
      var s = Gax.Geo.worldToStage(cam, r.x, r.y);
      for (var k = 0; k < count; k++) {
        var rr = radius * (1 + k * 0.34);
        var aa = a * (1 - k * 0.18);
        if (aa <= 0.002) { continue; }
        ctx.save();
        ctx.strokeStyle = M.rgba(r.color || "#eafbff", aa);
        ctx.lineWidth = Math.max(0.8, (2.6 - k * 0.45) * cam.zoom);
        ctx.beginPath();
        ctx.ellipse(s.x, s.y, rr * cam.zoom, rr * cam.zoom * 0.34, 0, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
      }
    }
  }

  Gax.Particles = {
    makeAmbient: makeAmbient,
    drawAmbient: drawAmbient,
    spawnSparkles: spawnSparkles,
    drawSparkles: drawSparkles,
    drawAura: drawAura,
    spawnDrops: spawnDrops,
    drawDrops: drawDrops,
    drawRipples: drawRipples
  };
})(window.Gax = window.Gax || {});
