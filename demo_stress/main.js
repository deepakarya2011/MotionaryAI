/* MotionForge stress project 30 s / 60 fps / 5 scenes.
   The timeline is driven by window.MotionForge.seek(t) = exact frame rendering. */
(function () {
  "use strict";

  var DUR = 30;
  var SCENES = [
    { name: "Intro flash", start: 0, duration: 6 },
    { name: "CSS FX matrix", start: 6, duration: 6 },
    { name: "GSAP nested", start: 12, duration: 6 },
    { name: "Loops", start: 18, duration: 6 },
    { name: "Outro canvas", start: 24, duration: 6 }
  ];

  var scenes = Array.prototype.slice.call(document.querySelectorAll(".scene"));

  // ---- decorative CSS scene-1 flash is baked at CSS time 0, so give every
  // CSS animation a project-absolute offset before the runtime freezes it.
  var roots = ["--css-clock"];

  // ---- blocks with different durations / delays (CSS, multi-element) ------
  var blocks = document.getElementById("blocks");
  var BLOCK_COUNT = 9;
  for (var i = 0; i < BLOCK_COUNT; i++) {
    var b = document.createElement("div");
    b.className = "block";
    b.style.setProperty("--dur", (2.2 + (i % 3) * 0.8).toFixed(2) + "s");
    b.style.setProperty("--delay", (i * 0.18).toFixed(2) + "s");
    b.style.background = "rgba(255,255,255,.12)";
    blocks.appendChild(b);
  }

  var gsapOk = !!(window.gsap && gsap.timeline && gsap.utils);

  // Scene switching is plain CSS/class based (rendered by the runtime too).
  function showScene(t) {
    var idx = 0;
    for (var s = 0; s < SCENES.length; s++) {
      if (t >= SCENES[s].start) { idx = s; }
    }
    scenes.forEach(function (el, k) { el.classList.toggle("active", k === idx); });
    return idx;
  }

  var main = null;
  var canvasLoop = null;

  function buildGsap() {
    if (!gsapOk) { return null; }
    var tl = gsap.timeline({ paused: true });

    // --- scene 1 (0-6): title in, out --------------------------------
    tl.from(".scene-1 .title", { opacity: 0, scale: 0.8, y: 60, duration: 1.2, ease: "power3.out" }, 0);
    tl.from(".scene-1 .tagline", { opacity: 0, y: 20, duration: 0.8, ease: "power2.out" }, 0.5);
    tl.to(".scene-1 .title-stack", { opacity: 0, y: -40, duration: 0.6, ease: "power2.in" }, 4.9);

    // --- scene 2 (6-12): staggered bars ------------------------------
    tl.set(".scene-2", { opacity: 1 }, 6);
    tl.from(".bar", { scaleY: 0, opacity: 0, duration: 0.55, stagger: 0.06, ease: "power2.out" }, 6.0);
    tl.to(".scene-2", { opacity: 0, duration: 0.6 }, 11.4);

    // --- scene 3 (12-18): nested timelines + stagger -----------------
    var nestA = gsap.timeline();
    nestA.set(".scene-3", { opacity: 1 })
      .from(".cards i", { opacity: 0, y: 50, scale: 0.7, rotate: -8, duration: 0.5, stagger: 0.09, ease: "back.out(1.7)" }, 0)
      .to(".cards i", { borderColor: "rgba(51,225,255,.9)", duration: 0.25, stagger: 0.05 }, 0.6);

    var nestB = gsap.timeline();
    nestB.to(".cmp-a", { x: 0, duration: 0 }, 0)
      .to(".cmp-a", { x: function () { return document.querySelector(".cmp").clientWidth - 18; }, duration: 2.4, ease: "power1.inOut" }, 0)
      .to(".cmp-b", { x: "38vw", duration: 3.2, ease: "sine.inOut" }, 0.2)
      .to(".cmp-c", { x: "35vw", duration: 2.8, ease: "power2.inOut" }, 0.4)
      .to(".cmp-c", { x: "5vw", duration: 1.2, ease: "bounce.out" }, 3.1);

    tl.add(nestA, 12.0);
    tl.add(nestB, 12.6);
    tl.to(".scene-3", { opacity: 0, duration: 0.6 }, 17.4);

    // --- scene 4 (18-24): CSS loops live here; GSAP drifts the labels --
    tl.set(".scene-4", { opacity: 1 }, 18);
    tl.fromTo(".pulse-x b",
      { opacity: 0.25 }, { opacity: 1, duration: 0.6, stagger: 0.12, ease: "power2.out", repeat: 6, yoyo: true }, 18.0);
    tl.to(".scene-4", { opacity: 0, duration: 0.6 }, 23.4);

    // --- scene 5 (24-30): outro --------------------------------------
    tl.set(".scene-5", { opacity: 1 }, 24);
    tl.from(".scene-5 .scene-title", { opacity: 0, letterSpacing: "1em", duration: 1.2, ease: "power3.out" }, 24.0);
    tl.from(".blend-block", { scale: 0, opacity: 0, duration: 1.0, ease: "back.out(2)" }, 24.4);

    // final fade to black for the last 0.8 s
    tl.to(".scene-5", { opacity: 0, duration: 0.8, ease: "power2.in" }, 29.2);
    return tl;
  }

  main = buildGsap();

  // ---- canvas RAF loop (scene 5, and a light field all along) -----------
  function startCanvas() {
    var canvas = document.getElementById("spark");
    if (!canvas) { return; }
    var ctx = canvas.getContext("2d");
    var W = canvas.width, H = canvas.height;
    var parts = [];
    for (var i = 0; i < 140; i++) {
      parts.push({
        x: Math.random() * W,
        y: Math.random() * H,
        r: 1 + Math.random() * 3.2,
        vx: (Math.random() - 0.5) * 0.6,
        vy: -0.3 - Math.random() * 0.9,
        hue: Math.random() > 0.5 ? 190 : 265
      });
    }
    var t0 = null;
    function frame(ts) {
      if (t0 === null) { t0 = ts; }
      var t = (ts - t0) / 1000;
      ctx.clearRect(0, 0, W, H);
      var boost = 0.4 + 0.6 * Math.sin(t * 1.6);
      for (var i = 0; i < parts.length; i++) {
        var p = parts[i];
        var x = p.x + Math.sin(t * 0.9 + i) * 40;
        var y = p.y + (t * 40 * (0.4 + p.r / 4)) % H;
        if (y > H) { y -= H; }
        ctx.beginPath();
        ctx.fillStyle = "hsla(" + p.hue + ",100%,72%," + (0.15 + boost * 0.5) + ")";
        ctx.arc(x, y, p.r, 0, Math.PI * 2);
        ctx.fill();
      }
      canvasLoop = requestAnimationFrame(frame);
    }
    canvasLoop = requestAnimationFrame(frame);
  }

  // ---- public API -------------------------------------------------------
  var api = {
    duration: DUR,
    fps: 60,
    width: 1920,
    height: 1080,
    scenes: SCENES,

    seek: function (t) {
      showScene(t);
      if (main) { main.pause(); main.seek(Math.max(0, t), false); }
      return t;
    },

    play: function () { if (main) { main.play(); } },
    pause: function () { if (main) { main.pause(); } },
    time: function () { return main ? main.time() : 0; }
  };

  window.MotionForge = api;

  // Start the canvas loop only when the page really runs (the runtime replaces
  // requestAnimationFrame with a deterministic clock during capture).
  startCanvas();
  document.documentElement.setAttribute("data-gsap", gsapOk ? "real" : "stub");
})();
