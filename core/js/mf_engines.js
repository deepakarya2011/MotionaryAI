/* MotionForge multi-engine runtime.
 *
 * Interprets a validated scene specification (motionforge.scene.json) with
 *   PixiJS  - 2D motion graphics
 *   Three.js - 3D scenes
 *   GSAP    - one deterministic timeline that drives both
 *
 * Contract with the desktop app (unchanged from the legacy projects):
 *   window.MotionForge = {duration, fps, width, height, scenes, seek, renderFrame,
 *                         play, pause, time}
 * seek(t) must fully derive the frame from t: the timeline is paused and seeked,
 * then the renderer draws exactly once.  Nothing depends on wall-clock time, so
 * preview seeking, export capture and repeated renders agree.
 *
 * Coordinates in the spec are normalized 0..1 of the OUTPUT canvas.  The canvas
 * size never comes from the browser viewport, so preview quality (which only
 * changes the raster) cannot move anything.
 */
(function (global) {
  "use strict";

  var MF = global.MFEngines || (global.MFEngines = {});

  // ------------------------------------------------------------------ utils
  function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }
  function num(v, d) { var n = Number(v); return isFinite(n) ? n : d; }
  function colour(value, fallback) {
    if (typeof value === "number") { return value; }
    if (typeof value === "string" && value) {
      var text = value.trim();
      if (text.charAt(0) === "#") {
        var hex = text.slice(1);
        if (hex.length === 3) {
          hex = hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2];
        }
        var parsed = parseInt(hex, 16);
        if (!isNaN(parsed)) { return parsed; }
      }
    }
    return fallback == null ? 0xffffff : fallback;
  }
  function seeded(seed) {
    var s = (seed >>> 0) || 123456789;
    return function () {
      s = (s + 0x6D2B79F5) >>> 0;
      var t = s;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function fontStack(name) {
    return {
      geometric: "Inter, 'Segoe UI', Arial, sans-serif",
      condensed: "'Arial Narrow', 'Roboto Condensed', Arial, sans-serif",
      serif: "'Playfair Display', Georgia, 'Times New Roman', serif",
      mono: "'JetBrains Mono', Consolas, monospace"
    }[name] || "Inter, 'Segoe UI', Arial, sans-serif";
  }

  // ------------------------------------------------------------------ host
  function host() {
    return document.getElementById("stage") || document.body;
  }

  function ensureCanvas(id, zIndex) {
    var canvas = document.getElementById(id);
    if (!canvas) {
      canvas = document.createElement("canvas");
      canvas.id = id;
      canvas.style.position = "absolute";
      canvas.style.left = "0";
      canvas.style.top = "0";
      canvas.style.display = "block";
      canvas.style.zIndex = String(zIndex || 0);
      host().appendChild(canvas);
    }
    return canvas;
  }

  // ------------------------------------------------------------------ 2D
  function PixiAdapter(spec, canvas, opts) {
    this.kind = "pixi";
    this.spec = spec;
    this.opts = opts || {};
    this.canvas = canvas;
    this.W = spec.canvas.width;
    this.H = spec.canvas.height;
    this.objects = [];
    this.sceneRoots = [];
    this.disposables = [];
    this._init();
  }

  PixiAdapter.prototype._init = function () {
    var self = this;
    var PIXI = global.PIXI;
    if (!PIXI) { throw new Error("PixiJS is not loaded"); }
    this.app = new PIXI.Application({
      view: this.canvas,
      width: this.W,
      height: this.H,
      background: colour(this.spec.background, 0x0b0f16),
      backgroundAlpha: 1,
      antialias: true,
      autoStart: false,          // we render explicitly per seek
      resolution: 1,
      preserveDrawingBuffer: true
    });
    // One root per scene so a scene can be shown/hidden without rebuilding.
    this.spec.scenes.forEach(function (scene) {
      var root = new PIXI.Container();
      root.visible = false;
      self.app.stage.addChild(root);
      self.sceneRoots.push(root);
      scene.objects.forEach(function (obj, index) {
        var display = self._buildObject(obj, index);
        if (!display) { return; }
        root.addChild(display.node);
        self.objects.push(display);
      });
    });
    this.setRenderScale(this.opts.renderScale || 1);
    this.applyEffects();
  };

  PixiAdapter.prototype._buildObject = function (obj, index) {
    var PIXI = global.PIXI, self = this;
    var W = this.W, H = this.H;
    var px = obj.x * W, py = obj.y * H, pw = obj.w * W, ph = obj.h * H;
    var fill = colour(obj.fill || obj.color, 0xffffff);
    var node;
    var record = { obj: obj, kind: obj.kind, node: null, extra: {} };

    if (obj.kind === "text") {
      var size = Math.max(8, obj.fontSize * H);
      node = new PIXI.Text(String(obj.text || ""), {
        fontFamily: fontStack(obj.font),
        fontSize: size,
        fontWeight: obj.weight || "600",
        fill: fill,
        align: obj.align || "left",
        letterSpacing: (obj.letterSpacing || 0) * size
      });
      if (pw > 0) { node.style.wordWrap = true; node.style.wordWrapWidth = pw; }
      // Text draws from its own origin, so the node carries the position.
      node.x = px;
      node.y = py;
      record.extra.baseSize = size;
    } else if (obj.kind === "particle") {
      // Deterministic particle field animated from the timeline clock.
      var count = clamp(num(obj.params && obj.params.count, 80), 4, 600);
      var container = new PIXI.Container();
      var rand = seeded(num(obj.params && obj.params.seed, 1337));
      var dots = [];
      var dotTexture = this._dotTexture();
      for (var i = 0; i < count; i++) {
        var sprite = new PIXI.Sprite(dotTexture);
        sprite.anchor.set(0.5);
        var size2 = (1.2 + rand() * 3.4) * ((obj.params && obj.params.size) || 1);
        sprite.width = size2; sprite.height = size2;
        sprite.tint = colour(obj.fill || obj.color, 0xffffff);
        sprite.__seed = {
          x: rand(), y: rand(), rise: 0.02 + rand() * 0.09,
          drift: (rand() - 0.5) * 0.06, phase: rand() * 6.283, alpha: 0.45 + rand() * 0.55
        };
        sprite.alpha = sprite.__seed.alpha;
        dots.push(sprite);
        container.addChild(sprite);
      }
      // Dots live in LOCAL space (0..pw / 0..ph); the container is positioned once.
      container.x = px; container.y = py;
      record.extra.dots = dots;
      record.extra.box = { w: pw, h: ph };
      node = container;
      record.kind = "particle";
    } else if (obj.kind === "image") {
      // Local images only; a missing texture becomes a framed placeholder.
      var frame = new PIXI.Graphics();
      frame.beginFill(colour(obj.fill, 0x1b2230), 0.9)
        .drawRoundedRect(0, 0, pw, ph, num(obj.radius, 0))
        .endFill();
      frame.lineStyle(Math.max(1, obj.strokeWidth || 1), colour(obj.stroke, 0x3a4657), 1)
        .drawRoundedRect(0, 0, pw, ph, num(obj.radius, 0));
      frame.x = px; frame.y = py;
      node = frame;
      record.extra.placeholder = true;
    } else {
      var g = new PIXI.Graphics();
      // Geometry is drawn at the LOCAL origin; the node carries the position and
      // its pivot sits at the centre so scale/rotation behave like a graphic.
      this._drawShape(g, obj, 0, 0, pw, ph, fill);
      g.pivot.set(pw / 2, ph / 2);
      g.x = px + pw / 2;
      g.y = py + ph / 2;
      node = g;
    }

    record.node = node;
    record.base = { x: node.x, y: node.y, w: pw, h: ph, alpha: node.alpha,
                    topLeft: { x: px, y: py } };
    node.alpha = num(obj.opacity, 1);
    node.visible = !obj.hidden;
    if (obj.depth) { node.zIndex = obj.depth; }
    return record;
  };

  PixiAdapter.prototype._drawShape = function (g, obj, px, py, pw, ph, fill) {
    var stroke = obj.stroke ? colour(obj.stroke, 0xffffff) : null;
    var sw = Math.max(0, obj.strokeWidth || 0);
    var radius = num(obj.radius, 0);
    g.clear();
    // Fill first, then draw the outline ON TOP: a lineStyle set before the fill is
    // consumed by the fill and the border disappears.
    g.beginFill(fill, 1);
    if (obj.shape === "ellipse") {
      g.drawEllipse(px + pw / 2, py + ph / 2, Math.max(0.5, pw / 2), Math.max(0.5, ph / 2));
    } else if (obj.shape === "line") {
      g.endFill();
      g.lineStyle(Math.max(1, sw || 2), fill, 1);
      g.moveTo(px, py + ph / 2).lineTo(px + pw, py + ph / 2);
      return;
    } else if (obj.shape === "roundRect") {
      g.drawRoundedRect(px, py, Math.max(1, pw), Math.max(1, ph), radius);
    } else if (obj.shape === "polygon" || obj.shape === "path") {
      var pts = (obj.params && obj.params.points) || [];
      if (pts.length >= 3) {
        var flat = [];
        pts.forEach(function (p) {
          flat.push(px + num(p.x, 0) * pw, py + num(p.y, 0) * ph);
        });
        g.drawPolygon(flat);
      } else {
        g.drawRoundedRect(px, py, Math.max(1, pw), Math.max(1, ph), radius);
      }
    } else {
      g.drawRoundedRect(px, py, Math.max(1, pw), Math.max(1, ph), radius);
    }
    g.endFill();
    if (stroke && sw > 0) {
      g.lineStyle(sw, stroke, 1);
      // Draw the SAME path in outline mode so the stroke follows the shape.
      if (obj.shape === "ellipse") {
        g.drawEllipse(px + pw / 2, py + ph / 2, Math.max(0.5, pw / 2), Math.max(0.5, ph / 2));
      } else {
        g.drawRoundedRect(px, py, Math.max(1, pw), Math.max(1, ph), radius);
      }
    }
  };

  /* A glow layer: the same geometry blurred and tinted, drawn behind the object. */
  PixiAdapter.prototype._glowFor = function (record) {
    var PIXI = global.PIXI, obj = record.obj;
    if (!obj || record.kind === "particle") { return null; }
    if (obj.kind === "text") {
      var size = Math.max(8, obj.fontSize * this.H);
      var copy = new PIXI.Text(String(obj.text || ""), {
        fontFamily: fontStack(obj.font), fontSize: size, fontWeight: obj.weight || "600",
        fill: colour(obj.stroke || obj.fill || obj.color, 0xff3b47),
        align: obj.align || "left", letterSpacing: (obj.letterSpacing || 0) * size
      });
      if (record.node.style && record.node.style.wordWrap) {
        copy.style.wordWrap = true;
        copy.style.wordWrapWidth = record.node.style.wordWrapWidth;
      }
      var blurText = new PIXI.BlurFilter(10);
      blurText.quality = 2;
      copy.filters = [blurText];
      this.disposables.push(copy, blurText);
      return copy;
    }
    // Local geometry: the glow copy is parented to the node's own parent and
    // inherits the node's position/pivot, so it must be drawn from the LOCAL
    // origin (0,0) exactly like _drawShape — not from absolute page coordinates.
    var pw = obj.w * this.W, ph = obj.h * this.H;
    var px = 0, py = 0;
    var g = new PIXI.Graphics();
    // Same geometry, tinted like the outline colour, no stroke. Drawn as a thick
    // outline so the light spills OUTSIDE the object instead of tinting its fill.
    var light = colour(obj.stroke || obj.fill || obj.color, 0xff3b47);
    // A glow is a FILLED silhouette (not an outline: Graphics still records a fill
    // for rounded rects, so an "outline only" shape would paint a dark plate).
    for (var layer = 0; layer < 3; layer++) {
      var grow = layer * 6;
      g.beginFill(light, layer === 0 ? 0.85 : 0.5);
      if (obj.shape === "ellipse") {
        g.drawEllipse(px + pw / 2, py + ph / 2,
                      Math.max(0.5, pw / 2) + grow, Math.max(0.5, ph / 2) + grow);
      } else {
        g.drawRoundedRect(px - grow, py - grow,
                          Math.max(1, pw) + grow * 2, Math.max(1, ph) + grow * 2,
                          num(obj.radius, 0) + grow);
      }
      g.endFill();
    }
    // Pivot at the local centre: the shape node has pivot (pw/2, ph/2) so the
    // copy rotates/scales identically around the same point.
    g.pivot.set(pw / 2, ph / 2);
    var blur = new PIXI.BlurFilter(26);
    blur.quality = 4;
    g.filters = [blur];
    g.alpha = 0.85;
    g.blendMode = PIXI.BLEND_MODES.ADD;
    this.disposables.push(g, blur);
    return g;
  };

  PixiAdapter.prototype._dotTexture = function () {
    if (this._dot) { return this._dot; }
    var PIXI = global.PIXI;
    var size = 32;
    var c = document.createElement("canvas");
    c.width = c.height = size;
    var ctx = c.getContext("2d");
    var grad = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
    grad.addColorStop(0, "rgba(255,255,255,1)");
    grad.addColorStop(0.45, "rgba(255,255,255,0.55)");
    grad.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, size, size);
    this._dot = PIXI.Texture.from(c);
    this.disposables.push(this._dot);
    return this._dot;
  };

  /* Per-object effects. Applying a blur to the whole scene root blurred every
   * element, so filters are attached to the objects that asked for them. */
  PixiAdapter.prototype.applyEffects = function () {
    var PIXI = global.PIXI, self = this;
    this.objects.forEach(function (record) {
      var effects = (record.obj && record.obj.effects) || [];
      var node = record.node;
      if (!node || !node.filters) { return; }
      var filters = [];
      if (effects.indexOf("glow") >= 0) {
        // Pixi 7's UMD build has no GlowFilter: build the glow from a blurred,
        // tinted copy of the object so the effect is real rather than a no-op.
        var src = record.node;
        var glow = this._glowFor(record);
        if (glow && src.parent) {
          glow.position.copyFrom(src.position);
          glow.scale.copyFrom(src.scale);
          glow.alpha = 1.0;
          // Behind the object, additive, so it reads as emitted light.
          src.parent.addChildAt(glow, src.parent.getChildIndex(src));
        }
      }
      if (effects.indexOf("blur") >= 0) {
        var blur = new PIXI.BlurFilter(3);
        blur.quality = 1;
        filters.push(blur);
        self.disposables.push(blur);
      }
      if (filters.length) { node.filters = filters; }
    });
  };

  PixiAdapter.prototype.animateParticles = function (record, time) {
    var box = record.extra.box;
    var dots = record.extra.dots || [];
    for (var i = 0; i < dots.length; i++) {
      var s = dots[i].__seed;
      var y = (s.y - (s.rise * time) % 1 + 1) % 1;
      dots[i].x = (s.x + Math.sin(time * 1.4 + s.phase) * s.drift) * box.w;
      dots[i].y = y * box.h;
      dots[i].alpha = s.alpha * (0.6 + 0.4 * Math.sin(time * 2.1 + s.phase));
    }
  };

  PixiAdapter.prototype.showScene = function (index, time) {
    var self = this;
    this.sceneRoots.forEach(function (root, i) { root.visible = i === index; });
    if (this._activeScene !== index) {
      this._activeScene = index;
    }
    var scene2 = this.spec.scenes[index];
    if (!scene2) { return; }
    var local = Math.max(0, time - scene2.start);
    this.objects.forEach(function (record) {
      if (record.kind === "particle") { self.animateParticles(record, local); }
    });
  };

  PixiAdapter.prototype.setRenderScale = function (scale) {
    // Quality = raster fidelity only. The logical size stays W x H.
    var s = clamp(num(scale, 1), 0.05, 1);
    if (this._scale == null) { this._scale = -1; }  // the first call must apply
    if (this._scale === s) { return; }
    this._scale = s;
    var renderer = this.app && this.app.renderer;
    if (renderer && renderer.resize) {
      renderer.resize(this.W, this.H);
      if (renderer.resolution !== undefined) { renderer.resolution = s; }
      if (renderer.resolution !== undefined && renderer.resize) { renderer.resize(this.W, this.H); }
    }
    this.canvas.style.width = this.W + "px";
    this.canvas.style.height = this.H + "px";
    // Never scale the logical scene graph; quality cannot change positions or bounds.
    if (this.app && this.app.stage) { this.app.stage.scale.set(1, 1); }
  };

  /*
   * Recolour an object. Graphics are drawn with a solid fill and text with a fill style,
   * so a colour change must redraw / restyle them. Do NOT use node.tint here: tint
   * MULTIPLIES with the existing pixels, so tinting a shape with its own fill squares the
   * colour (near-black) and also darkens its stroke.
   */
  PixiAdapter.prototype._applyFill = function (record, colourValue) {
    var PIXI = global.PIXI, obj = record.obj, node = record.node;
    if (!obj || !node) { return; }
    var fill = colour(colourValue, 0xffffff);
    if (record.kind === "text" && node.style) {
      node.style.fill = fill;
    } else if (record.kind === "particle" && record.extra.dots) {
      record.extra.dots.forEach(function (sprite) { sprite.tint = fill; });
    } else if (node instanceof PIXI.Graphics) {
      var box = record.base || {};
      this._drawShape(node, obj, 0, 0, box.w, box.h, fill);
    }
  };

  /* Reset animated 2D values to their authored values (before each seek). */
  PixiAdapter.prototype.resetToBase = function () {
    var self = this;
    this.objects.forEach(function (record) {
      var node = record.node, base = record.base;
      if (!node) { return; }
      node.x = base.x;
      node.y = base.y;
      node.scale.set(1, 1);
      node.rotation = 0;
      node.alpha = base.alpha;
      if (record.obj && (record.obj.fill || record.obj.color)) {
        self._applyFill(record, record.obj.fill || record.obj.color);
      }
      if (node.style && record.extra.baseSize) {
        node.style.letterSpacing = num(record.obj.letterSpacing, 0) * record.extra.baseSize;
      }
    });
  };

  PixiAdapter.prototype.render = function () {
    if (this.app && this.app.renderer) { this.app.renderer.render(this.app.stage); }
  };

  PixiAdapter.prototype.destroy = function () {
    try { if (this.app) { this.app.destroy(true, { children: true, texture: false }); } } catch (e) { }
    this.disposables.forEach(function (d) { try { d.destroy(true); } catch (e) { } });
    this.disposables = [];
    this.objects = [];
    this.sceneRoots = [];
    this.app = null;
  };

  // ------------------------------------------------------------------ 3D
  function ThreeAdapter(spec, canvas, opts) {
    this.kind = "three";
    this.spec = spec;
    this.opts = opts || {};
    this.canvas = canvas;
    this.W = spec.canvas.width;
    this.H = spec.canvas.height;
    this.objects = [];          // meshes (per scene), used by the timeline
    this.sceneRecs = [];        // scene records: camera, lights, meshes
    this.sceneGroups = [];      // one THREE.Group per scene
    this.disposables = [];
    this._init();
  }

  ThreeAdapter.prototype._init = function () {
    var THREE = global.THREE, self = this;
    if (!THREE) { throw new Error("Three.js is not loaded"); }
    var renderer = new THREE.WebGLRenderer({
      canvas: this.canvas, antialias: true, alpha: false,
      preserveDrawingBuffer: true
    });
    renderer.setSize(this.W, this.H, false);
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    if ("outputColorSpace" in renderer && THREE.SRGBColorSpace) {
      renderer.outputColorSpace = THREE.SRGBColorSpace;
    }
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.15;
    this.renderer = renderer;

    /* A procedural studio environment. Metal and glass need something to reflect:
     * without an environment map a metallic PBR material renders almost black.
     * This gradient is generated in code (no external HDR asset). */
    this.root = new THREE.Scene();
    this.root.background = new THREE.Color(colour(this.spec.background, 0x0b0f16));
    // Built after the scene exists: it assigns root.environment.
    this.environment = this._buildEnvironment();
    this.root.fog = new THREE.Fog(colour(this.spec.background, 0x0b0f16), 8, 22);
    this.camera = new THREE.PerspectiveCamera(40, this.W / this.H, 0.1, 200);
    this.camera.position.set(0, 0.4, 5.2);
    this.camera.lookAt(0, 0, 0);

    this.spec.scenes.forEach(function (scene) {
      var group = new THREE.Group();
      group.visible = false;
      self.root.add(group);
      self.sceneGroups.push(group);
      self._buildScene(scene, group);
    });
  };

  ThreeAdapter.prototype._buildScene = function (scene, group) {
    var THREE = global.THREE, self = this;
    // Camera -----------------------------------------------------------
    var cam = scene.camera || {};
    var camState = {
      fov: num(cam.fov, 40), zoom: num(cam.zoom, 1),
      pos: {
        x: num(cam.position && cam.position.x, 0),
        y: num(cam.position && cam.position.y, 0.4),
        z: num(cam.position && cam.position.z, 5.2)
      },
      look: {
        x: num(cam.lookAt && cam.lookAt.x, 0),
        y: num(cam.lookAt && cam.lookAt.y, 0),
        z: num(cam.lookAt && cam.lookAt.z, 0)
      },
      type: cam.type || "perspective"
    };
    // Lights -----------------------------------------------------------
    var lights = (scene.lights && scene.lights.length ? scene.lights : [
      { type: "ambient", intensity: 0.55, color: "#ffffff" },
      { type: "directional", intensity: 1.6, color: "#ffffff", position: { x: 3, y: 5, z: 4 } }
    ]).map(function (raw) {
      return self._buildLight(raw, group);
    });
    // Objects ----------------------------------------------------------
    var objects = [];
    (scene.objects || []).forEach(function (obj, index) {
      var built = self._buildMesh(obj, index, group);
      if (built) { objects.push(built); }
    });
    // Frame the scene: a portrait canvas has a narrow horizontal field of view, so
    // a camera that looks right in 16:9 crops the subject in 9:16. Measure the real
    // geometry bounds and push the camera back until everything fits (never shrink
    // the object, never crop it).  The solved distance is written back (1.0 = the
    // authored framing already fits) and re-solved every frame so a scene whose
    // rest pose differs from its animated pose is framed correctly once.
    var framing = this._fitCameraToObjects(camState, objects);
    this.objects.push({ scene: scene, group: group, camera: camState, lights: lights, meshes: objects });
    this.sceneRecs.push({
      scene: scene, group: group, camera: camState,
      cameraBase: { pos: { x: camState.pos.x, y: camState.pos.y, z: camState.pos.z },
                    zoom: camState.zoom, fov: camState.fov },
      lights: lights, meshes: objects, framing: framing
    });
  };

  /* Studio environment: a soft vertical gradient with three bright "softbox"
   * panels, generated procedurally so metals and glass have reflections.
   * A MidLight sky (not MidGrey) matters for metals: a grey environment tinted
   * through a saturated base colour is exactly what muddies gold into olive,
   * so the sky half is warm-neutral with a champagne bounce below the horizon. */
  ThreeAdapter.prototype._buildEnvironment = function () {
    var THREE = global.THREE;
    var width = 512, height = 256;
    var canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    var ctx = canvas.getContext("2d");
    var grad = ctx.createLinearGradient(0, 0, 0, height);
    grad.addColorStop(0.0, "#fbf7ee");
    grad.addColorStop(0.45, "#a8b8cf");
    grad.addColorStop(0.62, "#3a3226");
    grad.addColorStop(1.0, "#14100b");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, width, height);
    // Two soft light panels for specular streaks.
    var panel = function (x, y, w, h, alpha) {
      var g = ctx.createRadialGradient(x, y, 0, x, y, Math.max(w, h));
      g.addColorStop(0, "rgba(255,255,255," + alpha + ")");
      g.addColorStop(1, "rgba(255,255,255,0)");
      ctx.fillStyle = g;
      ctx.fillRect(x - w, y - h, w * 2, h * 2);
    };
    panel(width * 0.28, height * 0.3, 90, 60, 0.95);
    panel(width * 0.78, height * 0.42, 70, 90, 0.75);
    // A third, warm low panel: gives warm metals a golden rim instead of grey.
    var warm = ctx.createRadialGradient(width * 0.52, height * 0.80, 0,
                                        width * 0.52, height * 0.80, 150);
    warm.addColorStop(0, "rgba(255,214,140,0.55)");
    warm.addColorStop(1, "rgba(255,214,140,0)");
    ctx.fillStyle = warm;
    ctx.fillRect(width * 0.52 - 150, height * 0.80 - 150, 300, 300);
    var texture = new THREE.CanvasTexture(canvas);
    texture.mapping = THREE.EquirectangularReflectionMapping;
    this.disposables.push(texture);
    var pmrem = new THREE.PMREMGenerator(this.renderer);
    pmrem.compileEquirectangularShader();
    var target = pmrem.fromEquirectangular(texture);
    pmrem.dispose();
    this.disposables.push(target.texture);
    this.root.environment = target.texture;
    return target.texture;
  };

  ThreeAdapter.prototype._buildLight = function (raw, group) {
    var THREE = global.THREE;
    var color = colour(raw.color, 0xffffff);
    var light;
    if (raw.type === "ambient") {
      light = new THREE.AmbientLight(color, num(raw.intensity, 0.5));
    } else if (raw.type === "hemisphere") {
      light = new THREE.HemisphereLight(color, colour(raw.groundColor, 0x101418), num(raw.intensity, 0.6));
    } else if (raw.type === "directional") {
      light = new THREE.DirectionalLight(color, num(raw.intensity, 1.2));
      var dp = raw.position || {};
      light.position.set(num(dp.x, 3), num(dp.y, 5), num(dp.z, 4));
      light.castShadow = raw.castShadow !== false;
      light.shadow.mapSize.set(1024, 1024);
      light.shadow.camera.near = 0.5;
      light.shadow.camera.far = 40;
      light.shadow.bias = -0.0006;
    } else if (raw.type === "spot") {
      light = new THREE.SpotLight(color, num(raw.intensity, 2),
        num(raw.distance, 0) || 0, num(raw.angle, 0.5), num(raw.penumbra, 0.4), 1.6);
      var sp = raw.position || {};
      light.position.set(num(sp.x, 2), num(sp.y, 5), num(sp.z, 3));
      light.castShadow = raw.castShadow !== false;
    } else {
      light = new THREE.PointLight(color, num(raw.intensity, 1.5), num(raw.distance, 0) || 0, 2);
      var pp = raw.position || {};
      light.position.set(num(pp.x, 1), num(pp.y, 2), num(pp.z, 3));
      light.castShadow = raw.castShadow !== false;
    }
    group.add(light);
    if (light.target && light.target.isObject3D) { group.add(light.target); }
    return { raw: raw, light: light, base: num(raw.intensity, 1),
             basePos: light.position ? { x: light.position.x, y: light.position.y, z: light.position.z } : null };
  };

  /* Classify a warm metal by hue so only gold-family materials get the
   * saturation compensation (silver / chrome / steel are left untouched). */
  ThreeAdapter.prototype._metalHue = function (c) {
    if (!c) { return "none"; }
    var hsl = { h: 0, s: 0, l: 0 };
    c.getHSL(hsl);
    // Gold sits around 40-55 deg (0.11-0.15 turn); warm reds are < 0.09.
    if (hsl.s < 0.2) { return "none"; }
    return (hsl.h >= 0.09 && hsl.h <= 0.19) ? "gold" : (hsl.h < 0.09 ? "warm" : "none");
  };

  ThreeAdapter.prototype._buildMesh = function (obj, index, group) {
    var THREE = global.THREE, self = this;
    var factory = {
      box: THREE.BoxGeometry, sphere: THREE.SphereGeometry, torus: THREE.TorusGeometry,
      torusKnot: THREE.TorusKnotGeometry, cylinder: THREE.CylinderGeometry,
      cone: THREE.ConeGeometry, plane: THREE.PlaneGeometry, icosahedron: THREE.IcosahedronGeometry,
      octahedron: THREE.OctahedronGeometry, dodecahedron: THREE.DodecahedronGeometry,
      ring: THREE.RingGeometry, capsule: THREE.CapsuleGeometry
    }[obj.geometry];
    if (!factory) { factory = THREE.BoxGeometry; }
    var t = obj.transform3d || {};
    var sx = num(t.sx, num(obj.w, 0.2) * 5 || 1);
    var sy = num(t.sy, num(obj.h, 0.2) * 5 || 1);
    var sz = num(t.sz, Math.max(0.4, (sx + sy) / 2));
    var geometry;
    if (obj.geometry === "box" || obj.geometry === "plane") {
      geometry = new factory(1, 1, obj.geometry === "plane" ? 1 : 1);
    } else if (obj.geometry === "torus" || obj.geometry === "torusKnot" || obj.geometry === "ring") {
      geometry = new factory(0.7, 0.26, 64, 24);
    } else {
      geometry = new factory(0.8, 48, 32);
    }
    this.disposables.push(geometry);

    var baseColour = new THREE.Color(colour(obj.color || obj.fill, 0xb8c6d9));
    /* ACES tone mapping desaturates and darkens the highlight roll-off, which is
     * what turns a bright gold base into olive-mustard. Only the gold-family
     * metals get a slightly pre-saturated base to compensate; every other
     * material keeps its authored colour byte-for-byte. */
    if (obj.material === "metal" && this._metalHue(baseColour) === "gold") {
      /* Real gold albedo sits around hue 42-45deg with high saturation and a
       * mid luminance (~#ffc72c). Pushing saturation and holding luminance near
       * the authored value gives a deep, rich gold; lifting luminance too (the
       * old 1.06) drove the base into pale butter-cream once ACES rolled the
       * highlights off. Hue is nudged slightly toward orange-yellow. */
      baseColour = baseColour.clone();
      var hs = { h: 0, s: 0, l: 0 };
      baseColour.getHSL(hs);
      baseColour.setHSL(hs.h * 0.96, Math.min(1, hs.s * 1.45), Math.min(0.62, hs.l));
    }
    var params = {
      color: baseColour,
      metalness: num(obj.metalness, 0.2),
      roughness: num(obj.roughness, 0.5),
      transparent: !!obj.transparent || num(obj.opacity, 1) < 1,
      opacity: num(obj.opacity, 1)
    };
    if (obj.material === "glass") {
      // Physical transmission needs an extra render target every frame (slow and
      // fragile when capturing stills). A clearcoat + low-roughness reflecting
      // surface gives the same readable glass look deterministically.
      params.transparent = true;
      params.opacity = Math.min(0.62, Math.max(0.25, num(obj.opacity, 0.45)));
      params.roughness = 0.04;
      params.metalness = 0.0;
      params.clearcoat = 1.0;
      params.clearcoatRoughness = 0.03;
      params.ior = 1.5;
      params.envMapIntensity = 1.6;
      params.side = THREE.DoubleSide;
    } else if (obj.material === "metal") {
      params.metalness = Math.max(0.7, num(obj.metalness, 0.9));
      params.roughness = Math.min(0.35, num(obj.roughness, 0.18));
      /* Warm metals (gold / brass / copper) lose saturation under ACES: the
       * tone curve both desaturates and darkens the highlight roll-off, which
       * turns #f2c14e into olive-mustard. Compensate per material - not globally -
       * by lifting the environment response and keeping a little diffuse in the
       * mix so the base hue survives the highlight compression. */
      var hue = this._metalHue(baseColour);
      if (hue === "gold") {
        /* A near-mirror metal with a huge env intensity blows the gold out to
         * white/cream: the highlight dominates the silhouette and the base hue
         * survives only in the mid-tones. Moderate env intensity plus a slightly
         * rougher surface keeps broad, readable reflections while letting the
         * saturated base colour carry the body of the object. */
        params.envMapIntensity = 1.45;
        params.metalness = Math.min(params.metalness, 0.88);
        params.roughness = Math.max(0.2, Math.min(0.3, params.roughness));
        params.specularIntensity = 0.9;
        if (params.specularColor !== undefined) { params.specularColor = new THREE.Color(0xffe9b0); }
      } else if (baseColour.r > baseColour.b) {
        params.envMapIntensity = 1.5;   // other warm metals: same, gentler
      }
    } else if (obj.material === "matte") {
      params.metalness = 0.0; params.roughness = 0.95;
    } else if (obj.material === "flat") {
      params.metalness = 0.0; params.roughness = 1.0; params.flatShading = true;
    }
    if (obj.emissive) {
      params.emissive = colour(obj.emissive, 0x000000);
      params.emissiveIntensity = num(obj.emissiveIntensity, 1);
    }
    var material = new THREE.MeshPhysicalMaterial(params);
    this.disposables.push(material);

    var mesh = new THREE.Mesh(geometry, material);
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    mesh.scale.set(sx, sy, sz);
    mesh.position.set(num(t.px, 0), num(t.py, 0), num(t.pz, 0));
    mesh.rotation.set(num(t.rx, 0), num(t.ry, 0), num(t.rz, 0));
    group.add(mesh);
    return {
      obj: obj, mesh: mesh, material: material, base: {
        sx: sx, sy: sy, sz: sz,
        px: mesh.position.x, py: mesh.position.y, pz: mesh.position.z,
        rx: mesh.rotation.x, ry: mesh.rotation.y, rz: mesh.rotation.z,
        opacity: params.opacity, transparent: !!params.transparent,
        emissiveIntensity: params.emissiveIntensity != null ? params.emissiveIntensity : null
      }
    };
  };

  ThreeAdapter.prototype.applyCamera = function (sceneRecord) {
    var cam = this.camera, state = sceneRecord.camera;
    cam.fov = state.fov;
    cam.aspect = this.W / this.H;
    cam.position.set(state.pos.x, state.pos.y, state.pos.z);
    cam.lookAt(state.look.x, state.look.y, state.look.z);
    if (cam.zoom !== undefined) { cam.zoom = state.zoom; }
    cam.updateProjectionMatrix();
  };

  /* Frame the subject using its real projected bounds.
   *
   * The first version used the bounding SPHERE radius and one uniform margin, which
   * is worst-case by construction: a flat card's sphere is much larger than the
   * card, and in portrait the narrow horizontal half-angle made it worse, so the
   * subject shrank to the middle third of the frame.
   *
   * This version solves the distance exactly, corner by corner. For every one of
   * the eight bounding-box corners it knows the corner's own depth in front of the
   * camera (D + cz, where cz is the corner's offset along the view direction), so
   * each corner states its own minimum distance instead of every corner being
   * treated as if it sat at the nearest one:
   *
   *   D >= |cx| / (tanH * margin) - cz        (fits the WIDTH)
   *   D >= |cy| / (tanV * margin) - cz        (fits the HEIGHT)
   *
   * The largest requirement over all corners wins, divided by the safe margin, so
   * the longest axis of the subject lands exactly on the margin. Horizontal uses
   * tan(halfH) and vertical uses tan(halfV), so a 9:16 canvas is pulled back only
   * as far as its actual width needs and a 16:9 canvas only as far as its height
   * needs - no sphere inflation, no fixed percentage zoom-out.
   *
   * Only one rigid move along the authored view direction is ever applied (no zoom,
   * no per-frame snapping), so framing is stable and the authored composition is
   * preserved. */
  ThreeAdapter.prototype._fitCameraToObjects = function (camState, meshes) {
    var THREE = global.THREE;
    if (!meshes.length) { return { adjusted: false }; }
    var box = new THREE.Box3();
    var tmp = new THREE.Box3();
    meshes.forEach(function (m) {
      tmp.setFromObject(m.mesh);
      if (!tmp.isEmpty()) { box.union(tmp); }
    });
    if (box.isEmpty()) { return { adjusted: false }; }

    var cfg = (this.spec && this.spec.cameraFit) || {};
    // Safe margin: the subject may occupy this fraction of each half-frame.
    // 0.9 keeps a visible breathing gap on all four sides while still filling a
    // portrait frame (a 9:16 canvas is width-limited, so this is the edge margin).
    var margin = clamp(num(cfg.margin, 0.9), 0.5, 0.99);
    /* Animated spin/rotation grows the silhouette beyond the rest-pose box. A small
     * allowance keeps a rotating object inside the frame for the whole timeline. */
    var motion = clamp(num(cfg.motionAllowance, 1.06), 1, 1.5);
    if (motion > 1) {
      var bc = box.getCenter(new THREE.Vector3());
      var bs = box.getSize(new THREE.Vector3()).multiplyScalar(motion);
      box.setFromCenterAndSize(bc, bs);
    }

    // Keep the authored look direction; only the distance is solved.
    var dir = new THREE.Vector3(
      camState.pos.x - camState.look.x,
      camState.pos.y - camState.look.y,
      camState.pos.z - camState.look.z
    );
    var distance = dir.length() || 0.001;
    dir.normalize();

    // Camera basis: forward = -dir, right and up from the up vector.
    var forward = dir.clone().negate();
    var worldUp = new THREE.Vector3(0, 1, 0);
    if (Math.abs(forward.dot(worldUp)) > 0.999) { worldUp.set(0, 0, 1); }
    var right = new THREE.Vector3().crossVectors(forward, worldUp).normalize();
    var up = new THREE.Vector3().crossVectors(right, forward).normalize();

    var tanV = Math.tan((camState.fov * Math.PI / 180) / 2);
    var aspect = this.W / this.H;
    var tanH = tanV * aspect;
    if (!(tanV > 0) || !(tanH > 0)) { return { adjusted: false, aspect: aspect }; }
    tanV *= margin;
    tanH *= margin;

    var look = new THREE.Vector3(camState.look.x, camState.look.y, camState.look.z);
    var need = 0.05;
    for (var i = 0; i < 8; i++) {
      var corner = new THREE.Vector3(
        (i & 1) ? box.max.x : box.min.x,
        (i & 2) ? box.max.y : box.min.y,
        (i & 4) ? box.max.z : box.min.z
      ).sub(look);
      var cx = corner.dot(right), cy = corner.dot(up), cz = corner.dot(forward);
      var byWidth = Math.abs(cx) / tanH - cz;
      var byHeight = Math.abs(cy) / tanV - cz;
      if (byWidth > need) { need = byWidth; }
      if (byHeight > need) { need = byHeight; }
    }

    // Snap onto the solved distance. `adjusted` only reports a real move so a
    // stable scene does not report framing churn every frame.
    var moved = Math.abs(need - distance) > distance * 0.004;
    camState.pos.x = camState.look.x + dir.x * need;
    camState.pos.y = camState.look.y + dir.y * need;
    camState.pos.z = camState.look.z + dir.z * need;
    return { adjusted: moved, distance: distance, required: need, aspect: aspect };
  };

  ThreeAdapter.prototype.showScene = function (index) {
    this.sceneGroups.forEach(function (g, i) { g.visible = i === index; });
    var record = this.sceneRecs[index];
    if (!record) { return; }
    this._active = record;
    // Only switch camera settings here. Base values are reset at the start of a
    // frame (before the timeline seek), never after it, or the seek is undone.
    this.applyCamera(record);
  };

  /* Reset every animated 3D value to its authored value. Called BEFORE the
   * timeline is seeked so each frame is derived from scratch (idempotent). */
  ThreeAdapter.prototype.resetToBase = function () {
    this.sceneRecs.forEach(function (record) {
      record.camera.pos.x = record.cameraBase.pos.x;
      record.camera.pos.y = record.cameraBase.pos.y;
      record.camera.pos.z = record.cameraBase.pos.z;
      record.camera.zoom = record.cameraBase.zoom;
      record.meshes.forEach(function (m) {
        m.mesh.position.set(m.base.px, m.base.py, m.base.pz);
        m.mesh.rotation.set(m.base.rx, m.base.ry, m.base.rz);
        m.mesh.scale.set(m.base.sx, m.base.sy, m.base.sz);
        m.material.opacity = m.base.opacity;
        m.material.transparent = m.base.transparent || m.base.opacity < 1;
        if (m.base.emissiveIntensity != null && m.material.emissiveIntensity != null) {
          m.material.emissiveIntensity = m.base.emissiveIntensity;
        }
      });
      record.lights.forEach(function (l) {
        l.light.intensity = l.base;
        if (l.basePos) { l.light.position.set(l.basePos.x, l.basePos.y, l.basePos.z); }
      });
    });
  };

  ThreeAdapter.prototype.setRenderScale = function (scale) {
    var s = clamp(num(scale, 1), 0.05, 1);
    if (this._scale == null) { this._scale = -1; }  // the first call must apply
    if (this._scale === s) { return; }
    this._scale = s;
    this.renderer.setPixelRatio(s);
    this.renderer.setSize(this.W, this.H, false);
    this.canvas.style.width = this.W + "px";
    this.canvas.style.height = this.H + "px";
  };

  ThreeAdapter.prototype.render = function () {
    if (this._active) { this.applyCamera(this._active); }
    this.renderer.render(this.root, this.camera);
  };

  ThreeAdapter.prototype.destroy = function () {
    this.disposables.forEach(function (d) { try { d.dispose(); } catch (e) { } });
    this.disposables = [];
    if (this.root) {
      this.root.traverse(function (o) {
        if (o.geometry) { try { o.geometry.dispose(); } catch (e) { } }
        if (o.material) {
          (Array.isArray(o.material) ? o.material : [o.material]).forEach(function (m) {
            try { m.dispose(); } catch (e) { }
          });
        }
      });
    }
    try { if (this.renderer) { this.renderer.dispose(); this.renderer.forceContextLoss(); } } catch (e) { }
    this.renderer = null;
    this.root = null;
  };

  // ------------------------------------------------------------------ timeline
  function buildTimeline(spec, adapters) {
    var gsap = global.gsap;
    if (!gsap) { throw new Error("GSAP is not loaded"); }
    var tl = gsap.timeline({ paused: true, smoothChildTiming: false });
    var H = spec.canvas.height, W = spec.canvas.width;

    spec.scenes.forEach(function (scene, sceneIndex) {
      var base = scene.start;
      var sceneObjects = [];
      adapters.forEach(function (adapter) {
        if (adapter.kind === "pixi") {
          adapter.objects.forEach(function (record) {
            if (record.obj && scene.objects.indexOf(record.obj) >= 0) { sceneObjects.push({ adapter: adapter, record: record }); }
          });
        } else if (adapter.kind === "three") {
          var rec = adapter.objects[sceneIndex];
          if (rec) { rec.meshes.forEach(function (m) { sceneObjects.push({ adapter: adapter, record: m }); }); }
        }
      });

      scene.objects.forEach(function (obj) {
        var targets = sceneObjects.filter(function (item) { return item.record.obj === obj; });
        (obj.anim || []).forEach(function (track) {
          targets.forEach(function (item) {
            var at = base + num(track.at, 0);
            var dur = Math.max(0.001, num(track.duration, 0.8));
            var vars = { duration: dur, ease: track.ease || "power2.out" };
            if (item.adapter.kind === "pixi") {
              var node = item.record.node;
              if (track.prop === "x") { vars.x = num(track.to, 0) * W + item.record.base.w / 2; }
              else if (track.prop === "y") { vars.y = num(track.to, 0) * H + item.record.base.h / 2; }
              else if (track.prop === "scaleX" || track.prop === "scaleY") { vars[track.prop] = num(track.to, 1); }
              else if (track.prop === "rotation") { vars.rotation = num(track.to, 0); }
              else if (track.prop === "opacity") { vars.alpha = clamp(num(track.to, 1), 0, 1); }
              else if (track.prop === "letterSpacing" && node.style) {
                vars.onUpdate = function () {
                  node.style.letterSpacing = num(track.to, 0) * node.style.fontSize;
                };
              } else if (track.prop === "color" && item.record.kind !== undefined) {
                vars.onUpdate = function () { item.adapter._applyFill(item.record, track.to); };
              } else { return; }
              if (track.from_ != null) {
                var fromVars = { duration: 0 };
                if (track.prop === "x") { fromVars.x = num(track.from_, 0) * W; }
                else if (track.prop === "y") { fromVars.y = num(track.from_, 0) * H; }
                else if (track.prop === "opacity") { fromVars.alpha = clamp(num(track.from_, 1), 0, 1); }
                else if (track.prop === "rotation") { fromVars.rotation = num(track.from_, 0); }
                else if (track.prop === "scaleX" || track.prop === "scaleY") { fromVars[track.prop] = num(track.from_, 1); }
                tl.set(node, fromVars, at);
              }
              tl.to(node, vars, at);
            } else {
              var mesh = item.record.mesh, mat = item.record.material;
              var t3 = obj.transform3d || {};
              if (track.prop === "x") { vars["position.x"] = num(t3.px, 0) + num(track.to, 0); }
              else if (track.prop === "y") { vars["position.y"] = num(t3.py, 0) + num(track.to, 0); }
              else if (track.prop === "z") { vars["position.z"] = num(t3.pz, 0) + num(track.to, 0); }
              else if (track.prop === "rotation") { vars["rotation.y"] = num(t3.ry, 0) + num(track.to, 0); }
              else if (track.prop === "scaleX") { vars["scale.x"] = num(t3.sx, 1) * num(track.to, 1); }
              else if (track.prop === "scaleY") { vars["scale.y"] = num(t3.sy, 1) * num(track.to, 1); }
              else if (track.prop === "opacity") {
                vars.opacity = clamp(num(track.to, 1), 0, 1);
                vars.onStart = function () { mat.transparent = true; };
                vars.onUpdate = function () { mat.opacity = mesh.material.opacity; };
              } else if (track.prop === "emissive" && mat.emissive) {
                vars.onUpdate = function () { mat.emissiveIntensity = num(track.to, 1); };
              } else { return; }
              tl.to(mesh, vars, at);
            }
          });
        });
      });

      // Camera + lights (3D)
      adapters.forEach(function (adapter) {
        if (adapter.kind !== "three") { return; }
        var rec = adapter.objects[sceneIndex];
        if (!rec) { return; }
        (scene.camera && scene.camera.anim || []).forEach(function (track) {
          var at = base + num(track.at, 0);
          var vars = {
            duration: Math.max(0.001, num(track.duration, 0.8)),
            ease: track.ease || "power2.out"
          };
          if (track.prop === "cameraZoom") { vars.zoom = num(track.to, 1); }
          else if (track.prop === "x") { vars["pos.x"] = num(track.to, 0); }
          else if (track.prop === "y") { vars["pos.y"] = num(track.to, 0); }
          else if (track.prop === "z") { vars["pos.z"] = num(track.to, 0); }
          else if (track.prop === "rotation") { vars.rotation = num(track.to, 0); }
          else { return; }
          tl.to(rec.camera, vars, at);
        });
        scene.lights.forEach(function (light, lightIndex) {
          var built = rec.lights[lightIndex];
          if (!built) { return; }
          (light.anim || []).forEach(function (track) {
            var at = base + num(track.at, 0);
            var vars = {
              duration: Math.max(0.001, num(track.duration, 0.8)),
              ease: track.ease || "power2.out"
            };
            if (track.prop === "intensity") {
              vars.intensity = num(track.to, 1);
              vars.onUpdate = function () { built.light.intensity = built.light.intensity; };
              tl.to(built.light, vars, at);
            } else if (track.prop === "x") { tl.to(built.light.position, { x: num(track.to, 0), duration: vars.duration, ease: vars.ease }, at); }
            else if (track.prop === "y") { tl.to(built.light.position, { y: num(track.to, 0), duration: vars.duration, ease: vars.ease }, at); }
            else if (track.prop === "z") { tl.to(built.light.position, { z: num(track.to, 0), duration: vars.duration, ease: vars.ease }, at); }
          });
        });
      });
    });
    tl.pause(0);
    return tl;
  }

  // ------------------------------------------------------------------ boot
  function boot(spec, options) {
    var opts = options || {};
    if (!spec || !spec.scenes) { throw new Error("Invalid scene specification"); }
    var engine = spec.engine;
    var adapters = [];
    var stage = host();

    // The stage is the logical canvas; normalized coordinates map onto it.
    stage.style.position = stage.style.position || "relative";
    stage.style.width = spec.canvas.width + "px";
    stage.style.height = spec.canvas.height + "px";
    stage.style.overflow = "hidden";
    stage.style.background = spec.background || "#0b0f16";
    stage.style.setProperty("--mf-canvas-w", spec.canvas.width + "px");
    stage.style.setProperty("--mf-canvas-h", spec.canvas.height + "px");

    var threeCanvas = null, pixiCanvas = null;
    if (engine === "three3d" || engine === "hybrid") {
      threeCanvas = ensureCanvas("mf-three", 0);
      adapters.push(new ThreeAdapter(spec, threeCanvas, opts));
    }
    if (engine === "pixi2d" || engine === "hybrid") {
      pixiCanvas = ensureCanvas("mf-pixi", engine === "hybrid" ? 1 : 0);
      if (engine === "hybrid") { pixiCanvas.style.background = "transparent"; }
      adapters.push(new PixiAdapter(spec, pixiCanvas, opts));
    }

    var timeline = buildTimeline(spec, adapters);
    var state = { time: 0, playing: false, raf: 0, startedAt: 0 };

    function activeSceneIndex(t) {
      var scenes = spec.scenes;
      for (var i = 0; i < scenes.length; i++) {
        if (t < scenes[i].start + scenes[i].duration) { return i; }
      }
      return scenes.length - 1;
    }

    function draw(t) {
      var index = activeSceneIndex(t);
      // Reset every animated value BEFORE the timeline drives it, so every frame
      // is derived purely from t (deterministic seeking, no accumulation).
      adapters.forEach(function (a) {
        if (a.kind === "three") { a.resetToBase(); }
        else if (a.kind === "pixi") { a.resetToBase(); }
      });
      timeline.pause();
      timeline.seek(clamp(num(t, 0), 0, spec.duration), false);
      adapters.forEach(function (a) { a.showScene(index, t); });
      adapters.forEach(function (a) { a.render(); });
      state.time = t;
    }

    function seek(t) {
      draw(clamp(num(t, 0), 0, spec.duration));
      return state.time;
    }

    global.MotionForge = {
      duration: spec.duration,
      fps: spec.fps,
      width: spec.canvas.width,
      height: spec.canvas.height,
      scenes: spec.scenes.map(function (s) {
        return { name: s.name, start: s.start, end: s.start + s.duration };
      }),
      engine: spec.engine,
      seek: seek,
      renderFrame: seek,
      play: function () {
        if (state.playing) { return; }
        state.playing = true;
        state.startedAt = performance.now() - state.time * 1000;
        var tick = function (now) {
          if (!state.playing) { return; }
          var t = ((now - state.startedAt) / 1000) % spec.duration;
          seek(t);
          state.raf = requestAnimationFrame(tick);
        };
        state.raf = requestAnimationFrame(tick);
      },
      pause: function () {
        state.playing = false;
        if (state.raf) { cancelAnimationFrame(state.raf); state.raf = 0; }
      },
      time: function () { return state.time; },
      /* Diagnostics only: read-only view of the live display tree, so composition
       * problems (positions, sizes) can be measured instead of guessed. */
      debug: function () {
        return adapters.map(function (a) {
          if (a.kind === "pixi") {
            return {
              kind: "pixi", canvas: [a.W, a.H],
              objects: a.objects.map(function (r) {
                var n = r.node;
                var b = n.getBounds ? n.getBounds() : null;
                var gd = n.geometry && n.geometry.graphicsData;
                return { id: r.obj && r.obj.id, kind: r.kind, x: n.x, y: n.y, alpha: n.alpha,
                         bounds: b ? { x: Math.round(b.x), y: Math.round(b.y),
                                       w: Math.round(b.width), h: Math.round(b.height) } : null,
                         graphics: gd ? gd.map(function (d) {
                           return { fill: !!(d.fillStyle && d.fillStyle.visible),
                                    fillColor: d.fillStyle ? d.fillStyle.color : null,
                                    line: !!(d.lineStyle && d.lineStyle.visible),
                                    lineColor: d.lineStyle ? d.lineStyle.color : null,
                                    shape: d.shape ? d.shape.type : null };
                         }) : null };
              })
            };
          }
          return {
            kind: "three",
            scenes: a.sceneRecs.map(function (r) {
              return {
                camera: { x: r.camera.pos.x, y: r.camera.pos.y, z: r.camera.pos.z,
                          zoom: r.camera.zoom },
                meshes: r.meshes.map(function (m) {
                  return { id: m.obj && m.obj.id,
                           p: [m.mesh.position.x, m.mesh.position.y, m.mesh.position.z],
                           r: [m.mesh.rotation.x, m.mesh.rotation.y, m.mesh.rotation.z],
                           s: [m.mesh.scale.x, m.mesh.scale.y, m.mesh.scale.z] };
                })
              };
            })
          };
        });
      },
      setPreviewScale: function (scale) {
        adapters.forEach(function (a) { a.setRenderScale(scale); });
        seek(state.time);
        return scale;
      },
      destroy: function () {
        global.MotionForge.pause();
        adapters.forEach(function (a) { a.destroy(); });
        try { timeline.kill(); } catch (e) { }
        if (threeCanvas) { threeCanvas.remove(); }
        if (pixiCanvas) { pixiCanvas.remove(); }
      }
    };

    // Initial frame: deterministic, no wall-clock dependency.
    seek(opts.startTime || 0);
    return global.MotionForge;
  }

  MF.boot = boot;
  MF.version = "1.0";
})(typeof window !== "undefined" ? window : this);

