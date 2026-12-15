/* MotionForge stage sizing — keeps the project canvas proportional.
 *
 * Two layers:
 *
 *   outer  .mf-stage-stage   the chosen output canvas (project/export size)
 *   inner  .mf-stage-canvas  the page content, rendered at the *source* ratio
 *
 * When the source project's aspect ratio differs from the canvas, the content
 * is placed by composition mode:
 *
 *   fit      whole composition visible, background bars on two sides
 *   fill     composition scaled to cover the canvas (overflow is clipped)
 *   stretch  composition scaled to the canvas in both axes (may distort)
 *
 * Nothing here changes the page's own layout maths: the inner layer keeps its
 * authored aspect ratio (except in stretch mode) so CSS positioning, GSAP
 * transforms, SVG, canvas drawings and text all keep their proportions.
 *
 * The export always captures the canvas size, so preview and video agree.
 */
(function () {
  if (window.__mfStage) { return; }

  var state = {
    width: 0,          // canvas width (px)
    height: 0,         // canvas height (px)
    sourceWidth: 0,    // authored content width  (0 = same as canvas)
    sourceHeight: 0,
    mode: 'fit',       // fit | fill | stretch
    noShrink: false,   // true = viewport is a render-buffer, keep scale 1
    renderScale: 1,    // legacy compatibility; stage presentation remains logical
    background: '#000',
    selector: null,
    stage: null,
    inner: null,
    resizeBound: false
  };
  var STYLE_ID = '__mf_stage_style';

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) { return; }
    var style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent =
      '.mf-stage-stage{overflow:hidden;display:block;transform-origin:0 0;z-index:0}' +
      '.mf-stage-canvas{position:absolute;overflow:hidden;transform-origin:0 0}';
    (document.head || document.documentElement).appendChild(style);
  }

  function pickStage() {
    if (state.selector) {
      var sel = document.querySelector(state.selector);
      if (sel) { return sel; }
    }
    return document.getElementById('stage') || document.getElementById('app') ||
      document.getElementById('root') ||
      (document.body && document.body.firstElementChild &&
        document.body.firstElementChild.nodeType === 1 ? document.body.firstElementChild : null);
  }

  // Scale used to present the *canvas* inside the real viewport.  The viewport is
  // normally set to the canvas size, so this is 1 unless the two differ (the
  // preview quality uses a smaller viewport, so the staged content is presented
  // at a smaller pixel grid while its layout stays at the authored size).
  // Scale used to present the *canvas* inside the real viewport.
  //
  // The logical canvas (state.width x state.height) is the single design
  // coordinate system and never changes with preview quality. Preview quality
  // only makes the browser viewport smaller (270x480 for 25%), which is a render
  // -buffer change: the canvas keeps its authored size and is laid out at scale
  // 1, then the browser presents that surface at the smaller raster.
  //
  // Shrinking here would re-run percentage/vw/flex layout against 270x480 and
  // change every object's size and position - the quality bug. So responsiveness
  // is handled only when the page is genuinely smaller than the canvas AND no
  // explicit render scale was requested by the preview quality setting.
  function viewportScale() {
    var vw = window.innerWidth || state.width;
    var vh = window.innerHeight || state.height;
    if (!state.width || !state.height) { return 1; }
    if (state.noShrink) { return 1; }
    return Math.min(1, vw / state.width, vh / state.height);
  }

  function apply() {
    if (!state.width || !state.height || !document.body) { return null; }
    ensureStyle();
    var srcW = state.sourceWidth || state.width;
    var srcH = state.sourceHeight || state.height;
    var sScale;
    if (state.mode === 'fill') {
      sScale = Math.max(state.width / srcW, state.height / srcH);
    } else if (state.mode === 'stretch') {
      sScale = 1;   // inner layer *is* the canvas size
    } else {
      sScale = Math.min(state.width / srcW, state.height / srcH);
    }
    var w = state.mode === 'stretch' ? state.width : srcW * sScale;
    var h = state.mode === 'stretch' ? state.height : srcH * sScale;

    var stage = state.stage || pickStage();
    if (!stage) { return null; }
    state.stage = stage;

    var view = viewportScale();
    stage.classList.add('mf-stage-canvas');

    // The stage keeps its authored size and layout (scene coordinates, text and
    // transforms are untouched by preview quality); the outer canvas is the
    // rendered surface and only presents it at the preview resolution.

    var surfaceW = state.width;
    var surfaceH = state.height;
    var parent = stage.parentElement;
    if (!parent || !parent.classList.contains('mf-stage-stage')) {
      var outer = document.createElement('div');
      outer.className = 'mf-stage-stage';
      if (parent) { parent.insertBefore(outer, stage); }
      else { document.body.appendChild(outer); }
      outer.appendChild(stage);
      state.outer = outer;
    }
    var outerEl = state.outer || stage.parentElement;
    outerEl.style.width = surfaceW + 'px';
    outerEl.style.height = surfaceH + 'px';
    outerEl.style.background = state.background || '#000';
    // Display fitting is a single logical contain transform. Render-buffer
    // quality never enters the transform, so quality changes cannot zoom/crop.
    var present = view;
    outerEl.style.transform = present === 1 ? 'none' : 'scale(' + present + ')';
    outerEl.style.transformOrigin = '0 0';
    outerEl.style.willChange = 'transform';
    // The outer box owns the presentation transform, so it is the element that
    // must sit in the viewport centre. Its on-screen size is the authored size
    // times that transform.
    // Set size first, position last: assigning width/height/position can reset
    // the longhand offsets to auto, so left/top must be the final writes.
    outerEl.style.position = 'absolute';
    outerEl.style.margin = '0';
    outerEl.style.left = Math.round((window.innerWidth - surfaceW * present) / 2) + 'px';
    outerEl.style.top = Math.round((window.innerHeight - surfaceH * present) / 2) + 'px';

    // Inner composition layer (authored size: layout and coordinates never
    // change with preview quality).
    var left = Math.round((state.width - w) / 2);
    var top = Math.round((state.height - h) / 2);
    stage.style.position = 'absolute';
    stage.style.inset = 'auto';
    stage.style.width = w + 'px';
    stage.style.height = h + 'px';
    stage.style.margin = '0';
    // Offsets are the very last writes so nothing above can reset them.
    stage.style.left = left + 'px';
    stage.style.top = top + 'px';
    stage.style.transform = 'none';
    stage.style.transformOrigin = '0 0';
    stage.style.willChange = 'auto';
    state.inner = stage;
    document.documentElement.style.setProperty('--mf-stage-left', left + 'px');
    document.documentElement.style.setProperty('--mf-stage-top', top + 'px');

    // Keep a CSS variable available for pages that want to react.
    document.documentElement.style.setProperty('--mf-canvas-w', state.width + 'px');
    document.documentElement.style.setProperty('--mf-canvas-h', state.height + 'px');
    document.documentElement.style.setProperty('--mf-source-w', srcW + 'px');
    document.documentElement.style.setProperty('--mf-source-h', srcH + 'px');
    document.documentElement.style.setProperty('--mf-stage-scale', String(sScale));
    return stage;
  }

  // Re-apply the full layout (outer frame centring included) after a viewport change.
  window.addEventListener('resize', function () {
    try { if (state.width && state.height && state.stage) { apply(); } } catch (e) { }
  });

  window.__mfStage = {
    /**
     * width/height     — output canvas size (the logical design space)
     * sourceWidth/Height — authored content size (blank = same as canvas)
     * mode             — fit | fill | stretch
     * noShrink         — keep scale 1 when the viewport is a smaller render buffer
     */
    set: function (width, height, opts) {
      state.width = Math.max(1, Number(width) || 0);
      state.height = Math.max(1, Number(height) || 0);
      opts = opts || {};
      if (opts.sourceWidth) { state.sourceWidth = Math.max(1, Number(opts.sourceWidth)); }
      if (opts.sourceHeight) { state.sourceHeight = Math.max(1, Number(opts.sourceHeight)); }
      if (opts.mode) { state.mode = String(opts.mode); }
      if (opts.noShrink !== undefined) { state.noShrink = !!opts.noShrink; }
      // Retain the API field for old callers, but it no longer affects display scale.
      if (opts.renderScale !== undefined) { state.renderScale = 1; }
      if (opts.background) { state.background = String(opts.background); }
      if (opts.selector !== undefined) { state.selector = opts.selector || null; }
      try { apply(); } catch (e) { }
      return this.get();
    },
    get: function () {
      return {
        width: state.width, height: state.height,
        sourceWidth: state.sourceWidth || state.width,
        sourceHeight: state.sourceHeight || state.height,
        mode: state.mode
      };
    },
    reset: function () {
      var stage = state.stage;
      if (stage) { stage.removeAttribute('style'); }
      if (state.outer && state.outer.parentElement) {
        state.outer.parentElement.insertBefore(stage, state.outer);
        state.outer.remove();
      }
      state.stage = null;
      state.outer = null;
    },
    // Authored content element (the actual canvas coordinate space).
    content: function () { return state.stage || null; },
    // Detailed layout report (canvas vs viewport vs rendered content).
    layout: function () {
      var el = state.inner || state.stage;
      if (!el) { return null; }
      var r = el.getBoundingClientRect();
      // Distance of the canvas centre from the viewport centre (0 = centred).
      var offsetX = Math.round((r.left + r.width / 2) - window.innerWidth / 2);
      var offsetY = Math.round((r.top + r.height / 2) - window.innerHeight / 2);
      return {
        canvasWidth: state.width, canvasHeight: state.height,
        viewportWidth: window.innerWidth, viewportHeight: window.innerHeight,
        renderedWidth: Math.round(r.width), renderedHeight: Math.round(r.height),
        offsetX: offsetX, offsetY: offsetY,
        centred: Math.abs(offsetX) <= 1 && Math.abs(offsetY) <= 1,
        mode: state.mode
      };
    }
  };
})();
