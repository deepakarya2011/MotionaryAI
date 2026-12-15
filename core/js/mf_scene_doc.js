/* MotionForge Editable Scene Objects runtime.
 *
 * Renders a *scene document* (scene_objects.json) made of separate scene
 * objects: text, vector shapes, graphic elements, a scene background and
 * per-object animation tracks.  PixiJS draws it; one deterministic clock drives
 * every frame, so preview seeking, export capture and repeated renders agree.
 *
 * Same contract as the other MotionForge projects:
 *   window.MotionForge = {duration, fps, width, height, scenes, seek,
 *                         renderFrame, play, pause, time}
 *
 * Video uploads keep the original footage: a ``source`` block fills the stage
 * with the local video (object-fit style cover/fit), cropped to the output
 * canvas, so motion graphics are overlays on the real footage.
 *
 * Editor bridge (used by the desktop app's Control Panel):
 *   window.MFSceneDoc = {
 *     setDocument(doc)              replace the whole document (rebuilds)
 *     replaceDocument(doc)          alias
 *     updateObject(id, props)       live property edit (colour, text, position...)
 *     removeObject(id)              delete one object
 *     setBackground(sceneIndex, props)
 *     select(id)                    highlight + report the object box
 *     hover(id)                     hover highlight only
 *     hitTest(x, y)                 object id under a normalized point
 *     objects()                     flat editable object list (for panels)
 *     objectRect(id)                current on-screen box (normalized)
 *     document()                    the live document
 *   }
 *
 * The editor speaks normalized 0..1 coordinates (x/y top-left of the object
 * box, w/h its size), exactly like the document, so an edit and the export can
 * never disagree about where something is.
 */
(function (global) {
  "use strict";

  var MF = global.MFSceneDoc || (global.MFSceneDoc = {});

  // ---------------------------------------------------------------- utils
  function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }
  function num(v, d) { var n = Number(v); return isFinite(n) ? n : d; }
  function str(v, d) { return typeof v === "string" ? v : (v == null ? d : String(v)); }

  function colour(value, fallback) {
    if (typeof value === "number") { return value; }
    if (typeof value === "string" && value) {
      var text = value.trim();
      if (text.charAt(0) === "#") {
        var hex = text.slice(1);
        if (hex.length === 3) { hex = hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2]; }
        var parsed = parseInt(hex, 16);
        if (!isNaN(parsed)) { return parsed; }
      }
    }
    return fallback == null ? 0xffffff : fallback;
  }

  function cssColour(value, fallback) {
    var text = str(value, "").trim();
    if (/^#[0-9a-fA-F]{3}([0-9a-fA-F]{3})?$/.test(text)) { return text; }
    return fallback || "#000000";
  }

  var FONTS = {
    geometric: "Inter, 'Segoe UI', Arial, sans-serif",
    condensed: "'Arial Narrow', 'Roboto Condensed', Arial, sans-serif",
    serif: "'Playfair Display', Georgia, 'Times New Roman', serif",
    mono: "'JetBrains Mono', Consolas, monospace"
  };

  function host() {
    return document.getElementById("stage") || document.body;
  }

  function ensureCanvas(id) {
    var canvas = document.getElementById(id);
    if (!canvas) {
      canvas = document.createElement("canvas");
      canvas.id = id;
      canvas.style.position = "absolute";
      canvas.style.left = "0";
      canvas.style.top = "0";
      canvas.style.display = "block";
      host().appendChild(canvas);
    }
    return canvas;
  }

  // ---------------------------------------------------------- background
  /* Paint the scene background into a canvas texture.  Gradients and images are
   * rebuilt only when their properties change (cheap and deterministic). */
  function BackgroundPainter(PIXI, W, H) {
    this.PIXI = PIXI;
    this.W = W;
    this.H = H;
    this.sprites = {};
    this.textures = [];
  }

  BackgroundPainter.prototype.colour = function (bg) {
    if (!bg) { return 0x0b0f16; }
    if (bg.backgroundKind === "solid") {
      return colour(bg.color || bg.from, 0x0b0f16);
    }
    // A gradient's start colour is the clear colour behind its sprite.
    return colour(bg.from || bg.color, 0x0b0f16);
  };

  BackgroundPainter.prototype.css = function (bg) {
    if (!bg) { return "#0b0f16"; }
    return cssColour(bg.color || bg.from, "#0b0f16");
  };

  BackgroundPainter.prototype.paint = function (container, bg, key) {
    var PIXI = this.PIXI, self = this;
    if (!container || !bg) { return; }
    var sprite = this.sprites[key];
    if (!sprite) {
      sprite = new PIXI.Sprite(PIXI.Texture.WHITE);
      sprite.width = this.W;
      sprite.height = this.H;
      container.addChildAt(sprite, 0);
      this.sprites[key] = sprite;
    }
    var gradient = bg.backgroundKind === "gradient";
    if (!gradient) {
      // Solid (or image without src): the clear colour / a flat plate.
      if (bg.backgroundKind === "image" && bg.src) {
        var imageTexture = this._imageTexture(bg.src, key);
        if (imageTexture) { sprite.texture = imageTexture; return; }
      }
      sprite.texture = PIXI.Texture.WHITE;
      sprite.tint = colour(bg.color || bg.from, 0x0b0f16);
      return;
    }
    var signature = [bg.from, bg.to, bg.angle].join("|");
    if (sprite.__signature === signature && sprite.texture !== PIXI.Texture.WHITE) { return; }
    var canvas = document.createElement("canvas");
    canvas.width = Math.max(2, Math.round(this.W));
    canvas.height = Math.max(2, Math.round(this.H));
    var ctx = canvas.getContext("2d");
    var angle = num(bg.angle, 135) * Math.PI / 180;
    var half = Math.max(canvas.width, canvas.height);
    var cx = canvas.width / 2, cy = canvas.height / 2;
    var dx = Math.cos(angle) * half / 2, dy = Math.sin(angle) * half / 2;
    var grad = ctx.createLinearGradient(cx - dx, cy - dy, cx + dx, cy + dy);
    grad.addColorStop(0, cssColour(bg.from, "#0b0f16"));
    grad.addColorStop(1, cssColour(bg.to, "#1b2a4a"));
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    var texture = PIXI.Texture.from(canvas);
    this.textures.push(texture);
    sprite.texture = texture;
    sprite.tint = 0xffffff;
    sprite.__signature = signature;
  };

  BackgroundPainter.prototype._imageTexture = function (src, key) {
    var cache = this.__images || (this.__images = {});
    if (cache[key]) { return cache[key]; }
    var texture = global.PIXI.Texture.from(src);
    // Scale the image to cover the canvas once its real size is known.
    cache[key] = texture;
    return texture;
  };

  BackgroundPainter.prototype.destroy = function () {
    this.textures.forEach(function (t) { try { t.destroy(true); } catch (e) { } });
    this.textures = [];
    this.sprites = {};
  };

  // ------------------------------------------------------------- adapter
  function Adapter(spec) {
    this.kind = "pixi";
    this.spec = spec;
    this.W = spec.canvas.width;
    this.H = spec.canvas.height;
    this.canvas = null;
    this.app = null;
    this.records = [];          // {obj, scene, node, base, kind, glow}
    this.byId = {};
    this.sceneRoots = [];
    this.selection = null;
    this.hovered = null;
    this.editorOverlayEnabled = true;
    this.scale = 1;
    this._overlayOnly = !!(global && global.__mfOverlayOnly);
    this._init();
  }

  Adapter.prototype._transparentScene = function (scene) {
    if (this._overlayOnly) { return true; }
    if (this.spec && this.spec.source && this.spec.source.src) { return true; }
    if (scene && scene.background && scene.background.transparent === true) { return true; }
    if (this.spec && this.spec.background === "transparent") { return true; }
    return false;
  };

  Adapter.prototype._init = function () {
    var PIXI = global.PIXI;
    if (!PIXI) { throw new Error("PixiJS is not loaded"); }
    this.canvas = ensureCanvas("mf-pixi");
    this.stage = host();
    this.stage.style.position = "relative";
    this.stage.style.width = this.W + "px";
    this.stage.style.height = this.H + "px";
    this.stage.style.overflow = "hidden";
    this.stage.style.background = this._transparentScene(null) ? "transparent" : (this.spec.background || "#0b0f16");
    if (this._transparentScene(null) && document && document.body) {
      document.documentElement.style.background = "transparent";
      document.body.style.background = "transparent";
    }
    this.app = new PIXI.Application({
      view: this.canvas,
      width: this.W,
      height: this.H,
      backgroundAlpha: 0,
      antialias: true,
      autoStart: false,           // every frame is drawn explicitly from the clock
      resolution: 1,
      preserveDrawingBuffer: true
    });
    this.painter = new BackgroundPainter(PIXI, this.W, this.H);
    // Editor selection/hover is a separate DOM canvas. It is a sibling of the
    // animation stage, absolutely overlaid without taking layout space, and is
    // never part of the Pixi scene or its animation output canvas.
    this.overlay = ensureCanvas("mf-editor-overlay");
    var overlayHost = this.stage && this.stage.parentElement ? this.stage.parentElement : document.body;
    if (this.overlay.parentNode !== overlayHost) { overlayHost.appendChild(this.overlay); }
    if (overlayHost && overlayHost !== document.body && getComputedStyle(overlayHost).position === "static") {
      overlayHost.style.position = "relative";
    }
    this.overlay.width = this.W;
    this.overlay.height = this.H;
    this.overlay.style.position = "absolute";
    this.overlay.style.left = "0";
    this.overlay.style.top = "0";
    this.overlay.style.zIndex = "10";
    this.overlay.style.pointerEvents = "none";
    this.overlay.style.display = "none";
    this.overlay.style.visibility = "hidden";
    this.overlayContext = this.overlay.getContext("2d");
    this.app.stage.sortableChildren = true;
    // Source media (video uploads): a local <video> under the stage, exactly
    // aligned with the output canvas, seeked by the deterministic clock.
    this.sourceVideo = null;
    this._initSourceMedia(this.spec.source);
    this.build();
    this.setRenderScale(1);
  };

  /* Fit the source video into the canvas with cover/contain cropping (the same
   * rule as object-fit) and keep it below every scene object. */
  Adapter.prototype._initSourceMedia = function (source) {
    if (!source || !source.src) { return; }
    var media = document.createElement("video");
    media.id = "mf-source-video";
    var mp4Ok = false;
    try {
      mp4Ok = !!(media.canPlayType && media.canPlayType('video/mp4; codecs="avc1.42E01E"'));
    } catch (e) { mp4Ok = false; }
    var previewSrc = source.previewSrc || (source.src.indexOf("source.mp4") !== -1 ? source.src.replace("source.mp4", "preview.webm") : "");
    media.src = (previewSrc && !mp4Ok) ? previewSrc : source.src;
    if (previewSrc) {
      media.addEventListener("error", function () {
        if (media.getAttribute("src") !== previewSrc) {
          media.src = previewSrc;
          try { media.load(); } catch (e) { }
        }
      });
    }
    media.muted = true;          // the narration is muxed by the exporter
    media.playsInline = true;
    media.preload = "auto";
    media.setAttribute("muted", "");
    media.style.position = "absolute";
    media.style.zIndex = "0";
    media.style.pointerEvents = "none";
    var vw = num(source.width, 0) || this.W;
    var vh = num(source.height, 0) || this.H;
    var mode = str(source.fit, "cover");
    var scale = mode === "contain" ? Math.min(this.W / vw, this.H / vh)
      : (mode === "stretch" ? 0 : Math.max(this.W / vw, this.H / vh));
    var dw = mode === "stretch" ? this.W : vw * scale;
    var dh = mode === "stretch" ? this.H : vh * scale;
    media.style.width = dw + "px";
    media.style.height = dh + "px";
    media.style.left = ((this.W - dw) / 2) + "px";
    media.style.top = ((this.H - dh) / 2) + "px";
    var parent = this.stage;
    if (parent && parent.style) { parent.style.background = "transparent"; }
    if (this._overlayOnly) {
      media.style.display = "none";
      media.style.visibility = "hidden";
    }
    parent.insertBefore(media, parent.firstChild);
    if (this.canvas && this.canvas.parentNode) {
      this.canvas.style.position = "absolute";
      this.canvas.style.zIndex = "1";
    }
    if (this.overlay) { this.overlay.style.zIndex = "10"; }
    this.sourceVideo = media;
  };

  /* Seek the source video to the frame time (deterministic, never playing). */
  Adapter.prototype.syncSource = function (time) {
    var media = this.sourceVideo;
    if (!media) { return; }
    try {
      if (!media.paused) { media.pause(); }
      var target = Math.max(0, num(time, 0));
      var limit = isFinite(media.duration) && media.duration > 0 ? media.duration : Infinity;
      target = Math.min(target, limit);
      if (Math.abs(num(media.currentTime, 0) - target) > 0.02) { media.currentTime = target; }
    } catch (e) { }
  };

  Adapter.prototype.build = function () {
    var self = this;
    var PIXI = global.PIXI;
    // Drop the previous tree (a document edit rebuilds it).  The stage-scoped
    // containers go through a repaint instead: destroying them and re-adding
    // later would leave the stage's child indices behind.
    (this.sceneRoots || []).forEach(function (root) {
      (root.children || []).slice().forEach(function (child) { try { child.destroy({ children: true }); } catch (e) { } });
      try { root.destroy({ children: false }); } catch (e) { }
    });
    this.records = [];
    this.byId = {};
    this.sceneRoots = [];
    this.spec.scenes.forEach(function (scene, index) {
      var root = new PIXI.Container();
      root.visible = false;
      root.sortableChildren = true;
      self.app.stage.addChildAt(root, index);
      self.sceneRoots.push(root);
      var bgLayer = new PIXI.Container();
      bgLayer.zIndex = -100000;
      root.addChild(bgLayer);
      if (!self._transparentScene(scene)) {
        self.painter.paint(bgLayer, scene.background, "bg-" + index);
      }
      (scene.objects || []).forEach(function (obj) {
        self._build(obj, scene, root);
      });
    });
    this._buildSceneBackground(this.activeIndex == null ? 0 : this.activeIndex);
    this.drawOverlay();
  };

  Adapter.prototype._buildSceneBackground = function (index) {
    var scene = this.spec.scenes[index];
    if (!scene || !this.app || !this.app.renderer) { return; }
    if (index === (this.activeIndex == null ? 0 : this.activeIndex)) {
      var transparent = this._transparentScene(scene);
      if (this.app.renderer.background) {
        this.app.renderer.background.alpha = transparent ? 0 : 1;
        if (!transparent) {
          this.app.renderer.background.color = this.painter.colour(scene.background);
        }
      }
      this.stage.style.background = transparent ? "transparent" : this.painter.css(scene.background);
      if (transparent && document && document.body) {
        document.documentElement.style.background = "transparent";
        document.body.style.background = "transparent";
      }
    }
  };

  Adapter.prototype._build = function (obj, scene, parent) {
    var node = null;
    if (obj.type === "group") {
      var container = new global.PIXI.Container();
      var self = this;
      (obj.children || []).forEach(function (child) { self._build(child, scene, container); });
      node = container;
    } else if (obj.type === "text") {
      node = this._buildText(obj);
    } else if (obj.type === "shape") {
      node = this._buildShape(obj);
    } else if (obj.type === "graphic") {
      node = this._buildGraphic(obj);
    }
    if (!node) { return; }
    // Capture the base BEFORE any display-property write below (a PixiJS node
    // keeps local position on its own and must be read first, not after).
    var base = this._baseFor(obj);
    node.zIndex = num(obj.layer, 0);
    node.alpha = num(obj.opacity, 1);
    node.visible = obj.visible !== false;
    parent.addChild(node);
    var record = {
      obj: obj, scene: scene, node: node, type: obj.type,
      glow: [], base: base
    };
    this.records.push(record);
    if (obj.id) { this.byId[obj.id] = record; }
    this._applyEffects(record);
  };

  Adapter.prototype._baseFor = function (obj) {
    var W = this.W, H = this.H;
    var px = num(obj.x, 0) * W, py = num(obj.y, 0) * H;
    var pw = num(obj.w, 0) * W, ph = num(obj.h, 0) * H;
    // The base is the authored *anchor* (the node position), not the box corner:
    // resetToBase() restores exactly what _build*() wrote.
    var anchorX = px, anchorY = py;
    if (obj.type === "text") {
      // Text is anchored inside its box; the node position is the anchor point.
      if (obj.align === "center") { anchorX = px + pw / 2; }
      else if (obj.align === "right") { anchorX = px + pw; }
    } else {
      anchorX = px + pw / 2;
      anchorY = py + ph / 2;
    }
    return {
      px: px, py: py, pw: pw, ph: ph,
      anchorX: anchorX, anchorY: anchorY,
      x: anchorX, y: anchorY,
      alpha: num(obj.opacity, 1), rotation: 0,
      scale: num(obj.scale, 1),
      // Authored values kept for animation pre-rolls (the document never drifts).
      authX: num(obj.x, 0), authY: num(obj.y, 0),
      authW: num(obj.w, 0), authH: num(obj.h, 0),
      authScale: num(obj.scale, 1), authRotation: num(obj.rotation, 0),
      authColour: obj.type === "text" ? obj.color : (obj.fill || obj.color),
      fill: obj.type === "text" ? obj.color : (obj.fill || obj.color)
    };
  };

  Adapter.prototype._buildText = function (obj) {
    var PIXI = global.PIXI;
    var H = this.H, W = this.W;
    var size = Math.max(6, num(obj.fontSize, 0.05) * H);
    var pw = num(obj.w, 0) * W;
    var style = {
      fontFamily: FONTS[obj.font] || FONTS.geometric,
      fontSize: size,
      fontWeight: str(obj.weight, "600"),
      fill: colour(obj.color, 0xffffff),
      align: obj.align || "left",
      letterSpacing: num(obj.letterSpacing, 0) * size,
      lineHeight: size * num(obj.lineHeight, 1.2),
      wordWrap: pw > 0,
      wordWrapWidth: pw > 0 ? pw : 0
    };
    var node = new PIXI.Text(str(obj.text, ""), style);
    // The anchor lives on the display object (PixiJS styles have no anchor).
    node.anchor.set(obj.align === "center" ? 0.5 : (obj.align === "right" ? 1 : 0), 0);
    node.x = num(obj.x, 0) * W + (obj.align === "center" ? pw / 2 : (obj.align === "right" ? pw : 0));
    node.y = num(obj.y, 0) * H;
    return node;
  };

  /* Shape geometry, drawn at the local origin with the pivot at the box centre
   * so rotation and scale behave like an object transform. */
  Adapter.prototype._drawShape = function (g, obj, pw, ph, fill) {
    var stroke = obj.stroke ? colour(obj.stroke, 0xffffff) : null;
    var sw = Math.max(0, num(obj.strokeWidth, 0));
    var radius = num(obj.radius, 0);
    var kind = obj.shape || "rectangle";
    var fillOn = !!obj.fill;
    g.clear();
    if (kind === "line") {
      g.lineStyle(Math.max(1, sw || 4), fill, 1);
      g.moveTo(0, ph / 2).lineTo(Math.max(1, pw), ph / 2);
      return;
    }
    if (fillOn) {
      g.beginFill(fill, 1);
      this._geometry(g, obj, kind, 0, 0, pw, ph, radius);
      g.endFill();
    }
    if (stroke && sw > 0) {
      g.lineStyle(sw, stroke, 1);
      if (kind === "ring" || (kind === "ellipse" && !fillOn)) {
        g.drawEllipse(pw / 2, ph / 2, Math.max(0.5, pw / 2 - sw / 2), Math.max(0.5, ph / 2 - sw / 2));
      } else {
        this._geometry(g, obj, kind, 0, 0, pw, ph, radius);
      }
    }
  };

  Adapter.prototype._geometry = function (g, obj, kind, px, py, pw, ph, radius) {
    switch (kind) {
      case "ellipse": case "circle":
        g.drawEllipse(px + pw / 2, py + ph / 2, Math.max(0.5, pw / 2), Math.max(0.5, ph / 2));
        break;
      case "roundRect":
        g.drawRoundedRect(px, py, Math.max(1, pw), Math.max(1, ph), radius || Math.min(pw, ph) * 0.18);
        break;
      case "polygon":
        g.drawPolygon(this._polygon(px, py, pw, ph, Math.max(3, num(obj.points, 6))));
        break;
      case "triangle":
        g.drawPolygon([px + pw / 2, py, px + pw, py + ph, px, py + ph]);
        break;
      case "star":
        g.drawPolygon(this._star(px, py, pw, ph, Math.max(3, num(obj.points, 5))));
        break;
      case "arrow":
        g.drawPolygon(this._arrow(px, py, pw, ph));
        break;
      case "arc":
        g.arc(px + pw / 2, py + ph / 2, Math.min(pw, ph) / 2, -Math.PI * 0.85, Math.PI * 0.15);
        break;
      case "ring":
        g.drawEllipse(px + pw / 2, py + ph / 2, Math.max(0.5, pw / 2), Math.max(0.5, ph / 2));
        break;
      default:
        g.drawRoundedRect(px, py, Math.max(1, pw), Math.max(1, ph), radius);
    }
  };

  Adapter.prototype._polygon = function (px, py, pw, ph, sides) {
    var points = [];
    for (var i = 0; i < sides; i++) {
      var a = -Math.PI / 2 + i * 2 * Math.PI / sides;
      points.push(px + pw / 2 + Math.cos(a) * pw / 2, py + ph / 2 + Math.sin(a) * ph / 2);
    }
    return points;
  };

  Adapter.prototype._star = function (px, py, pw, ph, points) {
    var out = [];
    for (var i = 0; i < points * 2; i++) {
      var a = -Math.PI / 2 + i * Math.PI / points;
      var r = i % 2 === 0 ? 1 : 0.45;
      out.push(px + pw / 2 + Math.cos(a) * pw / 2 * r, py + ph / 2 + Math.sin(a) * ph / 2 * r);
    }
    return out;
  };

  Adapter.prototype._arrow = function (px, py, pw, ph) {
    var cy = py + ph / 2, head = Math.min(pw, ph * 1.6) * 0.42;
    return [px, cy - ph * 0.16, px + pw - head, cy - ph * 0.16,
      px + pw - head, py, px + pw, cy,
      px + pw - head, py + ph, px + pw - head, cy + ph * 0.16,
      px, cy + ph * 0.16];
  };

  Adapter.prototype._buildShape = function (obj) {
    var PIXI = global.PIXI;
    var g = new PIXI.Graphics();
    // Never zero: a hairline box would turn a thin rule into an invisible object.
    var pw = Math.max(1, num(obj.w, 0) * this.W);
    var ph = Math.max(1, num(obj.h, 0) * this.H);
    this._drawShape(g, obj, pw, ph, colour(obj.fill || obj.stroke, 0xffffff));
    g.pivot.set(pw / 2, ph / 2);
    g.x = num(obj.x, 0) * this.W + pw / 2;
    g.y = num(obj.y, 0) * this.H + ph / 2;
    return g;
  };

  /* Graphic elements: icons / decorative accents / callout art.  Drawn from the
   * same vector vocabulary so each one stays an independent, editable object. */
  Adapter.prototype._buildGraphic = function (obj) {
    var PIXI = global.PIXI;
    var g = new PIXI.Graphics();
    var pw = Math.max(1, num(obj.w, 0) * this.W);
    var ph = Math.max(1, num(obj.h, 0) * this.H);
    this._drawGraphic(g, obj, pw, ph);
    g.pivot.set(pw / 2, ph / 2);
    g.x = num(obj.x, 0) * this.W + pw / 2;
    g.y = num(obj.y, 0) * this.H + ph / 2;
    return g;
  };

  Adapter.prototype._drawGraphic = function (g, obj, pw, ph) {
    var fill = colour(obj.fill || obj.stroke, 0xffffff);
    var stroke = obj.stroke ? colour(obj.stroke, fill) : null;
    var sw = Math.max(0, num(obj.strokeWidth, 0)) || Math.max(2, Math.min(pw, ph) * 0.08);
    var kind = obj.graphic || "icon";
    var cx = pw / 2, cy = ph / 2;
    if (kind === "arrow" || kind === "arrowRight") {
      g.lineStyle(sw, stroke || fill, 1);
      g.moveTo(0, cy).lineTo(pw * 0.78, cy);
      g.moveTo(pw * 0.62, cy - ph * 0.3).lineTo(pw * 0.9, cy).lineTo(pw * 0.62, cy + ph * 0.3);
    } else if (kind === "arrowLeft") {
      g.lineStyle(sw, stroke || fill, 1);
      g.moveTo(pw, cy).lineTo(pw * 0.22, cy);
      g.moveTo(pw * 0.38, cy - ph * 0.3).lineTo(pw * 0.1, cy).lineTo(pw * 0.38, cy + ph * 0.3);
    } else if (kind === "arrowUp" || kind === "arrowDown") {
      var up = kind === "arrowUp";
      g.lineStyle(sw, stroke || fill, 1);
      g.moveTo(cx, up ? ph : 0).lineTo(cx, up ? ph * 0.22 : ph * 0.78);
      g.moveTo(cx - pw * 0.3, up ? ph * 0.38 : ph * 0.62)
        .lineTo(cx, up ? ph * 0.1 : ph * 0.9)
        .lineTo(cx + pw * 0.3, up ? ph * 0.38 : ph * 0.62);
    } else if (kind === "chevron") {
      g.lineStyle(sw, stroke || fill, 1);
      g.moveTo(pw * 0.3, ph * 0.15).lineTo(pw * 0.7, cy).lineTo(pw * 0.3, ph * 0.85);
    } else if (kind === "play") {
      g.beginFill(fill, 1);
      g.drawPolygon([pw * 0.25, ph * 0.12, pw * 0.88, cy, pw * 0.25, ph * 0.88]);
      g.endFill();
    } else if (kind === "check") {
      g.lineStyle(sw, stroke || fill, 1);
      g.moveTo(pw * 0.12, ph * 0.52).lineTo(pw * 0.4, ph * 0.82).lineTo(pw * 0.9, ph * 0.2);
    } else if (kind === "cross") {
      g.lineStyle(sw, stroke || fill, 1);
      g.moveTo(pw * 0.15, ph * 0.15).lineTo(pw * 0.85, ph * 0.85);
      g.moveTo(pw * 0.85, ph * 0.15).lineTo(pw * 0.15, ph * 0.85);
    } else if (kind === "plus" || kind === "minus") {
      g.lineStyle(sw, stroke || fill, 1);
      g.moveTo(pw * 0.1, cy).lineTo(pw * 0.9, cy);
      if (kind === "plus") { g.moveTo(cx, ph * 0.1).lineTo(cx, ph * 0.9); }
    } else if (kind === "sparkle" || kind === "burst" || kind === "star") {
      g.beginFill(fill, 1);
      g.drawPolygon(this._star(0, 0, pw, ph, kind === "star" ? 5 : 4));
      g.endFill();
    } else if (kind === "circle" || kind === "dot") {
      g.beginFill(fill, 1);
      g.drawCircle(cx, cy, Math.min(pw, ph) / 2);
      g.endFill();
    } else if (kind === "square") {
      g.beginFill(fill, 1);
      g.drawRoundedRect(0, 0, pw, ph, num(obj.radius, 0));
      g.endFill();
    } else if (kind === "hexagon" || kind === "ring") {
      if (kind === "ring") {
        g.lineStyle(sw, stroke || fill, 1);
        g.drawEllipse(cx, cy, Math.max(1, pw / 2 - sw / 2), Math.max(1, ph / 2 - sw / 2));
      } else {
        g.beginFill(fill, 1);
        g.drawPolygon(this._polygon(0, 0, pw, ph, 6));
        g.endFill();
      }
    } else if (kind === "line") {
      g.lineStyle(sw, stroke || fill, 1);
      g.moveTo(0, cy).lineTo(pw, cy);
    } else if (kind === "zigzag" || kind === "wave") {
      g.lineStyle(sw, stroke || fill, 1);
      var steps = 6;
      for (var i = 0; i <= steps; i++) {
        var x = pw * i / steps;
        var y = kind === "wave" ? cy + Math.sin(i / steps * Math.PI * 2) * ph * 0.35
          : (i % 2 ? ph * 0.2 : ph * 0.8);
        if (i === 0) { g.moveTo(x, y); } else { g.lineTo(x, y); }
      }
    } else if (kind === "frame") {
      g.lineStyle(sw, stroke || fill, 1);
      g.drawRoundedRect(sw / 2, sw / 2, Math.max(1, pw - sw), Math.max(1, ph - sw), num(obj.radius, 0));
    } else if (kind === "grid") {
      g.lineStyle(Math.max(1, sw * 0.4), stroke || fill, 0.7);
      for (var k = 1; k < 4; k++) {
        g.moveTo(pw * k / 4, 0).lineTo(pw * k / 4, ph);
        g.moveTo(0, ph * k / 4).lineTo(pw, ph * k / 4);
      }
    } else {
      // Generic icon: a rounded plate with a read glyph.
      g.beginFill(fill, 0.16);
      g.drawRoundedRect(0, 0, pw, ph, Math.min(pw, ph) * 0.22);
      g.endFill();
      g.lineStyle(sw * 0.7, stroke || fill, 1);
      g.drawRoundedRect(0, 0, pw, ph, Math.min(pw, ph) * 0.22);
      g.beginFill(fill, 1);
      g.drawCircle(cx, cy, Math.min(pw, ph) * 0.22);
      g.endFill();
    }
  };

  // -------------------------------------------------------------- effects
  /* Decorative glow, only when the object asks for it ("effects": ["glow"]).
   * Effects are authored, not invented: an object renders exactly what the
   * scene document says. */
  Adapter.prototype._applyEffects = function (record) {
    var PIXI = global.PIXI, obj = record.obj;
    if (obj.type !== "shape" && obj.type !== "graphic") { return; }
    var effects = obj.effects || [];
    if (effects.indexOf("glow") < 0 && effects.indexOf("blur") < 0) { return; }
    var pw = Math.max(1, num(obj.w, 0) * this.W);
    var ph = Math.max(1, num(obj.h, 0) * this.H);
    var g = new PIXI.Graphics();
    var light = colour(obj.stroke || obj.fill || obj.color, 0xffffff);
    for (var layer = 0; layer < 2; layer++) {
      var grow = layer * 7;
      g.beginFill(light, layer === 0 ? 0.4 : 0.2);
      if (obj.shape === "ellipse" || obj.shape === "circle" || obj.graphic === "circle") {
        g.drawEllipse(pw / 2, ph / 2, pw / 2 + grow, ph / 2 + grow);
      } else {
        g.drawRoundedRect(-grow, -grow, pw + grow * 2, ph + grow * 2, num(obj.radius, 0) + grow);
      }
      g.endFill();
    }
    g.pivot.set(pw / 2, ph / 2);
    g.position.copyFrom(record.node.position);
    g.alpha = 0.55;
    g.blendMode = PIXI.BLEND_MODES.ADD;
    var blur = new PIXI.BlurFilter(14);
    blur.quality = 2;
    g.filters = [blur];
    record.node.parent.addChildAt(g, Math.max(0, record.node.parent.getChildIndex(record.node)));
    record.glow.push(g);
    record.glowFilters = [blur];
  };

  Adapter.prototype._syncGlow = function (record) {
    (record.glow || []).forEach(function (g) {
      g.position.copyFrom(record.node.position);
      g.scale.copyFrom(record.node.scale);
      g.rotation = record.node.rotation;
    });
    if (record.glowAlpha != null) {
      (record.glow || []).forEach(function (g) { g.alpha = record.glowAlpha; });
    }
  };

  // ------------------------------------------------------------ animation
  /* Reset every animated value to the authored value, then evaluate the object's
   * own tracks for the frame.  Every frame is derived purely from t. */
  Adapter.prototype.resetToBase = function () {
    var self = this;
    this.records.forEach(function (record) {
      var node = record.node, base = record.base, obj = record.obj;
      if (!node) { return; }
      node.x = base.x;
      node.y = base.y;
      node.rotation = 0;
      node.alpha = base.alpha;
      var scale = num(obj.scale, 1);
      node.scale.set(scale, scale);
      if (obj.type === "text" && node.style) {
        node.style.fill = colour(obj.color, 0xffffff);
        node.text = str(obj.text, "");
      } else if (record.type === "shape" || record.type === "graphic") {
        self._redraw(record, base.pw, base.ph);
      }
      self._syncGlow(record);
    });
  };

  Adapter.prototype._ease = function (name) {
    var E = {
      none: function (t) { return t; },
      linear: function (t) { return t; },
      "power1.out": function (t) { return 1 - Math.pow(1 - t, 2); },
      "power2.out": function (t) { return 1 - Math.pow(1 - t, 3); },
      "power3.out": function (t) { return 1 - Math.pow(1 - t, 4); },
      "power4.out": function (t) { return 1 - Math.pow(1 - t, 5); },
      "power1.in": function (t) { return t * t; },
      "power2.in": function (t) { return t * t * t; },
      "power3.in": function (t) { return t * t * t * t; },
      "power1.inOut": function (t) { return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2; },
      "power2.inOut": function (t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; },
      "power3.inOut": function (t) { return t < 0.5 ? 8 * t * t * t * t : 1 - Math.pow(-2 * t + 2, 4) / 2; },
      "sine.in": function (t) { return 1 - Math.cos(t * Math.PI / 2); },
      "sine.out": function (t) { return Math.sin(t * Math.PI / 2); },
      "sine.inOut": function (t) { return -(Math.cos(Math.PI * t) - 1) / 2; },
      "expo.out": function (t) { return t >= 1 ? 1 : 1 - Math.pow(2, -10 * t); },
      "expo.in": function (t) { return t <= 0 ? 0 : Math.pow(2, 10 * t - 10); },
      "circ.out": function (t) { return Math.sqrt(1 - Math.pow(t - 1, 2)); },
      "back.out": function (t) {
        var c = 1.70158;
        return 1 + (c + 1) * Math.pow(t - 1, 3) + c * Math.pow(t - 1, 2);
      },
      "back.inOut": function (t) {
        var c = 1.70158 * 1.525;
        return t < 0.5
          ? (Math.pow(2 * t, 2) * ((c + 1) * 2 * t - c)) / 2
          : (Math.pow(2 * t - 2, 2) * ((c + 1) * (t * 2 - 2) + c) + 2) / 2;
      },
      "elastic.out": function (t) {
        if (t <= 0 || t >= 1) { return t; }
        return Math.pow(2, -10 * t) * Math.sin((t * 10 - 0.75) * (2 * Math.PI / 3)) + 1;
      }
    };
    return E[name] || E["power2.out"];
  };

  function lerpValue(from, to, progress) {
    if (typeof from === "string" || typeof to === "string") {
      var a = colour(from, 0), b = colour(to, 0);
      var ar = (a >> 16) & 255, ag = (a >> 8) & 255, ab = a & 255;
      var br = (b >> 16) & 255, bg = (b >> 8) & 255, bb = b & 255;
      var r = Math.round(ar + (br - ar) * progress);
      var g = Math.round(ag + (bg - ag) * progress);
      var bl = Math.round(ab + (bb - ab) * progress);
      return (r << 16) | (g << 8) | bl;
    }
    return from + (to - from) * progress;
  }

  Adapter.prototype._animateTrack = function (record, track, local) {
    var obj = record.obj, node = record.node, base = record.base;
    var start = num(track.start, 0);
    var duration = Math.max(0.001, num(track.duration, 0.8));
    var elapsed = local - start;
    var isColour = (track.property === "color");
    // Before a track starts: the authored value (or its explicit 'from').
    var authored = {
      x: base.authX, y: base.authY, opacity: base.alpha,
      scale: base.authScale, rotation: base.authRotation,
      w: base.authW, h: base.authH, color: base.authColour
    };
    var from = track.from === undefined ? authored[track.property] : track.from;
    if (elapsed < 0) {
      // Hold the authored value; only an explicit 'from' pre-rolls the track.
      if (track.from === undefined) { return; }
      this._applyAnimated(record, track.property, isColour ? colour(from, 0xffffff) : from, 0);
      return;
    }
    var progress = clamp(elapsed / duration, 0, 1);
    var eased = this._ease(track.ease)(progress);
    var value = lerpValue(from, track.to, eased);
    if (progress >= 1) {
      // A finished geometry/colour track defines the object's settled state: the
      // document keeps that value, so the Control Panel shows what is rendered.
      if (track.property === "w" || track.property === "h") {
        obj[track.property] = Math.round(num(value, 0) * 100000) / 100000;
      } else if (track.property === "color" && typeof value === "string") {
        if (record.type === "text") { obj.color = value; } else { obj.fill = value; }
      }
    }
    this._applyAnimated(record, track.property, value, eased);
  };

  /* Apply one animated value.  The DOCUMENT keeps its authored values (that is
   * what the editor shows and saves); only the display node is animated, with
   * absolute normalized coordinates converted to a page-pixel offset. */
  Adapter.prototype._applyAnimated = function (record, prop, value, eased) {
    var obj = record.obj, node = record.node, base = record.base;
    if (prop === "x") {
      node.x = value * this.W + (base.anchorX - num(obj.x, 0) * this.W);
    } else if (prop === "y") {
      node.y = value * this.H + (base.anchorY - num(obj.y, 0) * this.H);
    } else if (prop === "w" || prop === "h") {
      var nw = (prop === "w" ? value : num(obj.w, 0)) * this.W;
      var nh = (prop === "h" ? value : num(obj.h, 0)) * this.H;
      nw = Math.max(1, nw); nh = Math.max(1, nh);
      this._redraw(record, nw, nh);
      node.pivot.set(nw / 2, nh / 2);
      node.x = base.anchorX; node.y = base.anchorY;
    } else if (prop === "scale") {
      node.scale.set(value, value);
    } else if (prop === "rotation") {
      node.rotation = value * Math.PI / 180;
    } else if (prop === "opacity") {
      node.alpha = value;
      record.glowAlpha = value;
    } else if (prop === "color") {
      var fill = typeof value === "number" ? value : colour(value, 0xffffff);
      if (record.type === "text" && node.style) {
        node.style.fill = fill;
      } else if (record.type === "shape" || record.type === "graphic") {
        this._redraw(record, base.pw, base.ph, fill);
      }
    }
  };

  /* Redraw one vector object from its own document properties (never a generic
   * rounded rectangle: a graphic keeps its glyph, a shape keeps its geometry). */
  Adapter.prototype._redraw = function (record, pw, ph, fillColour) {
    var obj = record.obj, node = record.node;
    if (!node) { return; }
    var previous = obj.fill;
    if (fillColour != null && record.type !== "text") { obj.fill = fillColour; }
    node.clear();
    if (record.type === "graphic") {
      this._drawGraphic(node, obj, Math.max(1, pw), Math.max(1, ph));
    } else {
      this._drawShape(node, obj, Math.max(1, pw), Math.max(1, ph),
                      colour(obj.fill || obj.stroke, 0xffffff));
    }
    if (fillColour != null) { obj.fill = previous; }
  };

  Adapter.prototype.animate = function (time) {
    var self = this;
    var index = 0;
    for (var i = 0; i < this.spec.scenes.length; i++) {
      index = i;
      if (time < this.spec.scenes[i].start + this.spec.scenes[i].duration) { break; }
    }
    var scene = this.spec.scenes[index];
    if (!scene) { return; }
    var local = Math.max(0, time - scene.start);
    this.records.forEach(function (record) {
      if (record.scene !== scene) { return; }
      var obj = record.obj;
      if (obj.type === "group") { return; }
      var tracks = obj.animation || [];
      for (var t = 0; t < tracks.length; t++) {
        self._animateTrack(record, tracks[t], local);
      }
      self._syncGlow(record);
    });
    this.activeIndex = index;
    // Selection/hover outlines follow the animated frame, never a stale box.
    this.drawOverlay();
  };

  // --------------------------------------------------------------- overlay
  Adapter.prototype.drawOverlay = function () {
    var canvas = this.overlay, ctx = this.overlayContext;
    if (!canvas || !ctx) { return; }
    ctx.clearRect(0, 0, this.W, this.H);
    if (!this.editorOverlayEnabled) { return; }
    var stageRect = this.stage.getBoundingClientRect();
    var hostRect = this.overlay.parentElement.getBoundingClientRect();
    this.overlay.style.left = (stageRect.left - hostRect.left) + "px";
    this.overlay.style.top = (stageRect.top - hostRect.top) + "px";
    this.overlay.style.width = stageRect.width + "px";
    this.overlay.style.height = stageRect.height + "px";
    var self = this;
    [["hover", "#7fb2ff", 2], ["selection", "#4f8cff", 3]].forEach(function (entry) {
      var id = entry[0] === "hover" ? self.hovered : self.selection;
      // The selection outline already covers its own hover state.
      if (!id || (entry[0] === "hover" && id === self.selection)) { return; }
      var record = self.byId[id];
      if (!record) { return; }
      var box = self._box(record);
      ctx.strokeStyle = entry[1];
      ctx.globalAlpha = 0.95;
      ctx.lineWidth = entry[2];
      ctx.strokeRect(box.x * self.W - 1, box.y * self.H - 1,
        Math.max(1, box.w * self.W) + 2, Math.max(1, box.h * self.H) + 2);
    });
    ctx.globalAlpha = 1;
  };

  Adapter.prototype.setEditorOverlay = function (enabled) {
    this.editorOverlayEnabled = !!enabled;
    this.overlay.style.display = this.editorOverlayEnabled ? "block" : "none";
    this.overlay.style.visibility = this.editorOverlayEnabled ? "visible" : "hidden";
    this.drawOverlay();
    return this.editorOverlayEnabled;
  };

  /* On-screen box of an object, normalized to the canvas.  The document box is
   * the authored size; the measured Pixi node is the *animated* size, and the
   * larger of the two is used so a scaled-up or re-wrapped object stays
   * selectable.  ``obj.x``/``obj.y`` already reflect the current frame. */
  Adapter.prototype._box = function (record) {
    var obj = record.obj, node = record.node, base = record.base || {};
    var x = num(obj.x, 0), y = num(obj.y, 0);
    var w = Math.max(0.004, num(obj.w, base.pw ? base.pw / this.W : 0));
    var h = Math.max(0.004, num(obj.h, base.ph ? base.ph / this.H : 0));
    if (node && record.type === "text") {
      // Text is drawn from its anchor; the measured node is the truth for the box,
      // so the outline hugs the rendered glyphs instead of the authored column.
      var measuredW = num(node.width, 0) / this.W;
      var measuredH = num(node.height, 0) / this.H;
      w = Math.max(0.004, Math.min(1, measuredW));
      h = Math.max(0.004, Math.min(1, measuredH));
      // node.x is the anchor: centre/right anchors sit inside the authored box.
      x = num(node.x, 0) / this.W - (obj.align === "center" ? w / 2
                                    : (obj.align === "right" ? w : 0));
      y = num(node.y, 0) / this.H;
    } else if (node && (record.type === "shape" || record.type === "graphic")) {
      var sx = Math.abs(num(node.scale && node.scale.x, 1)) || 1;
      var sy = Math.abs(num(node.scale && node.scale.y, 1)) || 1;
      w = Math.min(1, w * sx);
      h = Math.min(1, h * sy);
      x = x + (num(obj.w, 0) - w) / 2;
      y = y + (num(obj.h, 0) - h) / 2;
    }
    return { x: x, y: y, w: w, h: h };
  };

  Adapter.prototype.objectRect = function (id) {
    var record = this.byId[id];
    if (!record) { return null; }
    return this._box(record);
  };

  Adapter.prototype.setSelection = function (id) {
    this.selection = id || null;
    this.drawOverlay();
    return this.selection;
  };

  Adapter.prototype.setHover = function (id) {
    this.hovered = id || null;
    this.drawOverlay();
    return this.hovered;
  };

  Adapter.prototype.hitTest = function (nx, ny) {
    var self = this;
    var scene = this.spec.scenes[this.activeIndex == null ? 0 : this.activeIndex];
    if (!scene) { return null; }
    var hits = this.records.filter(function (record) {
      if (record.scene !== scene) { return false; }
      var obj = record.obj;
      if (obj.visible === false || (record.node && !record.node.visible)) { return false; }
      // Hidden until their animation starts: ignore for hit testing too.
      var box = self._box(record);
      return nx >= box.x && nx <= box.x + box.w && ny >= box.y && ny <= box.y + box.h;
    });
    if (!hits.length) { return null; }
    hits.sort(function (a, b) {
      return num(b.obj.layer, 0) - num(a.obj.layer, 0);
    });
    return hits[0].obj.id;
  };

  Adapter.prototype.objects = function () {
    var self = this;
    var out = [];
    this.spec.scenes.forEach(function (scene, index) {
      (scene.objects || []).forEach(function walk(obj) {
        if (obj.type === "group") {
          (obj.children || []).forEach(walk);
          out.push({ id: obj.id, type: "group", name: obj.name, scene: index });
          return;
        }
        out.push({
          id: obj.id, type: obj.type, name: obj.name, scene: index,
          text: obj.text, visible: obj.visible !== false, layer: num(obj.layer, 0),
          animationCount: (obj.animation || []).length,
          // Visual properties the Control Panel edits: without these the panel
          // could only show empty fields instead of the object's real values.
          x: num(obj.x, 0), y: num(obj.y, 0), w: num(obj.w, 0), h: num(obj.h, 0),
          rotation: num(obj.rotation, 0), scale: num(obj.scale, 1),
          opacity: num(obj.opacity, 1),
          color: obj.color || "", fill: obj.fill || "", stroke: obj.stroke || "",
          strokeWidth: num(obj.strokeWidth, 0),
          font: obj.font || "", fontSize: num(obj.fontSize, 0.05),
          weight: obj.weight || "", align: obj.align || "",
          shape: obj.shape || "", graphic: obj.graphic || "",
          start: num(obj.start, 0), end: num(obj.end, 0)
        });
      });
    });
    return out;
  };

  Adapter.prototype.sceneBackground = function (index) {
    var scene = this.spec.scenes[index];
    return scene ? scene.background : null;
  };

  Adapter.prototype.paintBackground = function (index) {
    var scene = this.spec.scenes[index];
    if (!scene) { return; }
    delete this.painter.sprites["bg-" + index];
    this.painter.paint(this.sceneRoots[index], scene.background, "bg-" + index);
    this._buildSceneBackground(index);
  };

  // ---------------------------------------------------------------- render
  Adapter.prototype.showScene = function (index) {
    this.sceneRoots.forEach(function (root, i) { root.visible = i === index; });
    var scene = this.spec.scenes[index];
    if (scene && this.painter) {
      var transparent = this._transparentScene(scene);
      this.stage.style.background = transparent ? "transparent" : this.painter.css(scene.background);
      if (this.app && this.app.renderer && this.app.renderer.background) {
        this.app.renderer.background.alpha = transparent ? 0 : 1;
        if (!transparent) {
          this.app.renderer.background.color = this.painter.colour(scene.background);
        }
      }
    }
    // Selection belongs to the scene that is visible: a box left over from a
    // previous scene would float over unrelated content.
    if (this.selection) {
      var record = this.byId[this.selection];
      if (!record || record.scene !== scene) {
        this.selection = null;
        this.hovered = null;
      }
    }
  };

  Adapter.prototype.setRenderScale = function (scale) {
    var s = clamp(num(scale, 1), 0.05, 1);
    if (this._scale === s) { return; }
    this._scale = s;
    var renderer = this.app && this.app.renderer;
    if (renderer && renderer.resize) {
      renderer.resize(this.W, this.H);
      if (renderer.resolution !== undefined) { renderer.resolution = s; renderer.resize(this.W, this.H); }
    }
    if (this.overlay) {
      this.overlay.width = this.W;
      this.overlay.height = this.H;
    }
    this.canvas.style.width = this.W + "px";
    this.canvas.style.height = this.H + "px";
    this.app.stage.scale.set(1, 1);
  };

  Adapter.prototype.render = function () {
    if (this.app && this.app.renderer) { this.app.renderer.render(this.app.stage); }
  };

  Adapter.prototype.destroy = function () {
    this.records.forEach(function (r) {
      try { r.node.destroy({ children: true }); } catch (e) { }
      (r.glow || []).forEach(function (g) { try { g.destroy(); } catch (e) { } });
    });
    this.records = [];
    if (this.painter) { this.painter.destroy(); }
    try { if (this.app) { this.app.destroy(true, { children: true, texture: false }); } } catch (e) { }
    if (this.overlay && this.overlay.parentNode) { this.overlay.parentNode.removeChild(this.overlay); }
    if (this.sourceVideo && this.sourceVideo.parentNode) {
      this.sourceVideo.parentNode.removeChild(this.sourceVideo);
      try { this.sourceVideo.removeAttribute("src"); this.sourceVideo.load(); } catch (e) { }
    }
    this.sourceVideo = null;
    this.overlay = null;
    this.overlayContext = null;
    this.app = null;
  };

  // ------------------------------------------------------------------ boot
  var current = null;

  function createRuntime(doc, options) {
    var opts = options || {};
    if (!doc || !doc.scenes) { throw new Error("Invalid scene document"); }
    var W = num(doc.canvas && doc.canvas.width, 1920);
    var H = num(doc.canvas && doc.canvas.height, 1080);
    var spec = {
      version: num(doc.version, 1),
      kind: doc.kind || "editable_scene_objects",
      renderer: doc.renderer || "pixi2d",
      canvas: { width: W, height: H },
      scenes: doc.scenes,
      duration: num(doc.duration, 1) || 1,
      fps: num(doc.fps, 30) || 30,
      background: doc.background || "#0b0f16",
      palette: doc.palette || {},
      source: doc.source && doc.source.src ? doc.source : null
    };
    var adapter = new Adapter(spec);
    var state = { time: 0, playing: false, raf: 0, startedAt: 0 };

    function activeSceneIndex(t) {
      var scenes = spec.scenes;
      for (var i = 0; i < scenes.length; i++) {
        if (t < scenes[i].start + scenes[i].duration) { return i; }
      }
      return scenes.length - 1;
    }

    var duration = num(doc.duration, 1) || 1;

    function draw(t) {
      var time = clamp(num(t, 0), 0, duration);
      var index = activeSceneIndex(time);
      adapter.activeIndex = index;
      adapter.resetToBase();
      adapter.showScene(index);
      adapter.animate(time);
      adapter.syncSource(time);
      adapter.render();
      state.time = time;
    }

    var api = {
      duration: duration,
      fps: num(doc.fps, 30),
      width: W,
      height: H,
      scenes: spec.scenes.map(function (s) {
        return { name: s.name, start: s.start, end: s.start + s.duration };
      }),
      engine: "pixi2d",
      seek: function (t) { draw(t); return state.time; },
      renderFrame: function (t) { draw(t); return state.time; },
      play: function () {
        if (state.playing) { return; }
        state.playing = true;
        state.startedAt = performance.now() - state.time * 1000;
        var tick = function (now) {
          if (!state.playing) { return; }
          var t = ((now - state.startedAt) / 1000) % duration;
          draw(t);
          state.raf = requestAnimationFrame(tick);
        };
        state.raf = requestAnimationFrame(tick);
      },
      pause: function () {
        state.playing = false;
        if (state.raf) { cancelAnimationFrame(state.raf); state.raf = 0; }
      },
      time: function () { return state.time; },
      setPreviewScale: function (scale) {
        adapter.setRenderScale(scale);
        draw(state.time);
        return scale;
      },
      destroy: function () {
        api.pause();
        adapter.destroy();
        if (current === api) { current = null; }
      }
    };
    api.__adapter = adapter;
    global.MotionForge = api;
    draw(opts.startTime || 0);
    return api;
  }

  function boot(doc, options) {
    if (current && current.destroy) { try { current.destroy(); } catch (e) { } }
    current = createRuntime(doc, options);
    return current;
  }

  // ----------------------------------------------------------- editor API
  function adapterOf() {
    return current && current.__adapter;
  }

  /* Repaint the current frame so every edit is visible immediately. */
  function refreshEditor() {
    if (current) { current.seek(current.time()); }
  }

  /* The live scene document: exactly what is rendered and what gets saved. */
  function serializeDocument() {
    var adapter = adapterOf();
    if (!adapter) { return null; }
    var spec = adapter.spec;
    return {
      version: num(spec.version, 1),
      kind: spec.kind || "editable_scene_objects",
      renderer: spec.renderer || "pixi2d",
      canvas: { width: spec.canvas.width, height: spec.canvas.height },
      duration: num(spec.duration, current ? current.duration : 1) || 1,
      fps: num(spec.fps, current ? current.fps : 30) || 30,
      background: spec.background || "#0b0f16",
      palette: spec.palette || {},
      source: spec.source || null,
      scenes: spec.scenes
    };
  }

  // ---------------------------------------------------------- source media
  /* Voiceover to Motion: the original footage is an overlay layer that the
   * deterministic clock seeks frame by frame.  The stage background already
   * holds the footage, so it is only read (never played, never modified). */
  Adapter.prototype.setSourceDim = function (dim) {
    if (!this.sourceVideo) { return false; }
    var alpha = dim === false ? 0 : (dim === true ? 1 : clamp(num(dim, 0), 0, 1));
    this.sourceVideo.style.opacity = String(alpha);
    return true;
  };

  Adapter.prototype.sourceReady = function () {
    var media = this.sourceVideo;
    if (!media) { return true; }
    try { return media.readyState >= 2; } catch (e) { return false; }
  };

  MF.boot = boot;
  MF.version = "1.0";

  MF.setSourceDim = function (dim) {
    var adapter = adapterOf();
    return adapter ? adapter.setSourceDim(dim) : false;
  };

  MF.sourceReady = function () {
    var adapter = adapterOf();
    return adapter ? adapter.sourceReady() : true;
  };

  MF.setDocument = function (doc) { return boot(doc, { startTime: 0 }); };
  MF.replaceDocument = MF.setDocument;

  MF.applyDocument = function (doc) {
    // Update in place (keeps the current playhead) - used by the editor for
    // structure changes (add/delete/reorder) and live layer toggles.
    var adapter = adapterOf();
    if (!adapter) { return boot(doc, { startTime: 0 }); }
    var time = current.time();
    adapter.spec.scenes = doc.scenes;
    adapter.spec.canvas = { width: num(doc.canvas.width, adapter.W), height: num(doc.canvas.height, adapter.H) };
    adapter.spec.duration = num(doc.duration, adapter.spec.duration);
    adapter.spec.fps = num(doc.fps, adapter.spec.fps);
    adapter.spec.background = doc.background || adapter.spec.background;
    adapter.spec.source = (doc.source && doc.source.src) ? doc.source : null;
    if (!adapter.spec.source) {
      if (adapter.sourceVideo && adapter.sourceVideo.parentNode) {
        adapter.sourceVideo.parentNode.removeChild(adapter.sourceVideo);
        try { adapter.sourceVideo.removeAttribute("src"); adapter.sourceVideo.load(); } catch (e) { }
      }
      adapter.sourceVideo = null;
    } else if (!adapter.sourceVideo || adapter.sourceVideo.getAttribute("src") !== adapter.spec.source.src) {
      if (adapter.sourceVideo && adapter.sourceVideo.parentNode) {
        adapter.sourceVideo.parentNode.removeChild(adapter.sourceVideo);
      }
      adapter.sourceVideo = null;
      adapter._initSourceMedia(adapter.spec.source);
    }
    current.duration = num(doc.duration, current.duration);
    current.fps = num(doc.fps, current.fps);
    adapter.build();
    current.seek(Math.min(time, current.duration));
    return current;
  };

  MF.setOverlayOnly = function (enabled) {
    var adapter = adapterOf();
    if (!adapter) { return false; }
    adapter._overlayOnly = !!enabled;
    if (adapter.sourceVideo) {
      adapter.sourceVideo.style.display = adapter._overlayOnly ? "none" : "block";
      adapter.sourceVideo.style.visibility = adapter._overlayOnly ? "hidden" : "visible";
    }
    adapter.build();
    refreshEditor();
    return adapter._overlayOnly;
  };

  /* Live property edit: paint one object from new properties without rebuilding
   * the tree, then re-render the current frame so the preview is immediate. */
  MF.updateObject = function (id, props) {
    var adapter = adapterOf();
    if (!adapter) { return null; }
    var record = adapter.byId[id];
    if (!record) { return null; }
    props = props || {};
    var obj = record.obj;
    var restyle = false;
    Object.keys(props).forEach(function (key) {
      // Animation tracks are data only: they are read every frame, so an edit
      // never needs to rebuild the object.
      if (key === "animation") { obj.animation = Array.isArray(props[key]) ? props[key] : []; return; }
      if (key === "children") { return; }
      if (key === "visible") { obj.visible = !!props[key]; record.node.visible = obj.visible; return; }
      if (key === "x" || key === "y" || key === "w" || key === "h" || key === "scale" ||
        key === "rotation" || key === "opacity" || key === "color" || key === "fill" ||
        key === "stroke" || key === "strokeWidth" || key === "radius" || key === "shape" ||
        key === "graphic" || key === "text" || key === "font" || key === "fontSize" ||
        key === "weight" || key === "align" || key === "letterSpacing" || key === "lineHeight" ||
        key === "points" || key === "layer") {
        obj[key] = props[key];
        restyle = true;
      } else {
        obj[key] = props[key];
      }
    });
    if (restyle) {
      // Rebuild just this object's display node in place.
      var parent = record.node.parent;
      var index = parent ? parent.getChildIndex(record.node) : 0;
      (record.glow || []).forEach(function (g) { try { g.destroy(); } catch (e) { } });
      record.glow = [];
      try { record.node.destroy({ children: true }); } catch (e) { }
      var rebuilt = adapter._buildObjectInto(obj, record);
      if (rebuilt && parent) {
        parent.addChildAt(rebuilt, Math.min(index, parent.children.length));
        record.node = rebuilt;
        rebuilt.zIndex = num(obj.layer, 0);
      }
      adapter._applyEffects(record);
    }
    refreshEditor();
    return obj;
  };

  /* `_buildObjectInto` builds a fresh node for an existing record (edit path). */
  Adapter.prototype._buildObjectInto = function (obj, record) {
    var node = null;
    if (obj.type === "text") { node = this._buildText(obj); }
    else if (obj.type === "shape") { node = this._buildShape(obj); }
    else if (obj.type === "graphic") { node = this._buildGraphic(obj); }
    if (!node) { return null; }
    node.alpha = num(obj.opacity, 1);
    node.visible = obj.visible !== false;
    record.base = this._baseFor(obj);
    return node;
  };

  MF.removeObject = function (id) {
    var adapter = adapterOf();
    if (!adapter) { return false; }
    var record = adapter.byId[id];
    if (!record) { return false; }
    // Remove from the document (scene objects or a group's children).
    var removed = false;
    function removeFrom(list) {
      for (var i = 0; i < list.length; i++) {
        if (list[i].id === id) { list.splice(i, 1); return true; }
        if (list[i].children && removeFrom(list[i].children)) { return true; }
      }
      return false;
    }
    adapter.spec.scenes.forEach(function (scene) {
      if (!removed && removeFrom(scene.objects || [])) { removed = true; }
    });
    if (!removed) { return false; }
    try { record.node.destroy({ children: true }); } catch (e) { }
    (record.glow || []).forEach(function (g) { try { g.destroy(); } catch (e) { } });
    adapter.records = adapter.records.filter(function (r) { return r !== record; });
    delete adapter.byId[id];
    if (adapter.selection === id) { adapter.selection = null; }
    if (adapter.hovered === id) { adapter.hovered = null; }
    refreshEditor();
    return true;
  };

  MF.setBackground = function (sceneIndex, props) {
    var adapter = adapterOf();
    if (!adapter) { return null; }
    var scene = adapter.spec.scenes[sceneIndex];
    if (!scene) { return null; }
    Object.keys(props || {}).forEach(function (key) {
      scene.background[key] = props[key];
    });
    adapter.paintBackground(sceneIndex);
    refreshEditor();
    return scene.background;
  };

  MF.select = function (id) {
    var adapter = adapterOf();
    return adapter ? adapter.setSelection(id) : null;
  };

  MF.hover = function (id) {
    var adapter = adapterOf();
    return adapter ? adapter.setHover(id) : null;
  };

  // Editor-only visual layer. FrameRenderer disables this before capture; it is
  // not part of the Pixi scene and is never baked into animation pixels.
  MF.setEditorOverlay = function (enabled) {
    var adapter = adapterOf();
    return adapter ? adapter.setEditorOverlay(enabled) : false;
  };

  MF.hitTest = function (x, y) {
    var adapter = adapterOf();
    return adapter ? adapter.hitTest(x, y) : null;
  };

  MF.objects = function () {
    var adapter = adapterOf();
    return adapter ? adapter.objects() : [];
  };

  MF.objectRect = function (id) {
    var adapter = adapterOf();
    return adapter ? adapter.objectRect(id) : null;
  };

  MF.background = function (sceneIndex) {
    var adapter = adapterOf();
    return adapter ? adapter.sceneBackground(sceneIndex) : null;
  };

  MF.document = function () { return serializeDocument(); };

  MF.invalidate = function () { refreshEditor(); return true; };
  MF.adapter = function () { return adapterOf(); };
})(typeof window !== "undefined" ? window : this);
