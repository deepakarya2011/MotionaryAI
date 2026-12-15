/* MotionForge runtime — injected into every preview and render page.
 *
 * Provides deterministic timeline control for arbitrary HTML/CSS/JS motion
 * projects. A page may implement the MotionForge API itself:
 *
 *   window.MotionForge = {
 *       duration: 12, fps: 60, width: 1920, height: 1080,
 *       seek(t) {...}, renderFrame(t) {...}, pause() {...}, play() {...}
 *   }
 *
 * Otherwise this runtime installs a time-driven controller that can:
 *   - virtualize Date.now / performance.now / rAF timestamps / timers
 *   - seek GSAP global timelines (gsap.globalTimeline)
 *   - bake CSS / WebAnimations animations to absolute time (WAAPI)
 *   - pause + seek <video>/<audio> elements frame-accurately
 *   - anchor canvas / WebGL draw loops (incl. subclassed rAF) to the clock
 *   - replay recorded requestAnimationFrame loops frame by frame
 *
 * Modes:
 *   api        - page implements MotionForge.seek / renderFrame
 *   dom        - CSS + GSAP + media timelines are seekable directly
 *   raf-replay - custom JS loops: deterministic replay (approximate mode)
 *
 * Playback (live preview) is delegated to the page itself:
 *   live()     -> hand control back to the native browser loop
 */
(function () {
  if (window.__mfRuntimeLoaded) {
    return;
  }
  window.__mfRuntimeLoaded = true;

  var realPerfNow = performance.now.bind(performance);
  var RealDate = Date;
  var realRAF = window.requestAnimationFrame.bind(window);
  var realSetTimeout = window.setTimeout.bind(window);
  var realSetInterval = window.setInterval.bind(window);
  // First moment the page was alive.  CSS animations start from document time 0
  // (navigation), which is *before* this script runs; recording it lets the
  // renderer map a project timestamp to the CSS timeline exactly.
  var navStart = realPerfNow();

  var state = {
    virtual: false,
    externalClock: false,   // Qt clock drives every drawn frame (preview playback)
    timeMs: 0,
    seq: 0,
    tasks: [],
    recorded: [],          // [{t, cbs}] timestamps of observed rAF ticks
    pendingCbs: [],
    cssAnims: [],
    cssWant: 0,            // project ms the owned CSS animations must show
    cssOrigin: 0,          // project ms at document time 0 (set by prepare)
    clockOrigin: 0,        // document ms that correspond to project t=0 (clock mode)
    clockMode: false,      // native-clock clamp (see syncClock)
    nativeMods: { css: true, gsap: true, media: true, api: true },
    span: { min: 0, max: 0, source: 'none' },
    durationHintMs: null,
    stageSelector: null,
    prepared: false,
    liveTicks: 0,
    liveGeneration: 0,
    liveQuiet: false,
    externalClock: false,
    liveSeekTarget: null,
    stopSelfDriven: false,
    previewScale: 1,
    lastRequestedMs: null,
    lastRafTs: null,
    lastRafCallbackMs: 0,
    lastRafGapMs: 0,
    rafSamples: 0,
    rafTotalCallbackMs: 0,
    rafMaxCallbackMs: 0,
    rafTotalGapMs: 0,
    rafMaxGapMs: 0,
    captureStart: 0,
    liveGeneration: 0,
    observing: true,       // RAF observation active (used by startObservation/observeTick)
  };

  // ------------------------------------------------------------------
  // Virtual clock
  // ------------------------------------------------------------------
  function vnow() {
    return state.virtual ? state.timeMs : realPerfNow();
  }

  function DateShim() {
    if (!(this instanceof DateShim)) {
      return new RealDate(vnow()).toString();
    }
    if (arguments.length === 0) { return new RealDate(vnow()); }
    var args = Array.prototype.slice.call(arguments);
    if (args.length === 1) { return new RealDate(args[0]); }
    return new (Function.prototype.bind.apply(RealDate, [null].concat(args)))();
  }
  DateShim.prototype = RealDate.prototype;
  DateShim.now = function () { return vnow(); };
  DateShim.parse = RealDate.parse;
  DateShim.UTC = RealDate.UTC;
  try { window.Date = DateShim; } catch (e) { }

  try {
    Object.defineProperty(performance, 'now', {
      configurable: true,
      writable: true,
      value: function () { return vnow(); }
    });
  } catch (e) { }

  function runTimers() {
    var guard = 0;
    while (state.tasks.length && guard++ < 5000) {
      state.tasks.sort(function (a, b) { return a.at - b.at || a.seq - b.seq; });
      var t = state.tasks[0];
      if (t.at > state.timeMs) { break; }
      state.tasks.shift();
      if (t.interval) {
        t.at += t.interval;
        state.tasks.push(t);
      }
      try { t.fn.apply(window, t.args); } catch (err) { console.error('[MotionForge] timer error', err); }
    }
  }

  var lastFrameTs = null;

  window.requestAnimationFrame = function (cb) {
    // External clock (preview playback): the Qt clock already drew the frame with
    // go().  Project loops must not queue callbacks forever, but while a preview
    // frame is being produced one real frame is granted so the caller observes
    // a painted result and its cadence stays real.
    if (state.externalClock) {
      if (!state.externalFrameWaiting) { return ++state.seq; }
      return realRAF(function (ts) {
        var started = realPerfNow();
        window.__mfFrame = window.__mfFrame || { serial: 0 };
        window.__mfFrame.serial += 1;
        try {
          return cb(ts);
        } finally {
          state.lastRafCallbackMs = realPerfNow() - started;
        }
      });
    }
    if (state.virtual) {
      if (state.clockMode) {
        // Native-clock mode: page loops (canvas, GSAP tickers) run for real, but
        // never with a timestamp older than the last presented frame, so a
        // forward-only animation can never be rewound by our own seeks.
        var floor = lastFrameTs;
        return realRAF(function (ts) {
          var use = floor == null ? ts : Math.max(ts, floor);
          return cb(use);
        });
      }
      state.pendingCbs.push(cb);
      return ++state.seq;
    }
    // Count live frames and measure JS callback cost.  This brackets project
    // render work (for example a canvas redraw), not Chromium's later GPU commit.
    return realRAF(function (ts) {
      state.liveTicks++;
      var started = realPerfNow();
      var gap = state.lastRafTs == null ? 0 : ts - state.lastRafTs;
      try {
        return cb(ts);
      } finally {
        var elapsed = realPerfNow() - started;
        state.lastRafTs = ts;
        window.__mfFrame = window.__mfFrame || { serial: 0 };
        window.__mfFrame.serial += 1;
        state.pageFrameSerial = (state.pageFrameSerial || 0) + 1;
        state.pageFrameTimeMs = ts;
        state.pageFrameVisualTimeMs = window.__mfVisualTimeMs == null ? null : Number(window.__mfVisualTimeMs);
        state.lastRafCallbackMs = elapsed;
        state.lastRafGapMs = gap;
        state.rafSamples++;
        state.rafTotalCallbackMs += elapsed;
        state.rafMaxCallbackMs = Math.max(state.rafMaxCallbackMs, elapsed);
        if (gap > 0) {
          state.rafTotalGapMs += gap;
          state.rafMaxGapMs = Math.max(state.rafMaxGapMs, gap);
        }
      }
    });
  };

  // When the page exposes its own MotionForge.seek API, its animation frames are
  // ignored: the app drives every frame through seek().
  function stopPageSelfAnimation() {
    state.liveGeneration += 1;
    var generation = state.liveGeneration;
    state.stopSelfDriven = true;
    // A page with its own animation loop can no longer drive the frame state,
    // but it would keep re-setting the clock while the renderer holds its own
    // animation frame loop open (that is what page.screenshot() uses to decide
    // a frame is "stable"): every screenshot then waits the full stability
    // timeout.  So only the renderer's loop may keep advancing time-based
    // animations from here on (CSS/Web-Animations keep running, they are
    // pinned per frame).
    if (!state.clockMode) {
      try {
        if (window.gsap) {
          // The ticker stops (sleep) in both modes: GSAP time is then driven only
          // by the renderer.  Without this GSAP re-applies its own (later) playhead
          // between seek() and the screenshot, and animated elements drift back.
          var ticker = gsap.ticker;
          if (ticker) {
            if (typeof ticker.lagSmoothing === 'function') { ticker.lagSmoothing(0); }
            if (typeof ticker.sleep === 'function') { ticker.sleep(); }
          }
          if (!state.clockMode && gsap.globalTimeline && typeof gsap.globalTimeline.pause === 'function') {
            gsap.globalTimeline.pause();
          }
        }
      } catch (e) { }
    }
    state.cssAnims.forEach(function (a) { try { a.pause(); } catch (e) { } });
    realRAF(function tick() {
      if (generation !== state.liveGeneration) { return; }
      realRAF(tick);
    });
  }
  window.cancelAnimationFrame = function (id) {
    if (state.virtual && !state.clockMode) { state.pendingCbs = []; }
  };
  window.setTimeout = function (cb, ms) {
    if (typeof cb !== 'function') { return realSetTimeout(cb, ms); }
    if (!state.virtual) { return realSetTimeout.apply(window, arguments); }
    var args = Array.prototype.slice.call(arguments, 2);
    var t = { at: state.timeMs + Math.max(0, ms || 0), fn: cb, args: args, interval: 0, seq: ++state.seq };
    state.tasks.push(t);
    return t.seq;
  };
  window.setInterval = function (cb, ms) {
    if (typeof cb !== 'function') { return realSetInterval(cb, ms); }
    if (!state.virtual) { return realSetInterval.apply(window, arguments); }
    var args = Array.prototype.slice.call(arguments, 2);
    var t = { at: state.timeMs + Math.max(1, ms || 1), fn: cb, args: args, interval: Math.max(1, ms || 1), seq: ++state.seq };
    state.tasks.push(t);
    return t.seq;
  };
  window.clearTimeout = function (id) {
    state.tasks = state.tasks.filter(function (t) { return t.seq !== id; });
  };
  window.clearInterval = window.clearTimeout;

  // ------------------------------------------------------------------
  // Page API detection
  // ------------------------------------------------------------------
  function pageApi() {
    if (window.__mfHideAPI || state.nativeMods.api === false) { return null; }
    if (window.__mfExplicitApi) { return window.MotionForge || null; }
    var mf = window.MotionForge;
    if (mf && typeof mf === 'object' && (typeof mf.seek === 'function' || typeof mf.renderFrame === 'function')) {
      return mf;
    }
    return null;
  }

  // ------------------------------------------------------------------
  // CSS / Web Animations
  // ------------------------------------------------------------------
  function allAnims() {
    try { return document.getAnimations ? document.getAnimations() : []; } catch (e) { return []; }
  }

  function freezeAnimations() {
    var frozen = 0;
    allAnims().forEach(function (a) {
      if (a.__mfOwned) { return; }
      try {
        var timeline = a.timeline;
        if (timeline && timeline !== document.timeline) { return; }
        var ct = a.effect && a.effect.getComputedTiming ? a.effect.getComputedTiming() : null;
        if (!ct) { return; }
        var nativeStart = a.startTime == null ? 0 : Number(a.startTime);
        // Keep the animation's native document-time origin, the renderer owns the
        // project <-> document time mapping (state.cssOrigin).
        a.__mfStart = nativeStart;
        // Infinite (looping) animations cannot be rewound, but they can be
        // clamped per timestamp, which is exactly what a time-driven capture
        // needs.  Record their active duration for clamping.
        a.__mfEnd = isFinite(ct.endTime) ? Number(ct.endTime) : null;
        a.__mfOwned = true;
        state.cssAnims.push(a);
        if (a.setPending) { a.setPending(false); }
        a.pause();
        frozen++;
      } catch (e) { }
    });
    return frozen;
  }

  function seekCss(tMs) {
    cssSeekGen++;
    // The project timestamp each owned animation must show *next*.
    state.cssWant = tMs;
    for (var i = 0; i < state.cssAnims.length; i++) {
      var a = state.cssAnims[i];
      try {
        if (a.startTime == null) { a.startTime = 0; }
        var local = Math.max(0, tMs + state.cssOrigin - a.__mfStart);
        if (a.__mfEnd != null && a.__mfEnd > 0) {
          local = local % a.__mfEnd;
        }
        a.currentTime = local;
        // A paused animation may present one more tick after the seek; pin it
        // again on the next frame so the captured pixels match the timestamp.
        a.__mfTarget = local;
      } catch (e) { }
    }
    scheduleCssPin();
  }

  var cssPinPending = false;
  // Monotonic seek counter: a pin callback queued by an older seek must never
  // overwrite the timestamp of a newer one.
  var cssSeekGen = 0;

  function pinCssNow() {
    for (var i = 0; i < state.cssAnims.length; i++) {
      var a = state.cssAnims[i];
      try {
        a.pause();
        if (a.__mfTarget == null) { continue; }
        // Derive the target from the project clock on every pin, so a seek made
        // after the pin was scheduled (on another animation, or by the page
        // itself) can never resurrect an older timestamp.
        var want = state.cssWant != null ? state.cssWant : null;
        if (want != null) {
          var local = Math.max(0, want + state.cssOrigin - a.__mfStart);
          if (a.__mfEnd != null && a.__mfEnd > 0) { local = local % a.__mfEnd; }
          a.__mfTarget = local;
        }
        // Always re-assign: a re-assignment re-parses the keyframes, so the
        // new presentation is flushed even if the compositor never ticks.
        a.currentTime = a.__mfTarget;
        if (a.effect && a.effect.target && a.effect.target.style) {
          // Custom property, so pages that use it can hook the presented time.
          a.effect.target.style.setProperty('--__mf_tick', String(a.__mfTarget));
        }
      } catch (e) { }
    }
  }

  function scheduleCssPin() {
    if (!state.cssAnims.length) { return; }
    var gen = cssSeekGen;
    // Pinned synchronously as well, so the current frame is correct even when
    // the compositor never runs another animation frame (headless capture).
    pinCssNow();
    if (cssPinPending) { return; }
    cssPinPending = true;
    realRAF(function () {
      cssPinPending = false;
      if (gen !== cssSeekGen) { return; }
      pinCssNow();
    });
  }

  function releaseAnimations() {
    state.cssAnims.forEach(function (a) {
      try {
        a.play();
        a.__mfOwned = false;
      } catch (e) { }
    });
    state.cssAnims = [];
  }

  function measureCssSpan(extraMax) {
    var min = Infinity;
    var max = extraMax || 0;
    var found = false;
    state.cssAnims.forEach(function (a) {
      found = true;
      min = Math.min(min, a.__mfStart);
      if (a.__mfEnd != null && a.__mfEnd > 0) {
        max = Math.max(max, a.__mfStart + a.__mfEnd);
      }
    });
    return found ? { min: isFinite(min) ? min : 0, max: max, source: 'css' } : null;
  }

  // ------------------------------------------------------------------
  // GSAP
  // ------------------------------------------------------------------
  function gsapTl() {
    if (state.nativeMods.gsap === false) { return null; }
    return window.gsap && window.gsap.globalTimeline ? window.gsap.globalTimeline : null;
  }

  // Nested timelines are NOT covered by globalTimeline.seek(): GSAP only drives
  // the root timelines, so children must be seeked explicitly.  Seeking a child
  // stops at its own end instead of continuing into pre/post/onComplete, which
  // keeps the result a pure function of the timestamp.
  function gsapSeekAll(tSeconds, pause) {
    var g = gsapTl();
    if (!g) { return 0; }
    var count = 0;
    try {
      if (pause) { g.pause(); }
      var children = typeof g.getChildren === 'function' ? g.getChildren(false, true, true) : [];
      for (var i = 0; i < children.length; i++) {
        var c = children[i];
        if (!c || c === g || typeof c.seek !== 'function') { continue; }
        try {
          if (pause) { c.pause(); }
          c.seek(tSeconds, false);
          count++;
        } catch (e) { }
      }
      g.seek(tSeconds, false);
      count++;
    } catch (e) { }
    return count;
  }

  function seekGsap(tSeconds, pause) {
    // Never seek the global timeline to a time *before* everything: GSAP empties
    // a timeline that is rewound past its start (it stays empty afterwards).
    var g = gsapTl();
    if (g) {
      try {
        if (tSeconds <= 0) { if (pause) { g.pause(); } return true; }
      } catch (e) { }
    }
    return gsapSeekAll(tSeconds, pause) > 0;
  }

  function measureGsapSpan() {
    var g = gsapTl();
    if (!g) { return null; }
    try {
      var dur = Number(g.duration());
      if (!isFinite(dur) || dur <= 0) { return null; }
      return { min: 0, max: dur * 1000, source: 'gsap' };
    } catch (e) {
      return null;
    }
  }

  // ------------------------------------------------------------------
  // Media
  // ------------------------------------------------------------------
  function mediaElements() {
    return document.querySelectorAll('video,audio');
  }

  function seekMedia(tSeconds, pauseAll) {
    var els = mediaElements();
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      try {
        if (pauseAll) { el.pause(); }
        var d = el.duration;
        if (!isFinite(d) || d <= 0) { continue; }
        var target = el.loop ? tSeconds % d : Math.min(tSeconds, Math.max(0, d - 0.02));
        if (Math.abs((el.currentTime || 0) - target) > 0.0015) { el.currentTime = target; }
      } catch (e) { }
    }
  }

  function measureMediaSpan() {
    var max = 0;
    var els = mediaElements();
    for (var i = 0; i < els.length; i++) {
      var d = els[i].duration;
      if (isFinite(d) && d > 0) { max = Math.max(max, d * 1000); }
    }
    return max > 0 ? { min: 0, max: max, source: 'video' } : null;
  }

  function waitMediaReady(timeoutMs) {
    var els = Array.prototype.slice.call(mediaElements());
    if (!els.length) { return Promise.resolve(true); }
    var waits = els.map(function (el) {
      return new Promise(function (resolve) {
        try {
          if (isFinite(el.duration) && el.duration > 0) { resolve(true); return; }
          var done = false;
          var finish = function () { if (!done) { done = true; resolve(true); } };
          el.addEventListener('loadedmetadata', finish, { once: true });
          el.addEventListener('error', finish, { once: true });
          window.__mfNativeSetTimeout(finish, timeoutMs || 8000);
        } catch (e) { resolve(true); }
      });
    });
    return Promise.all(waits).then(function () { return true; });
  }
  // keep a reference to the native timer for internal waits
  window.__mfNativeSetTimeout = realSetTimeout;
  window.__mfNativeRaf = realRAF;
  window.__mfNativeNow = realPerfNow;

  // ------------------------------------------------------------------
  // rAF observation (used to measure the loop cadence / active span)
  // ------------------------------------------------------------------
  function observeTick(ts) {
    if (state.virtual || !state.observing) { return; }
    var t = ts - state.captureStart;
    if (t >= 0) {
      state.recorded.push(t);
      if (state.recorded.length > 2000) { state.recorded.shift(); }
    }
    realRAF(observeTick);
  }

  function startObservation() {
    state.recorded = [];
    state.captureStart = realPerfNow();
    realRAF(observeTick);
  }

  function rafGrowth() {
    var rec = state.recorded;
    if (rec.length < 4) { return null; }
    var first = rec[0];
    var last = rec[rec.length - 1];
    var span = last - first;
    if (span < 50) { return null; }
    return { min: first, max: last, source: 'raf', fps: Math.round((rec.length - 1) / (span / 1000)) };
  }

  // ------------------------------------------------------------------
  // Core operations
  // ------------------------------------------------------------------
  function chooseSpan(measured) {
    var hint = state.durationHintMs;
    if (hint && hint > 0) {
      return {
        min: measured ? measured.min : 0,
        max: hint,
        source: (measured ? measured.source + '+' : '') + 'hint',
        fps: measured ? measured.fps : undefined
      };
    }
    return measured || { min: 0, max: 0, source: 'none' };
  }

  function seekAll(tMs, pauseMedia) {
    if (!state.clockMode) { lastFrameTs = null; }
    seekGsap(tMs / 1000, pauseMedia !== false);
    if (state.nativeMods.css !== false) { seekCss(tMs); }
    if (pauseMedia !== false && state.nativeMods.media !== false) { seekMedia(tMs / 1000, true); }
  }

  // Native-clock mode: drive GSAP toward the frame timestamp instead of jumping
  // to it.  Global and nested timelines are played to the exact position, so
  // forward-only page logic runs in project order; running past the target is
  // rewound by the next frame's own advanced clamp (rAF timestamps never go
  // back, see requestAnimationFrame).
  // Native-clock mode: play the GSAP timelines forward to the frame timestamp.
  // Global and nested timelines move together, so the state after a frame is a
  // function of the *last future* timestamp reached: seeking backwards is
  // handled by the renderer itself (see render_frames: media seek rewinds and
  // repeated passes), mirroring the documented RAF-replay limitation.
  function syncClock(tMs) {
    lastFrameTs = state.clockOrigin + tMs;
    state.timeMs = Math.max(0, tMs);
    var g = gsapTl();
    if (!g) { return false; }
    var target = state.timeMs / 1000;
    var lists = [g];
    try {
      var kids = g.getChildren(false, true, true) || [];
      for (var i = 0; i < kids.length; i++) {
        if (kids[i] && kids[i] !== g && typeof kids[i].seek === 'function') { lists.push(kids[i]); }
      }
    } catch (e) { }
    for (var j = 0; j < lists.length; j++) {
      try { lists[j].seek(target, false); lists[j].pause(); } catch (e2) { }
    }
    return true;
  }
  function measure() {
    var css = state.nativeMods.css !== false ? measureCssSpan() : null;
    var gsap = measureGsapSpan();
    var media = state.nativeMods.media !== false ? measureMediaSpan() : null;
    var raf = rafGrowth();
    var best = null;
    [css, gsap, media].forEach(function (s) {
      if (s && (!best || s.max > best.max)) { best = s; }
    });
    if (best && raf) {
      var merged = { min: Math.min(best.min, raf.min), max: Math.max(best.max, raf.max), source: best.source, fps: raf.fps };
      return merged;
    }
    if (best) { return { min: best.min, max: best.max, source: best.source, fps: raf ? raf.fps : undefined }; }
    return raf;
  }

  function replayFrame(targetMs) {
    state.virtual = true;
    state.timeMs = Math.max(0, targetMs);
    runTimers();
    var cbs = state.pendingCbs;
    state.pendingCbs = [];
    for (var i = 0; i < cbs.length; i++) {
      try { cbs[i](state.timeMs); } catch (e) { }
    }
    return 'raf';
  }

  // ------------------------------------------------------------------
  // Frame element detection (lets the renderer clip screenshots to the canvas)
  // ------------------------------------------------------------------
  function findFrameElement() {
    var el = state.stageSelector ? document.querySelector(state.stageSelector) : null;
    el = el || document.getElementById('stage') || document.getElementById('canvas') ||
      document.getElementById('app') || document.getElementById('root');
    if (!el) {
      var best = null;
      var vw = window.innerWidth;
      var vh = window.innerHeight;
      var all = document.body ? document.body.children : [];
      for (var i = 0; i < all.length; i++) {
        var node = all[i];
        var r = node.getBoundingClientRect();
        if (r.width > vw * 0.6 && r.height > vh * 0.6) {
          if (!best || r.width * r.height > best.w * best.h) {
            best = { el: node, w: r.width, h: r.height };
          }
        }
      }
      el = best ? best.el : null;
    }
    if (!el) { return null; }
    var rect = el.getBoundingClientRect();
    var doc = document.documentElement;
    return {
      x: Math.max(0, Math.round(rect.left + window.scrollX)),
      y: Math.max(0, Math.round(rect.top + window.scrollY)),
      width: Math.round(rect.width),
      height: Math.round(rect.height),
      tag: el.tagName + (el.id ? '#' + el.id : '')
    };
  }

  function prepareTarget() {
    return { kind: 'page', el: findFrameElement() };
  }

  // Kicks the compositor so the pixels match the current DOM state.  The wait
  // itself is done with a real timer, so this resolves even when no animation
  // frames are being produced.
  function requestPaint() {
    try {
      if (document.body) { document.body.getBoundingClientRect(); }
    } catch (e) { }
  }

  var api = {
    version: '1.1',
    mode: 'fallback',

    // Diagnostic clock unaffected by the virtual project clock exposed as
    // performance.now() during deterministic preview playback.
    realNow: function () { return realPerfNow(); },

    // Probe without changing the live playback state.
    probe: function () {
      var mf = window.MotionForge || {};
      var res = { api: !!pageApi(), durationHint: null, fpsHint: null, widthHint: null, heightHint: null, videos: [], raf: rafGrowth() };
      try {
        if (typeof mf.duration === 'number') { res.durationHint = mf.duration; }
        if (typeof mf.fps === 'number') { res.fpsHint = mf.fps; }
        if (typeof mf.width === 'number') { res.widthHint = mf.width; }
        if (typeof mf.height === 'number') { res.heightHint = mf.height; }
      } catch (e) { }
      var els = mediaElements();
      for (var i = 0; i < els.length; i++) {
        if (isFinite(els[i].duration)) { res.videos.push(els[i].duration); }
      }
      return res;
    },

    // Deterministic mode: freeze every time-driven animation subsystem.
    prepare: function (opts) {
      opts = opts || {};
      state.durationHintMs = opts.durationMs || null;
      // Restart RAF observation for capture mode: it was stopped by live().
      state.observing = true;
      startObservation();
      // Project t=0 compared to the CSS timeline: animations started with the
      // document, i.e. state.cssOrigin ms before the first project frame.
      state.cssOrigin = Math.max(0, realPerfNow() - navStart);
      var measuredBefore = measure();
      var frozen = state.nativeMods.css !== false ? freezeAnimations() : 0;
      var measured = measure();
      if (measuredBefore && measured && measuredBefore.max > measured.max) {
        measured.max = measuredBefore.max;
        measured.source = measuredBefore.source;
      }
      state.span = chooseSpan(measured);
      state.virtual = true;
      state.pendingCbs = [];
      state.tasks = [];
      state.timeMs = 0;
      state.prepared = true;
      // Never rewind a GSAP page to t=0 with seek": GSAP empties timelines that
      // have not started yet when they are searched.  The clock mode starts the
      // frame clock at "now"; the DOM mode is pinned at 0 by seekCss/media.
      if (state.clockMode) {
        try { if (gsapTl()) { gsapTl().pause(); } } catch (eG) { }
        seekCss(0);
        if (state.nativeMods.media !== false) { seekMedia(0, true); }
        syncClock(0);
      } else {
        seekAll(0, true);
      }
      if (pageApi()) {
        try { if (typeof pageApi().pause === 'function') { pageApi().pause(); } } catch (e) { }
        stopPageSelfAnimation();
      } else if (state.clockMode) {
        syncClock(0);
      }
      return waitMediaReady(opts.mediaTimeoutMs).then(function () {
        if (pageApi()) { api.mode = 'api'; }
        else if (state.span.source.indexOf('css') >= 0 || state.span.source.indexOf('gsap') >= 0 || state.span.source.indexOf('video') >= 0) {
          api.mode = 'dom';
        } else {
          api.mode = 'raf-replay';
        }
        if (state.clockMode) { syncClock(0); } else { seekAll(0, true); }
        return { frozen: frozen, span: state.span, mode: api.mode };
      });
    },

    // One synchronized logic + paint step for external-clock preview playback.
    // Returns immediately; the caller waits for paint() to confirm the frame.
    present: function (tMs) {
      tMs = Math.max(0, Number(tMs) || 0);
      state.externalClock = true;
      state.virtual = true;
      state.timeMs = tMs;

      var timing = { startPerfMs: realPerfNow(), pauseMs: 0, apiSeekMs: 0,
        cssSeekMs: 0, mediaSeekMs: 0, fallbackSeekMs: 0, projectCanvasMs: null };
      var error = null;
      var p = pageApi();
      try {
        if (p) {
          var started = realPerfNow();
          if (typeof p.pause === 'function') { p.pause(); }
          timing.pauseMs = realPerfNow() - started;
          started = realPerfNow();
          if (typeof p.seek === 'function') { p.seek(tMs / 1000); }
          else if (typeof p.renderFrame === 'function') { p.renderFrame(tMs / 1000); }
          timing.apiSeekMs = realPerfNow() - started;
          if (typeof window.__mfLastRenderCostMs === 'number') {
            timing.projectCanvasMs = window.__mfLastRenderCostMs;
          }
          started = realPerfNow();
          seekCss(tMs);
          timing.cssSeekMs = realPerfNow() - started;
          if (state.nativeMods.media !== false) {
            started = realPerfNow();
            seekMedia(tMs / 1000, true);
            timing.mediaSeekMs = realPerfNow() - started;
          }
        } else {
          var fallbackStart = realPerfNow();
          seekAll(tMs, true);
          timing.fallbackSeekMs = realPerfNow() - fallbackStart;
        }
      } catch (err) {
        error = String(err);
      }
      timing.endPerfMs = realPerfNow();
      timing.totalMs = timing.endPerfMs - timing.startPerfMs;
      state.lastPresentTiming = timing;
      return { result: error, mode: api.mode, timeMs: tMs, timing: timing };
    },

    // Request one real animation frame. Used by the preview bridge to confirm
    // that a frame was produced by the renderer, not merely scheduled.
    paint: function () {
      // rAF runs before the browser's paint/compositor submission. It is only a
      // frame opportunity acknowledgement, never proof pixels were displayed.
      return new Promise(function (resolve) {
        var done = false;
        var finish = function (ts, source) {
          if (done) { return; }
          done = true;
          state.externalFrameWaiting = false;
          window.__mfFrame = window.__mfFrame || { serial: 0 };
          window.__mfFrame.serial += 1;
          resolve({ source: source, rafTimestamp: Number(ts),
            callbackPerfMs: realPerfNow() });
        };
        state.externalFrameWaiting = true;
        try {
          realRAF(function (ts) { finish(ts, 'requestAnimationFrame-before-paint'); });
        } catch (e) {
          finish(0, 'raf-error');
        }
        realSetTimeout(function () {
          finish(-1, '250ms-timeout-no-raf-ack');
        }, 250);
      });
    },

    // Fire-and-forget frame-opportunity acknowledgement. Qt's runJavaScript does
    // not await a returned Promise, so the bridge must never depend on one: the
    // acknowledgement of frame N is read back with frame N+1's synchronous call.
    requestFrameAck: function (tMs) {
      state.frameAckSerial = (state.frameAckSerial || 0) + 1;
      var serial = state.frameAckSerial;
      var record = {
        serial: serial, requestedMs: Number(tMs) || 0,
        scheduledPerfMs: realPerfNow(), rafTimestamp: null,
        firedPerfMs: null, source: 'pending'
      };
      state.lastFrameAck = record;
      try {
        realRAF(function (ts) {
          if (record.source !== 'pending') { return; }
          record.rafTimestamp = Number(ts);
          record.firedPerfMs = realPerfNow();
          record.source = 'requestAnimationFrame-before-paint';
          window.__mfFrame = window.__mfFrame || { serial: 0 };
          window.__mfFrame.serial += 1;
        });
      } catch (e) {
        record.source = 'raf-error';
        record.firedPerfMs = realPerfNow();
      }
      realSetTimeout(function () {
        if (record.source !== 'pending') { return; }
        record.source = '250ms-timeout-no-raf-ack';
        record.firedPerfMs = realPerfNow();
      }, 250);
      return serial;
    },

    lastFrameAck: function () { return state.lastFrameAck || null; },

    // Explicit subsystem control (tests / audit): {api: false} ignores the
    // project's MotionForge API so the native GSAP/CSS path is exercised.
    setModes: function (mods) {
      mods = mods || {};
      Object.keys(mods).forEach(function (key) {
        if (Object.prototype.hasOwnProperty.call(state.nativeMods, key)) {
          state.nativeMods[key] = mods[key] !== false;
        }
      });
      return state.nativeMods;
    },

    getModes: function () { return state.nativeMods; },

    // Document time that corresponds to project t=0 (ms).  Pages that animate
    // from the page's own clock report where they are when the render starts;
    // the runtime then clamps their animations to the frame timestamp.
    setClockOrigin: function (ms) {
      state.clockOrigin = Number(ms) || 0;
      state.clockMode = true;
      // A GSAP page that never ticked (headless Chromium uses prefers-reduced-
      // motion, so GSAP disables its ticker) has no timeline at all yet.  Advance
      // it with explicit deltas in that case so durations become real.
      try {
        var g = gsapTl();
        if (g && !(Number(g.duration()) > 0) && typeof g.updateRoot === 'function') {
          for (var i = 1; i <= 8; i++) { g.updateRoot(state.clockOrigin / 1000 / 8 * i, i); }
          g.updateRoot(state.clockOrigin / 1000, 8);
        }
      } catch (e) { }
      return state.clockOrigin;
    },

    // Seek and return the element the current frame can be clipped to.
    cssOrigin: function () { return state.cssOrigin; },
    // Forward-only replay state used by the native-clock mode.
    clockState: function () {
      return { clockMode: state.clockMode, clockOrigin: state.clockOrigin, lastFrameTs: lastFrameTs };
    },
    // Re-apply the CSS/Web-Animations timestamp of the last seek.  Called by
    // the capture loop right before a screenshot: paused animations can be
    // advanced by one compositor tick, and pinning removes that drift without
    // discarding the compositor refresh that the screenshot needs.
    pinCss: function () {
      pinCssNow();
      return state.cssAnims.length;
    },

    // True when a pinned animation is no longer at its target timestamp (e.g.
    // screenshot() advanced it).  Used by the capture loop to recapture.
    cssDrifted: function () {
      for (var i = 0; i < state.cssAnims.length; i++) {
        var a = state.cssAnims[i];
        if (a.__mfTarget == null) { continue; }
        try {
          if (Math.abs(Number(a.currentTime) - a.__mfTarget) > 0.5) { return true; }
        } catch (e) { }
      }
      return false;
    },

    // Accessibility snapshot: report every document CSS/Web animation and
    // whether it is owned (frozen) and where its presentation currently is.
    cssState: function () {
      return allAnims().map(function (a) {
        var cs = '';
        try { cs = getComputedStyle(a.effect.target).transform || getComputedStyle(a.effect.target).opacity; } catch (e) { }
        return {
          id: a.id || null, owned: !!a.__mfOwned, target: a.__mfTarget != null ? a.__mfTarget : null,
          time: a.currentTime, start: a.startTime, state: a.playState, computed: cs
        };
      });
    },

    goDom: function (tMs) {
      var result = api.go(tMs);
      requestPaint();
      return { result: result, el: findFrameElement() };
    },

    // Prepare + seek in one call (halves the round-trips per render).
    prepareFrame: function (opts, tMs) {
      return api.prepare(opts).then(function () {
        var result = api.go(tMs);
        if (typeof result === 'string' && result.indexOf('error:') === 0) {
          throw new Error('MotionForge seek failed: ' + result);
        }
        requestPaint();
        return { el: findFrameElement(), mode: api.mode, span: state.span };
      });
    },

    // Lets a page advertise its stage element for exact (clipped) capture.
    registerStage: function (selector) {
      state.stageSelector = selector || null;
      return true;
    },

    // Move to an exact timestamp (milliseconds).
    restart: function () {
      state.virtual = true;
      state.clockMode = false;
      state.timeMs = 0;
      state.tasks = [];
      state.pendingCbs = [];
      lastFrameTs = null;
      var p = pageApi();
      if (p) {
        try { if (typeof p.pause === 'function') { p.pause(); } } catch (e) { }
      }
      // live() releases the animation handles, so reacquire them before a reset
      // seek.  The following seek pins CSS/media and pauses GSAP at t=0.
      freezeAnimations();
      var root = gsapTl();
      if (root) {
        try {
          root.pause();
          var children = typeof root.getChildren === 'function' ? root.getChildren(false, true, true) : [];
          for (var i = 0; i < children.length; i++) {
            try { children[i].pause(0, false); } catch (e) { }
          }
          if (Number(root.time()) > 0 && typeof root.totalTime === 'function') { root.totalTime(0, false); }
        } catch (e) { }
      }
      if (p) {
        try {
          if (typeof p.seek === 'function') { p.seek(0); }
          else if (typeof p.renderFrame === 'function') { p.renderFrame(0); }
          else { return 'error: MotionForge API has no seek/renderFrame method'; }
        } catch (err) { return 'error: ' + err; }
        seekCss(0);
        if (state.nativeMods.media !== false) { seekMedia(0, true); }
      } else {
        seekAll(0, true);
      }
      return api.mode;
    },

    go: function (tMs) {
      tMs = Math.max(0, Number(tMs) || 0);
      state.lastRequestedMs = tMs;
      if (state.externalClock) {
        state.virtual = true;
        state.timeMs = tMs;
        var externalApi = pageApi();
        try {
          if (externalApi && typeof externalApi.pause === 'function') { externalApi.pause(); }
          if (externalApi && typeof externalApi.seek === 'function') { externalApi.seek(tMs / 1000); }
          else if (externalApi && typeof externalApi.renderFrame === 'function') { externalApi.renderFrame(tMs / 1000); }
          else { seekAll(tMs, true); }
          seekCss(tMs);
          if (state.nativeMods.media !== false) { seekMedia(tMs / 1000, true); }
          return api.mode;
        } catch (externalError) { return 'error:' + externalError; }
      }
      var p = pageApi();
      if (p) {
        try {
          if (typeof p.seek === 'function') { p.seek(tMs / 1000); }
          else { p.renderFrame(tMs / 1000); }
          state.timeMs = tMs;
          return api.mode;
        } catch (err) {
          return 'error:' + err;
        }
      }
      if (!state.virtual) {
        return 'not-prepared';
      }
      if (state.clockMode) {
        // Native-clock mode: CSS/media are pinned, GSAP follows the frame clock.
        seekCss(tMs);
        if (state.nativeMods.media !== false) { seekMedia(tMs / 1000, true); }
        syncClock(tMs);
        return api.mode;
      }
      state.timeMs = tMs;
      runTimers();
      var cbs = state.pendingCbs;
      state.pendingCbs = [];
      for (var i = 0; i < cbs.length; i++) {
        try { cbs[i](tMs); } catch (e) { }
      }
      seekAll(tMs, true);
      runTimers();
      return api.mode;
    },

    // Interactive playback: native loop, CSS animations playing, canvas loops
    // driven by real time (already the case when timers are native).
    //
    // We deliberately do NOT start a requestAnimationFrame seek loop here.
    // Seeking every frame would fight the browser's own compositor and cause
    // preview lag.  Instead:
    //   * API projects with play() -> let the project drive itself naturally.
    //   * CSS/GSAP projects -> releaseAnimations() unpauses CSS animations;
    //     GSAP timelines are resumed below.
    //   * Projects with only seek() -> the page owns its own RAF loop.
    live: function () {
      state.virtual = false;
      state.externalClock = false;
      state.lastRafTs = null;
      state.rafSamples = 0;
      state.rafTotalCallbackMs = 0;
      state.rafMaxCallbackMs = 0;
      state.rafTotalGapMs = 0;
      state.rafMaxGapMs = 0;
      state.lastRafCallbackMs = 0;
      state.lastRafGapMs = 0;
      state.pendingCbs = [];
      state.tasks = [];
      state.liveQuiet = false;
      // Stop RAF observation during live playback: observeTick would otherwise
      // fire an extra requestAnimationFrame callback every frame, competing
      // with the page's own animation loop and the runtime's RAF override.
      state.observing = false;
      // Stop the RAF loop that stopPageSelfAnimation() started by advancing
      // the generation counter.  This prevents a redundant RAF loop from
      // running during live preview.
      state.liveGeneration += 1;
      releaseAnimations();
      // Resume GSAP timelines that were paused by stopPageSelfAnimation().
      if (!state.clockMode && window.gsap && gsap.globalTimeline) {
        try { if (typeof gsap.globalTimeline.play === 'function') { gsap.globalTimeline.play(); } } catch (e) { }
        try { if (gsap.ticker && typeof gsap.ticker.wake === 'function') { gsap.ticker.wake(); } } catch (e) { }
      }
      var p = pageApi();
      if (p) {
        try {
          if (typeof p.liveSeek === 'function' && state.liveSeekTarget != null) {
            p.liveSeek(state.liveSeekTarget);
            state.liveSeekTarget = null;
          } else if (typeof p.play === 'function') { p.play(); }
          // Projects with only seek() drive their own animation loop; do not
          // start a redundant RAF seek loop here (that was the source of
          // preview lag: seeking the entire animation every frame).
        } catch (e) { }
      }
      return true;
    },

    // Seek while playing: move the page's own clock to tMs and keep it running.
    // Pages that expose MotionForge.liveSeek(t) reposition their loop start;
    // otherwise seek()/renderFrame() is called on the live (unfrozen) page.
    seekLive: function (tMs) {
      tMs = Math.max(0, Number(tMs) || 0);
      var p = pageApi();
      state.virtual = false;
      if (!p) { return 'no-api'; }
      try {
        if (typeof p.liveSeek === 'function') {
          state.liveSeekTarget = null;
          p.liveSeek(tMs / 1000);
          return 'live';
        }
        // Rebase a playing seek-only API. Calling seek() alone leaves a page's
        // wall-clock origin unchanged, so its next RAF snaps back to old time.
        if (typeof p.pause === 'function' && typeof p.play === 'function') { p.pause(); }
        if (typeof p.seek === 'function') { p.seek(tMs / 1000); }
        else if (typeof p.renderFrame === 'function') { p.renderFrame(tMs / 1000); }
        else { return 'no-api'; }
        if (typeof p.play === 'function') { p.play(); }
        return 'seek';
      } catch (e) { return 'error:' + e; }
      return 'no-api';
    },

    // The GUI owns the clock (e.g. while the user drags): pages must not keep
    // advancing the playhead on their own until live() is called again.
    pauseClock: function () {
      state.liveQuiet = true;
      state.virtual = true;
      var p = pageApi();
      if (p && typeof p.pause === 'function') {
        try { p.pause(); } catch (e) { }
      }
      // live() releases the CSS animation list. Reacquire those handles so the
      // next go() can seek them, and stop the GSAP ticker before pinning a frame.
      freezeAnimations();
      try {
        if (window.gsap && gsap.globalTimeline) { gsap.globalTimeline.pause(); }
        if (window.gsap && gsap.ticker && typeof gsap.ticker.sleep === 'function') { gsap.ticker.sleep(); }
      } catch (e) { }
      // Pause all CSS/Web Animations directly from the document.  Using
      // document.getAnimations() (rather than state.cssAnims) ensures CSS
      // animations are paused even after releaseAnimations() cleared the
      // owned list during live(), which is the case during scrubbing.
      try {
        var all = document.getAnimations ? document.getAnimations() : [];
        for (var i = 0; i < all.length; i++) {
          try { all[i].pause(); } catch (e) { }
        }
      } catch (e) { }
      var els = mediaElements();
      // Separate loop variable: redeclaring `i` in the same function scope made
      // this loop reuse the animation counter (no-redeclare).
      for (var m = 0; m < els.length; m++) { try { els[m].pause(); } catch (e) { } }
      return true;
    },

    // Is the page's own clock allowed to drive the playhead right now?
    clockQuiet: function () { return !!state.liveQuiet; },

    // Natural media playback for <video>/<audio> elements during preview.
    playMedia: function () {
      var els = mediaElements();
      for (var i = 0; i < els.length; i++) {
        try { els[i].play(); } catch (e) { }
      }
    },

    // Report the authoritative duration (ms), if the page exposes one.
    duration: function () {
      var mf = window.MotionForge || {};
      if (typeof mf.duration === 'number' && mf.duration > 0) { return mf.duration * 1000; }
      var media = measureMediaSpan();
      if (media) { return media.max; }
      return null;
    },

    setPreviewScale: function (scale) {
      // This optional preview raster hook must never change CSS dimensions or
      // scene composition. Logical viewport and display fitting are independent.
      var next = Math.max(0.05, Math.min(1, Number(scale) || 1));
      if (Math.abs(next - state.previewScale) < 0.01) { return state.previewScale; }
      state.previewScale = next;
      // 1) Pages that own canvas buffers expose a hook; they resize and redraw in
      //    authored coordinates, which is the cheapest and exact route.
      var hooked = false;
      try {
        if (typeof window.__mfSetPreviewScale === 'function') {
          hooked = true;
          // The hook is a render-buffer contract only; hook implementations must
          // preserve logical CSS dimensions and must not scale display transforms.
          window.__mfSetPreviewScale(state.previewScale);
        }
      } catch (e) { }
      // Generic canvas buffers cannot be resized safely without a known redraw
      // contract: changing width/height clears them and may alter authored layout.
      // Leave them at their logical dimensions; engines with explicit hooks may
      // independently adjust internal raster fidelity without affecting display.
      return state.previewScale;
    },

    setExternalClock: function (enabled) {
      state.externalClock = !!enabled;
      if (state.externalClock) {
        state.virtual = true;
        state.observing = false;
        state.liveGeneration += 1;
      }
      return state.externalClock;
    },

    diagnostic: function () {
      var mf = window.MotionForge || {};
      var actualTime = null;
      try {
        if (typeof mf.time === 'function') { actualTime = Number(mf.time()); }
      } catch (e) { }
      var samples = state.rafSamples;
      return {
        actualTime: actualTime,
        realPerfNowMs: realPerfNow(),
        lastPresentTiming: state.lastPresentTiming || null,
        lastRequestedMs: state.lastRequestedMs,
        liveTicks: state.liveTicks,
        rafSamples: samples,
        avgRafGapMs: samples ? state.rafTotalGapMs / samples : 0,
        maxRafGapMs: state.rafMaxGapMs,
        avgRafCallbackMs: samples ? state.rafTotalCallbackMs / samples : 0,
        maxRafCallbackMs: state.rafMaxCallbackMs,
        lastRafGapMs: state.lastRafGapMs,
        lastRafCallbackMs: state.lastRafCallbackMs,
        pageFrameSerial: state.pageFrameSerial || 0,
        pageFrameTimeMs: state.pageFrameTimeMs || 0,
        pageFrameVisualTimeMs: state.pageFrameVisualTimeMs,
        devicePixelRatio: window.devicePixelRatio || 1,
        canvas: (function () {
          var c = document.querySelector('canvas');
          return c ? { width: c.width, height: c.height, cssWidth: c.clientWidth, cssHeight: c.clientHeight } : null;
        })()
      };
    },

    span: function () { return state.span; },
    recorded: function () { return state.recorded.length; },
    ticks: function () { return state.liveTicks; }
  };

  startObservation();
  window.__mf = api;
})();
