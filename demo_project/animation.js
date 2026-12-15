/* MotionForge demo animation.
 *
 * Implements the standard MotionForge project API so rendering is
 * frame-accurate: every frame is produced by seeking the GSAP timeline.
 */
(function () {
  "use strict";

  var DURATION = 12;
  var FPS = 60;
  var WIDTH = 1920;
  var HEIGHT = 1080;
  var SCENES = [
    { name: "Ignition", start: 0.0, duration: 3.0, color: "#4f8cff" },
    { name: "Orbit", start: 3.0, duration: 3.0, color: "#a06bff" },
    { name: "Pulse", start: 6.0, duration: 3.0, color: "#2f9e8f" },
    { name: "Lockup", start: 9.0, duration: 3.0, color: "#b4762f" }
  ];

  function qs(sel) { return document.querySelector(sel); }
  function qsa(sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); }

  function showScene(index) {
    qsa(".scene").forEach(function (el, i) {
      el.style.opacity = i === index ? "1" : "0";
      el.style.visibility = i === index ? "visible" : "hidden";
    });
  }

  // ---------------------------------------------------------------
  // Particle field (canvas, driven by the animation clock)
  // ---------------------------------------------------------------
  var particles = [];
  var canvas = qs("#particles");
  var ctx = canvas ? canvas.getContext("2d") : null;

  function initParticles() {
    particles = [];
    var count = 140;
    for (var i = 0; i < count; i++) {
      particles.push({
        x: Math.random() * WIDTH,
        y: Math.random() * HEIGHT,
        r: 0.8 + Math.random() * 2.6,
        speed: 8 + Math.random() * 46,
        drift: (Math.random() - 0.5) * 18,
        alpha: 0.15 + Math.random() * 0.55,
        hue: Math.random() > 0.5 ? 214 : 268
      });
    }
  }

  function drawParticles(t, boost) {
    if (!ctx) { return; }
    ctx.clearRect(0, 0, WIDTH, HEIGHT);
    for (var i = 0; i < particles.length; i++) {
      var p = particles[i];
      var y = (p.y - p.speed * t) % (HEIGHT + 40);
      if (y < -20) { y += HEIGHT + 40; }
      var x = p.x + Math.sin(t * 0.6 + i) * p.drift;
      ctx.beginPath();
      ctx.fillStyle = "hsla(" + p.hue + ", 100%, 78%, " + (p.alpha * boost) + ")";
      ctx.arc(x, y, p.r, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // ---------------------------------------------------------------
  // SCORE: all timing comes from absolute scene time (deterministic)
  // ---------------------------------------------------------------
  function scoreAt(g, t) {
    var scenes = qsa(".scene");
    var s1 = scenes[0], s2 = scenes[1], s3 = scenes[2], s4 = scenes[3];
    var title = qsa(".title .word");
    var subtitle = qs(".subtitle");
    var scan = qs(".scan-line");
    var grid = qs(".grid");
    var rings = qsa(".ring");
    var sats = qsa(".satellite");
    var core = qs(".core");
    var sceneTitle = qsa(".scene-title");
    var bars = qsa(".equalizer i");
    var countValue = qs(".count-value");
    var logoPath = qs(".logo-path");
    var logoM = qs(".logo-m");
    var outroTitle = qs(".outro-title");
    var outroSub = qs(".outro-sub");
    var progress = qs(".progress span");
    var bg = qs("#bg");
    var glow = qs("#bg-glow");
    var flash = qs("#flash");
    var counter = qs(".counter");

    // ---- global background motion -------------------------------------
    bg.style.backgroundPosition = (t * 3.2) + "% " + (t * 2.1) + "%";
    glow.style.opacity = String(0.55 + 0.25 * Math.sin(t * 1.4));
    flash.style.opacity = String(t < 0.35 ? (1 - t / 0.35) * 0.85 : 0);

    // ---- Scene 1 : Ignition (0 - 3) ------------------------------------
    if (t < 3.0) {
      showScene(0);
      var ls = t;
      grid.style.transform = "perspective(900px) rotateX(62deg) translateY(" +
        (18 + Math.max(0, 12 - ls * 4)) + "%)";
      grid.style.opacity = String(Math.min(1, 0.25 + ls * 0.5));

      title.forEach(function (word, i) {
        var d = i * 0.18;
        var p = clamp((ls - 0.15 - d) / 0.9);
        var e = easeOutExpo(p);
        var outP = clamp((ls - 2.45) / 0.5);
        var eo = easeInCubic(outP);
        word.style.opacity = String(Math.min(e, 1 - eo));
        word.style.transform =
          "translate3d(0," + ((1 - e) * 90 - eo * 70) + "px,0) scale(" + (0.82 + e * 0.18 + eo * 0.15) + ")" +
          " rotateX(" + ((1 - e) * -35) + "deg)" +
          " rotateZ(" + ((1 - e) * (i === 0 ? -8 : 8)) + "deg)";
        word.style.filter = "blur(" + ((1 - e) * 14 + eo * 10) + "px)";
        word.style.letterSpacing = (0.06 + (1 - e) * 0.12) + "em";
      });

      var sp = clamp((ls - 0.9) / 0.7);
      subtitle.style.opacity = String(Math.min(easeOutCubic(sp), 1 - clamp((ls - 2.45) / 0.5)));
      subtitle.style.transform = "translateY(" + ((1 - easeOutCubic(sp)) * 22) + "px)";
      subtitle.style.letterSpacing = (0.22 + (1 - easeOutCubic(sp)) * 0.2) + "em";

      var scanP = clamp((ls - 0.25) / 1.1);
      scan.style.opacity = String(clamp((ls - 0.25) / 0.25) * (1 - clamp((ls - 2.4) / 0.4)));
      scan.style.top = (easeInOutCubic(scanP) * 100) + "%";
    }

    // ---- Scene 2 : Orbit (3 - 6) ---------------------------------------
    if (t >= 3.0 && t < 6.0) {
      showScene(1);
      var os = (t - 3.0) / 3.0;             // 0..1 within scene
      var inP = easeOutBack(clamp(os / 0.28));
      var outP2 = clamp((os - 0.84) / 0.16);
      var sys = qs(".orbit-system");
      sys.style.opacity = String(Math.min(1, inP) * (1 - easeInCubic(outP2)));
      sys.style.transform = "scale(" + (0.7 + inP * 0.3) + ") rotate(" + (t - 3) * 6 + "deg)";

      rings.forEach(function (ring, i) {
        var dir = i % 2 === 0 ? 1 : -1;
        ring.style.transform = "rotate(" + dir * (t - 3) * (30 + i * 26) + "deg) scale(" +
          (0.86 + i * 0.07 + 0.14 * inP) + ")";
        ring.style.opacity = String(inP);
        ring.style.borderWidth = (2 + 3 * Math.abs(Math.sin((t - 3) * 2 + i))) + "px";
      });

      sats.forEach(function (sat, i) {
        var radius = 100 + i * 72;
        var angle = (t - 3) * (1.4 + i * 0.55) + i * 2.1;
        sat.style.transform = "translate(" + Math.cos(angle) * radius + "px," +
          Math.sin(angle) * radius + "px) scale(" + (0.8 + 0.4 * Math.abs(Math.cos(angle * 2))) + ")";
        sat.style.opacity = String(inP);
      });

      core.style.transform = "scale(" + (0.8 + 0.25 * Math.sin((t - 3) * 6) + 0.2 * inP) + ")";

      sceneTitle.forEach(function (st) {
        var p = clamp((os - 0.12) / 0.4);
        st.style.opacity = String(easeOutCubic(p) * (1 - clamp((os - 0.86) / 0.14)));
        st.style.transform = "translateY(" + ((1 - easeOutCubic(p)) * 26) + "px)";
      });
    }

    // ---- Scene 3 : Pulse (6 - 9) ---------------------------------------
    if (t >= 6.0 && t < 9.0) {
      showScene(2);
      var ps = (t - 6.0) / 3.0;
      var pIn = easeOutCubic(clamp(ps / 0.2));
      var pOut = clamp((ps - 0.86) / 0.14);
      var fade = pIn * (1 - easeInCubic(pOut));

      bars.forEach(function (bar, i) {
        var wave = Math.sin((t - 6) * (4.2 + i * 0.35) + i * 0.8);
        var wave2 = Math.sin((t - 6) * 2.1 + i * 1.7);
        var h = 60 + Math.abs(wave) * 260 + Math.abs(wave2) * 90;
        h *= pIn;
        bar.style.height = h.toFixed(1) + "px";
        bar.style.opacity = String(fade);
        bar.style.transform = "translateY(" + (Math.abs(wave) * -10) + "px)";
      });

      counter.style.opacity = String(fade);
      counter.style.transform = "scale(" + (0.86 + pIn * 0.14) + ")";
      countValue.textContent = String(Math.round(easeOutCubic(clamp(ps / 0.85)) * 240));

      sceneTitle.forEach(function (st) {
        if (st.closest(".scene-3")) {
          st.style.opacity = String(fade);
          st.style.transform = "translateY(" + ((1 - pIn) * 24) + "px)";
        }
      });
    }

    // ---- Scene 4 : Lockup (9 - 12) -------------------------------------
    if (t >= 9.0) {
      showScene(3);
      var ls4 = (t - 9.0) / 3.0;
      var logoIn = easeOutBack(clamp(ls4 / 0.3));
      var logo = qs(".logo");
      logo.style.opacity = String(clamp(ls4 / 0.15));
      logo.style.transform = "scale(" + (0.6 + logoIn * 0.4) + ") rotate(" + ((1 - logoIn) * -12) + "deg)";

      if (logoPath) {
        var len = logoPath.getTotalLength ? logoPath.getTotalLength() : 800;
        logoPath.style.strokeDasharray = len;
        logoPath.style.strokeDashoffset = String(len * (1 - easeInOutCubic(clamp(ls4 / 0.75))));
      }
      if (logoM) {
        var len2 = logoM.getTotalLength ? logoM.getTotalLength() : 300;
        logoM.style.strokeDasharray = len2;
        logoM.style.strokeDashoffset = String(len2 * (1 - easeInOutCubic(clamp((ls4 - 0.25) / 0.7))));
      }

      var tIn = easeOutCubic(clamp((ls4 - 0.35) / 0.4));
      outroTitle.style.opacity = String(tIn);
      outroTitle.style.letterSpacing = (0.16 + (1 - tIn) * 0.3) + "em";
      var sIn = easeOutCubic(clamp((ls4 - 0.55) / 0.35));
      outroSub.style.opacity = String(sIn);
      outroSub.style.transform = "translateY(" + ((1 - sIn) * 18) + "px)";
      progress.style.width = (easeInOutCubic(clamp((ls4 - 0.4) / 0.6)) * 100).toFixed(2) + "%";
    }

    // ---- particle field ----------------------------------------------
    drawParticles(t, 1);
  }

  // ---------------------------------------------------------------
  // Easing helpers
  // ---------------------------------------------------------------
  function clamp(v) { return Math.max(0, Math.min(1, v)); }
  function easeOutExpo(p) { return p >= 1 ? 1 : 1 - Math.pow(2, -10 * p); }
  function easeOutCubic(p) { return 1 - Math.pow(1 - p, 3); }
  function easeInCubic(p) { return p * p * p; }
  function easeInOutCubic(p) { return p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2; }
  function easeOutBack(p) {
    var c1 = 1.70158, c3 = c1 + 1;
    return 1 + c3 * Math.pow(p - 1, 3) + c1 * Math.pow(p - 1, 2);
  }

  // ---------------------------------------------------------------
  // MotionForge API — exact seeking for deterministic rendering
  // ---------------------------------------------------------------
  var current = 0;

  window.MotionForge = {
    duration: DURATION,
    fps: FPS,
    width: WIDTH,
    height: HEIGHT,
    scenes: SCENES,

    // Move the animation to an exact timestamp (seconds).
    seek: function (timeSeconds) {
      var t = Math.max(0, Math.min(DURATION, Number(timeSeconds) || 0));
      current = t;
      scoreAt(window.gsap, t);
    },

    renderFrame: function (timeSeconds) {
      this.seek(timeSeconds);
    },

    // Interactive playback for the live preview.
    play: function () {
      startPreviewLoop();
    },

    pause: function () {
      previewPlaying = false;
    },

    time: function () {
      return current;
    }
  };

  // ---------------------------------------------------------------
  // Live preview loop (only used outside of rendering).
  // ---------------------------------------------------------------
  var previewPlaying = false;
  var previewStart = 0;
  var previewRaf = 0;

  function startPreviewLoop() {
    if (previewPlaying) { return; }
    previewPlaying = true;
    previewStart = performance.now() - current * 1000;
    var tick = function (now) {
      if (!previewPlaying) { return; }
      var t = ((now - previewStart) / 1000) % DURATION;
      current = t;
      scoreAt(window.gsap, t);
      previewRaf = requestAnimationFrame(tick);
    };
    previewRaf = requestAnimationFrame(tick);
  }

  // ---------------------------------------------------------------
  // Boot
  // ---------------------------------------------------------------
  function boot() {
    initParticles();
    scoreAt(window.gsap, 0);
    startPreviewLoop();
    document.body.setAttribute("data-motionforge-ready", "1");
  }

  if (document.readyState === "complete" || document.readyState === "interactive") {
    boot();
  } else {
    document.addEventListener("DOMContentLoaded", boot);
  }
})();
