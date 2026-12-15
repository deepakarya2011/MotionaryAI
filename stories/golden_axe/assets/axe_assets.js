/* gax_axe_assets — the three axes, generated from one shared silhouette.

   Iron   : dark grey worn blade, rough edge nicks, wooden handle
   Silver : bright polished steel, white specular sweep, cool rim
   Golden : rich gold, warm rim light, magical sheen + optional glow

   drawAxe() renders an axe centred on its pivot (the grip point); callers place,
   rotate and scale it.  Both hands, the log, the fairy and the flying axe use
   the same geometry, so all three look like the same axe in different metals.
*/
(function (Gax) {
  "use strict";

  var M = Gax.M;
  var S = Gax.Shapes;

  var METALS = {
    iron: {
      id: "iron",
      blade: ["#5c6066", "#3a3e44", "#23262b", "#43474d", "#6b7075"],
      edge: "#a9b0b6",
      rim: "#2a2d31",
      handle: ["#a8763f", "#6d4623", "#4a2e16"],
      shine: 0.16,
      glow: "#9db4c0",
      glowAlpha: 0.0,
      label: "iron"
    },
    silver: {
      id: "silver",
      blade: ["#ffffff", "#dfe9ef", "#9fb3bf", "#f4fbff", "#b9c8d2"],
      edge: "#ffffff",
      rim: "#6c7d88",
      handle: ["#c09462", "#8a6035", "#5b3d1f"],
      shine: 0.55,
      glow: "#dbefff",
      glowAlpha: 0.18,
      label: "silver"
    },
    gold: {
      id: "gold",
      blade: ["#fff5c4", "#ffd75e", "#c99114", "#ffe89a", "#eab52c"],
      edge: "#fffbe6",
      rim: "#8a5f08",
      handle: ["#c8913f", "#8d5b1c", "#5b390f"],
      shine: 0.72,
      glow: "#ffd45e",
      glowAlpha: 0.55,
      label: "golden"
    }
  };

  /* Blade silhouette in local units (pivot at 0,0 = top of the handle, the axe
     hangs below the grip).  Returned as polygon points for the head + beard. */
  function headPath(ctx, w, h) {
    // w = head width, h = head height
    ctx.beginPath();
    ctx.moveTo(-w * 0.10, -h * 0.10);
    ctx.bezierCurveTo(w * 0.10, -h * 0.30, w * 0.52, -h * 0.34, w * 0.62, -h * 0.10);
    ctx.bezierCurveTo(w * 0.78, h * 0.10, w * 0.66, h * 0.42, w * 0.44, h * 0.5);
    ctx.bezierCurveTo(w * 0.22, h * 0.56, w * 0.08, h * 0.36, -w * 0.02, h * 0.16);
    ctx.closePath();
  }

  function drawHandle(ctx, metal, handleLen, handleW) {
    var g = S.metal(ctx, -handleW, 0, handleW, handleLen,
      [[0, metal.handle[0]], [0.28, metal.handle[1]], [0.55, metal.handle[0]], [1, metal.handle[2]]]);
    ctx.fillStyle = g;
    S.roundRect(ctx, -handleW / 2, -handleW * 0.35, handleW, handleLen + handleW * 0.7, handleW * 0.42);
    ctx.fill();
    // wood grain
    ctx.save();
    ctx.globalAlpha = 0.22;
    ctx.strokeStyle = "#3a2410";
    ctx.lineWidth = Math.max(0.6, handleW * 0.06);
    for (var i = 0; i < 3; i++) {
      ctx.beginPath();
      var gx = -handleW * 0.28 + i * handleW * 0.24;
      ctx.moveTo(gx, handleW * 0.6);
      ctx.bezierCurveTo(gx + handleW * 0.16, handleLen * 0.35, gx - handleW * 0.14,
        handleLen * 0.72, gx + handleW * 0.06, handleLen);
      ctx.stroke();
    }
    ctx.restore();
    // grip wrap near the top
    ctx.fillStyle = M.rgba("#2c1a0c", 0.35);
    S.roundRect(ctx, -handleW * 0.56, handleW * 0.35, handleW * 1.12, handleW * 0.5, handleW * 0.2);
    ctx.fill();
  }

  function drawBlade(ctx, metal, w, h, shineOffset) {
    // socket / collar
    ctx.save();
    ctx.translate(-w * 0.04, h * 0.12);
    ctx.fillStyle = S.metal(ctx, -w * 0.2, -h * 0.2, w * 0.2, h * 0.25,
      [[0, metal.blade[4]], [0.5, metal.blade[1]], [1, metal.blade[2]]]);
    S.roundRect(ctx, -w * 0.16, -h * 0.22, w * 0.32, h * 0.46, w * 0.08);
    ctx.fill();
    ctx.strokeStyle = metal.rim;
    ctx.lineWidth = Math.max(1, w * 0.02);
    ctx.stroke();
    ctx.restore();

    // head
    headPath(ctx, w, h);
    var g = S.metal(ctx, -w * 0.3, -h * 0.4, w * 0.7, h * 0.6, [
      [0, metal.blade[0]], [0.22, metal.blade[1]], [0.5, metal.blade[2]],
      [0.74, metal.blade[3]], [1, metal.blade[4]]
    ]);
    ctx.fillStyle = g;
    ctx.fill();
    ctx.strokeStyle = metal.rim;
    ctx.lineWidth = Math.max(1.1, w * 0.026);
    ctx.stroke();

    // polished specular sweep (moves slightly with the shine phase)
    ctx.save();
    ctx.globalAlpha = 0.35 + metal.shine * 0.55;
    headPath(ctx, w, h);
    ctx.clip();
    var sw = ctx.createLinearGradient(-w * 0.1 + shineOffset * w, h * 0.5,
      w * 0.5 + shineOffset * w, -h * 0.4);
    sw.addColorStop(0, M.rgba("#ffffff", 0));
    sw.addColorStop(0.45, M.rgba("#ffffff", 0.75));
    sw.addColorStop(0.55, M.rgba("#ffffff", 0.25));
    sw.addColorStop(1, M.rgba("#ffffff", 0));
    ctx.fillStyle = sw;
    ctx.fillRect(-w, -h, w * 2, h * 2);
    ctx.restore();

    // cutting edge highlight
    ctx.save();
    headPath(ctx, w, h);
    ctx.clip();
    ctx.strokeStyle = M.rgba(metal.edge, 0.95);
    ctx.lineWidth = Math.max(2, w * 0.055);
    ctx.beginPath();
    ctx.moveTo(w * 0.6, -h * 0.06);
    ctx.bezierCurveTo(w * 0.78, h * 0.12, w * 0.66, h * 0.42, w * 0.44, h * 0.5);
    ctx.stroke();
    ctx.restore();

    if (metal.id === "iron") {
      // worn nicks and scratches
      ctx.save();
      ctx.globalAlpha = 0.5;
      ctx.strokeStyle = "#181b1f";
      ctx.lineWidth = Math.max(1, w * 0.018);
      ctx.beginPath();
      ctx.moveTo(w * 0.58, h * 0.06);
      ctx.lineTo(w * 0.66, h * 0.12);
      ctx.moveTo(w * 0.52, h * 0.3);
      ctx.lineTo(w * 0.61, h * 0.34);
      ctx.moveTo(w * 0.2, -h * 0.1);
      ctx.lineTo(w * 0.34, -h * 0.02);
      ctx.stroke();
      ctx.restore();
    } else {
      // rivet on the polished blades
      ctx.save();
      ctx.fillStyle = M.rgba(metal.id === "gold" ? "#fff3b0" : "#ffffff", 0.9);
      ctx.beginPath();
      ctx.arc(w * 0.14, h * 0.12, Math.max(1.2, w * 0.03), 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
  }

  /**
   * Draw an axe at the current transform origin.
   * opts.metal     : "iron" | "silver" | "gold"
   * opts.scale     : pixel scale (1 = authored units)
   * opts.shine     : 0..1 specular phase (animated sweep)
   * opts.glow      : 0..1 magical glow multiplier (gold only by default)
   */
  function drawAxe(ctx, opts) {
    opts = opts || {};
    var metal = METALS[opts.metal] || METALS.iron;
    var scale = opts.scale == null ? Gax.Geo.C.axeScale : opts.scale;
    var handleLen = 150 * scale;
    var handleW = 21 * scale;
    var headW = 104 * scale;
    var headH = 78 * scale;
    var glowAmt = (opts.glow == null ? metal.glowAlpha : opts.glow) || 0;

    if (glowAmt > 0.001) {
      ctx.save();
      ctx.globalCompositeOperation = "lighter";
      S.glow(ctx, headW * 0.28, -headH * 0.05, headW * (1.25 + 0.12 * Math.sin((opts.shine || 0) * 6.283)),
        metal.glow, 0.5 * glowAmt);
      ctx.restore();
    }

    drawHandle(ctx, metal, handleLen, handleW);
    drawBlade(ctx, metal, headW, headH, (opts.shine == null ? 0 : opts.shine) * 0.28 - 0.14);

    if (glowAmt > 0.001) {
      ctx.save();
      ctx.globalCompositeOperation = "lighter";
      S.flare(ctx, headW * 0.42, headH * 0.16, headW * 0.34, "#fff6d8", 0.35 * glowAmt, 0.5);
      ctx.restore();
    }
    return { headW: headW, headH: headH, handleLen: handleLen };
  }

  /* A tiny axe icon (for the fairy's hand when arms are busy) is the same draw. */
  function measure(scale) {
    var s = scale == null ? Gax.Geo.C.axeScale : scale;
    return {
      handleLen: 150 * s,
      handleW: 21 * s,
      headW: 104 * s,
      headH: 78 * s,
      // bounds relative to the pivot (top of the handle)
      bounds: { x: -21 * s, y: -78 * s * 0.4, w: 104 * s * 0.8, h: 150 * s + 78 * s * 0.6 }
    };
  }

  Gax.Axes = {
    METALS: METALS,
    drawAxe: drawAxe,
    measure: measure
  };
})(window.Gax = window.Gax || {});
