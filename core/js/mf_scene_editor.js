/* MotionForge Editable Scene Objects — editor overlay.
 *
 * Injected into the live preview page only while the open project is an
 * Editable Scene Objects graphic.  It turns the rendered scene into a direct
 * manipulation surface:
 *
 *   click an object      -> reports {"kind":"select","id":...} to the editor
 *   drag an object       -> moves it (x/y), reports the final position
 *   Escape               -> clear the selection
 *
 * The overlay never draws anything of its own (the runtime highlights the
 * selection on its canvas), never changes the animation clock, and everything
 * it changes goes through MFSceneDoc, i.e. the actual scene document that the
 * preview and the export both render.
 */
(function (global) {
  "use strict";
  if (global.__mfSceneEditor) { return; }

  var state = { enabled: false, dragging: null, canvas: null, lastHover: null };
  var EDITOR = (global.__mfSceneEditor = {});

  function runtime() { return global.MFSceneDoc; }

  function stageCanvas() {
    return document.getElementById("mf-pixi");
  }

  /* Normalized canvas point for a mouse event (canvas CSS box). */
  function pointOf(event) {
    var canvas = stageCanvas();
    if (!canvas) { return null; }
    var doc = runtime() && runtime().document && runtime().document();
    var W = doc && doc.canvas ? doc.canvas.width : canvas.width;
    var H = doc && doc.canvas ? doc.canvas.height : canvas.height;
    var rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) { return null; }
    return {
      x: (event.clientX - rect.left) / rect.width,
      y: (event.clientY - rect.top) / rect.height,
      W: W, H: H
    };
  }

  function report(payload) {
    try { if (global.__mfSceneEditorReport) { global.__mfSceneEditorReport(JSON.stringify(payload)); } }
    catch (e) { }
  }

  function hitAt(point) {
    var api = runtime();
    if (!api || !point) { return null; }
    return api.hitTest(point.x, point.y);
  }

  function onDown(event) {
    if (!state.enabled || event.button !== 0) { return; }
    var api = runtime();
    if (!api) { return; }
    var point = pointOf(event);
    if (!point) { return; }
    var id = hitAt(point);
    api.select(id);
    if (!id) {
      report({ kind: "select", id: null });
      return;
    }
    var rect = api.objectRect(id);
    var record = api.document && findObject(id);
    state.dragging = {
      id: id, startX: point.x, startY: point.y,
      originX: record ? Number(record.x) || 0 : (rect ? rect.x : 0),
      originY: record ? Number(record.y) || 0 : (rect ? rect.y : 0),
      moved: false
    };
    event.preventDefault();
    event.stopPropagation();
  }

  function findObject(id) {
    var doc = runtime().document();
    var found = null;
    (doc.scenes || []).forEach(function (scene) {
      (function walk(list) {
        (list || []).forEach(function (obj) {
          if (found) { return; }
          if (obj.id === id) { found = obj; return; }
          if (obj.children) { walk(obj.children); }
        });
      })(scene.objects);
    });
    return found;
  }

  function onMove(event) {
    if (!state.enabled) { return; }
    var api = runtime();
    if (!api) { return; }
    var point = pointOf(event);
    if (!point) { return; }
    var drag = state.dragging;
    if (drag) {
      var nx = Math.max(0, Math.min(1 - 0.001, drag.originX + (point.x - drag.startX)));
      var ny = Math.max(0, Math.min(1 - 0.001, drag.originY + (point.y - drag.startY)));
      if (!drag.moved && (Math.abs(nx - drag.originX) > 0.002 || Math.abs(ny - drag.originY) > 0.002)) {
        drag.moved = true;
      }
      api.updateObject(drag.id, { x: nx, y: ny });
      report({ kind: "move", id: drag.id, x: nx, y: ny, live: true });
      event.preventDefault();
      return;
    }
    var id = hitAt(point);
    if (id !== state.lastHover) {
      state.lastHover = id;
      api.hover(id);
      var canvas = stageCanvas();
      if (canvas) { canvas.style.cursor = id ? "move" : "default"; }
    }
  }

  function onUp(event) {
    var drag = state.dragging;
    state.dragging = null;
    if (!drag) { return; }
    var api = runtime();
    var rect = api && api.objectRect(drag.id);
    var record = findObject(drag.id);
    report({
      kind: drag.moved ? "moved" : "select", id: drag.id,
      x: record ? record.x : (rect ? rect.x : null),
      y: record ? record.y : (rect ? rect.y : null)
    });
  }

  function onKey(event) {
    if (!state.enabled) { return; }
    if (event.key === "Escape") {
      var api = runtime();
      if (api) { api.select(null); }
      report({ kind: "select", id: null });
    } else if (event.key === "Delete" || event.key === "Backspace") {
      var tag = event.target && event.target.tagName ? String(event.target.tagName).toLowerCase() : "";
      if (tag === "input" || tag === "textarea") { return; }
      var current = runtime() && runtime().document();
      if (!current) { return; }
      // The editor owns deletion (it confirms and saves); just ask for it.
      report({ kind: "delete-request" });
      event.preventDefault();
    }
  }

  function bind() {
    var canvas = stageCanvas();
    if (!canvas || state.canvas === canvas) { return; }
    state.canvas = canvas;
    canvas.addEventListener("mousedown", onDown, true);
    canvas.addEventListener("mousemove", onMove, true);
    window.addEventListener("mouseup", onUp, true);
    window.addEventListener("keydown", onKey, true);
  }

  EDITOR.enable = function (enabled) {
    state.enabled = !!enabled;
    var api = runtime();
    // Selection handles live on the editor-only overlay canvas, never in the
    // animation renderer's Pixi scene/output canvas.
    if (api && api.setEditorOverlay) { api.setEditorOverlay(state.enabled); }
    if (state.enabled) {
      bind();
      if (api) {
        var doc = api.document();
        report({
          kind: "ready", objects: api.objects(), scenes: doc.scenes.map(function (s) {
            return { id: s.id, name: s.name, start: s.start, duration: s.duration };
          })
        });
      }
    } else {
      state.dragging = null;
      state.lastHover = null;
      if (api) { api.select(null); api.hover(null); }
    }
    return state.enabled;
  };

  EDITOR.state = function () {
    var api = runtime();
    return {
      enabled: state.enabled,
      ready: !!(api && api.document && api.document()),
      objects: api && api.objects ? api.objects() : []
    };
  };

  EDITOR.refresh = function () {
    var api = runtime();
    if (api && api.invalidate) { api.invalidate(); }
    return EDITOR.state();
  };
})(typeof window !== "undefined" ? window : this);
