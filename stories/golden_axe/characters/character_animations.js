/* gax_character_animations — reusable, computed character poses.

   The scenes never hard-code joint angles.  They call poseWoodcutter(state, t)
   and poseFairy(state, t) and receive a fully resolved pose (every joint, the
   face expression, clothing sway) that the character module draws.

   Because the pose is a pure function of the story state, the last frame of one
   scene and the first frame of the next scene resolve to the *same* pose — that
   is the continuity guarantee.
*/
(function (Gax) {
  "use strict";

  var M = Gax.M;
  var ease = M.ease;

  // ------------------------------------------------------------- woodcutter
  // Joint conventions (radians): 0 = hanging down / neutral.
  //   twist added to left arm pulls it back, right arm forward (walking)
  //   bend  flex at the elbow (positive = forearm folds up/forward)
  function basePose() {
    return {
      x: Gax.Geo.C.woodcutter.x,
      y: Gax.Geo.C.woodcutter.y,
      facing: 1,
      scale: 1,
      rot: 0,
      lean: 0,
      crouch: 0,
      armL: { swing: 0.08, bend: 0.18 },
      armR: { swing: 0.10, bend: 0.24 },
      legs: { phase: 0, stride: 1 },
      head: { turn: 0, tilt: 0, drop: 0 },
      torso: { lean: 0, twist: 0 },
      face: { mood: "calm", blink: 0, mouthOpen: 0, brows: 0, tear: 0 },
      clothing: { sway: 0 },
      // where the axe is: hand | falling | water | fairy | returned | fade
      axe: "hand",
      axeMetal: "iron",
      axeVisibility: 1,
      handsOnFace: 0,
      shake: 0,
      breathe: 1
    };
  }

  var MOODS = {
    calm: { brow: 0, mouth: 0.06, eye: 1.0 },
    smile: { brow: -0.12, mouth: 0.46, eye: 0.82 },
    grin: { brow: -0.26, mouth: 0.78, eye: 0.55 },
    happy: { brow: -0.2, mouth: 0.62, eye: 0.7 },
    sad: { brow: 0.34, mouth: -0.3, eye: 0.86 },
    cry: { brow: 0.46, mouth: -0.44, eye: 0.62 },
    shock: { brow: -0.42, mouth: 0.55, eye: 1.28 },
    determined: { brow: 0.16, mouth: -0.04, eye: 0.9 },
    refuse: { brow: 0.1, mouth: -0.12, eye: 0.92 }
  };

  function blendFace(a, b, t) {
    var ma = MOODS[a] || MOODS.calm;
    var mb = MOODS[b] || MOODS.calm;
    return { brow: M.lerp(ma.brow, mb.brow, t), mouth: M.lerp(ma.mouth, mb.mouth, t), eye: M.lerp(ma.eye, mb.eye, t) };
  }

  // Walking cycle: legs and arms swing, body bobs.
  function applyWalk(p, phase, amount) {
    var s = Math.sin(phase);
    var c = Math.cos(phase);
    p.legs.phase = phase;
    p.legs.stride = 1;
    p.armL.swing = M.lerp(p.armL.swing, 0.55 * s, amount);
    p.armR.swing = M.lerp(p.armR.swing, -0.55 * s, amount);
    p.armL.bend = M.lerp(p.armL.bend, 0.34 + 0.12 * Math.max(0, s), amount);
    p.armR.bend = M.lerp(p.armR.bend, 0.34 + 0.12 * Math.max(0, -s), amount);
    p.lean = M.lerp(p.lean, 0.055, amount);
    p.y -= Math.abs(c) * 7 * amount;
    p.clothing.sway = 0.1 * s * amount;
    return p;
  }

  function breathing(p, t, amp) {
    amp = amp == null ? 1 : amp;
    p.y -= (Math.sin(t * 1.9) * 0.5 + 0.5) * 3.2 * amp;
    p.lean += Math.sin(t * 1.9) * 0.006 * amp;
    return p;
  }

  function blinkAt(t, offset) {
    var period = 3.6;
    var u = ((t + (offset || 0)) % period) / period;
    // quick blink window
    if (u > 0.93) {
      return Math.sin((u - 0.93) / 0.07 * Math.PI);
    }
    return 0;
  }

  /* ---------------------------------------------------------------- states */
  function stateIdle(p, t) {
    p.armL.swing = 0.07 + Math.sin(t * 1.1) * 0.02;
    p.armR.swing = 0.09 + Math.sin(t * 1.1 + 0.6) * 0.02;
    p.armR.bend = 0.34;
    p.armL.bend = 0.22;
    p.face.mood = "calm";
    return breathing(p, t);
  }

  function stateWalk(p, t) {
    applyWalk(p, t * 6.2, 1);
    p.face.mood = "calm";
    return p;
  }

  function stateLookAt(p, t, dir) {
    p.head.turn = M.lerp(p.head.turn, 0.26 * dir, 0.9);
    p.head.tilt = 0.06;
    p.armL.swing = 0.06;
    p.armR.swing = 0.08;
    p.armR.bend = 0.5;
    p.face.mood = "calm";
    return breathing(p, t);
  }

  // The chop: raise the axe, swing down hard, impact.
  function stateChop(p, t) {
    // t is local chop time in seconds; cycle 0.95 s
    var cyc = (t % 1.05) / 1.05;
    var raise = cyc < 0.52 ? ease.inOutCubic(cyc / 0.52) : 1;
    var strike = cyc < 0.52 ? 0 : ease.inQuart((cyc - 0.52) / 0.22);
    var swing = M.lerp(-1.85 * raise, 0.62, Math.min(1, strike));
    var recoil = cyc > 0.74 ? Math.sin((cyc - 0.74) / 0.26 * Math.PI) * 0.12 : 0;
    swing += recoil;
    p.armR.swing = swing;
    p.armL.swing = swing * 0.72;
    p.armR.bend = 0.5 - 0.34 * Math.min(1, strike);
    p.armL.bend = 0.5 - 0.3 * Math.min(1, strike);
    p.lean = 0.1 + 0.34 * Math.min(1, strike) - 0.1 * raise;
    p.torso.twist = -0.16 * Math.min(1, strike) + 0.1 * raise;
    p.crouch = 0.08 * Math.min(1, strike);
    p.head.drop = 0.12 * Math.min(1, strike);
    p.face.mood = "determined";
    return p;
  }

  function stateSurprise(p, t, since) {
    var u = M.clamp(since / 0.55, 0, 1);
    var pop = ease.outBack(u, 2.2);
    p.lean = M.lerp(0.0, -0.22, pop);
    p.head.tilt = M.lerp(0, -0.12, pop);
    p.head.turn = M.lerp(0, 0.2, pop);
    p.armL.swing = M.lerp(0.4, -0.9, pop);
    p.armR.swing = M.lerp(0.4, -1.05, pop);
    p.armL.bend = 0.9;
    p.armR.bend = 0.7;
    p.face.mood = "shock";
    p.face.brows = 1;
    p.face.mouthOpen = 1;
    p.shake = pop * (1 - u * 0.5);
    return p;
  }

  // Sitting by the pond, hands dropping then covering the face.
  function stateSit(p, t, handsOnFace, sadAmount) {
    p.crouch = 1;
    p.legs = { phase: 0, stride: 0, sit: 1 };
    p.x = Gax.Geo.C.woodcutterSitX;
    p.y = Gax.Geo.C.woodcutterSitY;
    p.lean = 0.06 + 0.2 * sadAmount;
    p.head.drop = 0.55 * handsOnFace + 0.16 * sadAmount;
    p.head.tilt = 0.05;
    var hf = handsOnFace;
    p.armR.swing = M.lerp(0.5, -0.72, hf);
    p.armL.swing = M.lerp(0.45, -0.66, hf);
    p.armR.bend = M.lerp(0.7, 2.05, hf);
    p.armL.bend = M.lerp(0.66, 2.0, hf);
    p.handsOnFace = hf;
    p.face.mood = hf > 0.4 ? "cry" : "sad";
    p.clothing.sway = 0.04 * Math.sin(t * 1.4);
    var sob = Math.sin(t * 7.4) * 0.5 + 0.5;
    p.y -= 2.4 * sob * hf;
    p.lean += 0.02 * sob * hf;
    p.clothing.sway += 0.02 * sob;
    return p;
  }

  // Refusing: a soft head shake + open palm.
  function stateRefuse(p, t, since, amount) {
    var shake = Math.sin(since * 9.2) * Math.exp(-since * 0.55) * amount;
    p.head.turn = 0.5 * shake + 0.16 * amount;
    p.head.tilt = -0.04 * amount;
    p.armR.swing = M.lerp(0.1, -1.28, amount);
    p.armR.bend = M.lerp(0.3, 0.62, amount);
    p.armL.swing = M.lerp(0.1, 0.26, amount);
    p.face.mood = "refuse";
    return breathing(p, t, 1 - amount * 0.6);
  }

  // Receiving the axe: hands come forward, then hug it to the chest.
  function stateAccept(p, t, since) {
    var a = ease.outCubic(M.clamp(since / 0.8, 0, 1));
    var hug = ease.outBack(M.clamp((since - 0.7) / 0.9, 0, 1), 1.4);
    p.armR.swing = M.lerp(-0.95, 0.42, hug) * (0.4 + 0.6 * a);
    p.armL.swing = M.lerp(-0.9, 0.34, hug) * (0.4 + 0.6 * a);
    p.armR.bend = M.lerp(0.9, 1.75, hug);
    p.armL.bend = M.lerp(0.85, 1.7, hug);
    p.lean = -0.08 * a;
    p.head.tilt = -0.06;
    p.head.drop = 0.1 + 0.18 * hug;
    p.face.mood = "smile";
    return breathing(p, t, 1.3);
  }

  function stateHappy(p, t) {
    p.armL.swing = -0.4 + Math.sin(t * 2.2) * 0.06;
    p.armR.swing = -0.36 + Math.sin(t * 2.2 + 0.8) * 0.06;
    p.armL.bend = 0.55;
    p.armR.bend = 0.95;
    p.face.mood = "grin";
    p.y -= Math.abs(Math.sin(t * 2.2)) * 5;
    return breathing(p, t, 1.4);
  }

  /**
   * Resolve the woodcutter pose for a scene-local time.
   * Spec: { state, t, tGlobal, since, dir, amount, handsOnFace, sad, holdAxe, axeVisible }
   */
  function poseWoodcutter(spec) {
    var p = basePose();
    var t = spec.t || 0;
    var state = spec.state || "idle";

    // Position first, so states can override it.
    if (state === "walk") {
      p.x = M.lerp(spec.fromX, spec.toX, ease.inOutSine(M.clamp(t / (spec.duration || 3), 0, 1)));
      p.y = Gax.Geo.C.woodcutter.y - Math.abs(Math.sin(t * 6.2)) * 4;
      stateWalk(p, t);
    } else if (state === "stop") {
      var u = M.clamp((spec.since || 0) / 0.6, 0, 1);
      applyWalk(p, (spec.duration || 3) * 6.2, 1 - ease.outCubic(u));
      p.x = spec.x;
      p.y = Gax.Geo.C.woodcutter.y;
      if (u >= 1) { stateIdle(p, t); }
    } else if (state === "chop") {
      p.x = spec.x == null ? Gax.Geo.C.woodcutter.x : spec.x;
      stateChop(p, t);
    } else if (state === "surprise") {
      p.x = spec.x == null ? Gax.Geo.C.woodcutter.x : spec.x;
      stateSurprise(p, t, spec.since || 0);
    } else if (state === "sit") {
      stateSit(p, t, spec.handsOnFace == null ? 1 : spec.handsOnFace, spec.sad == null ? 1 : spec.sad);
    } else if (state === "refuse") {
      p.x = spec.x == null ? Gax.Geo.C.woodcutter.x : spec.x;
      stateRefuse(p, t, spec.since || 0, spec.amount == null ? 1 : spec.amount);
    } else if (state === "accept") {
      p.x = spec.x == null ? Gax.Geo.C.woodcutter.x : spec.x;
      stateAccept(p, t, spec.since || 0);
    } else if (state === "happy") {
      p.x = spec.x == null ? Gax.Geo.C.woodcutter.x : spec.x;
      stateHappy(p, t);
    } else if (state === "lookAt") {
      p.x = spec.x == null ? Gax.Geo.C.woodcutter.x : spec.x;
      stateLookAt(p, t, spec.dir == null ? 1 : spec.dir);
    } else {
      p.x = spec.x == null ? Gax.Geo.C.woodcutter.x : spec.x;
      stateIdle(p, t);
    }

    if (spec.facing != null) { p.facing = spec.facing; }
    if (spec.axeMetal) { p.axeMetal = spec.axeMetal; }
    if (spec.axeVisible != null) { p.axeVisibility = spec.axeVisible; }

    // Eyes / mouth micro animation, always from absolute story time.
    p.face.blink = blinkAt(spec.tGlobal == null ? t : spec.tGlobal, 0.4);
    if (spec.faceOverride === "same") { /* keep */ }

    // Hand-held axe pivots exactly on the right hand (grip point).
    var grip = handAnchor(p);
    p.axeAt = { x: grip.x, y: grip.y, rot: grip.rot };
    p.axeVisible = p.axeVisibility > 0.001 && spec.axeInHand !== false;
    p.axeAlpha = p.axeVisibility;
    return p;
  }

  /* Right-hand grip anchor in world units, following the current joint values.
     This is the single function that attaches the axe to the hand and that the
     scenes use to compute the exact release point (scene continuity). */
  function handAnchor(p) {
    var B = Gax.Geo.C.body;
    var s = p.scale == null ? 1 : p.scale;
    var d = p.facing >= 0 ? 1 : -1;
    var lean = p.lean || 0;
    var a = lean + p.armR.swing;
    var b = a + p.armR.bend;
    var sx = p.x + d * B.shoulderHalf * s - Math.sin(lean) * (B.height - B.shoulderY) * s * 0.3;
    var sy = p.y - B.shoulderY * s;
    var ex = sx + Math.sin(a) * B.upperArm * s;
    var ey = sy + Math.cos(a) * B.upperArm * s;
    var hx = ex + Math.sin(b) * B.foreArm * s;
    var hy = ey + Math.cos(b) * B.foreArm * s;
    return { x: hx, y: hy, rot: b - p.armR.bend * 0.18, shoulder: { x: sx, y: sy }, elbow: { x: ex, y: ey } };
  }

  // ------------------------------------------------------------------ fairy
  function fairyBase() {
    return {
      x: Gax.Geo.C.fairyHome.x,
      y: Gax.Geo.C.fairyHome.y,
      scale: 1,
      visible: true,
      alpha: 1,
      hover: 0,
      armL: { swing: 0.5, bend: 0.9 },
      armR: { swing: 0.4, bend: 1.1 },
      head: { tilt: 0, turn: 0 },
      hair: 0,
      face: { mood: "smile", blink: 0 },
      cape: 0,
      glow: 1,
      axe: { visible: false, metal: "gold", angle: 0, lift: 0 }
    };
  }

  /**
   * poseFairy({ t, tGlobal, spec })
   * spec.present  : "gold" | "silver" | "iron" | "all" | null
   * spec.presentAmount : 0..1 how far the axe is presented
   * spec.surprised : 0..1
   */
  function poseFairy(spec) {
    var p = fairyBase();
    var t = spec.t || 0;
    p.x = Gax.Geo.C.fairyHome.x + (spec.dx || 0);
    p.y = Gax.Geo.C.fairyHome.y + (spec.dy || 0);
    p.hover = Math.sin(t * 1.35) * 13 + Math.sin(t * 0.7 + 1.1) * 5;
    p.scale = spec.scale == null ? 1 : spec.scale;
    if (spec.alpha != null) { p.alpha = spec.alpha; }
    if (spec.visible != null) { p.visible = spec.visible; }

    var present = spec.present || null;
    var amt = spec.presentAmount == null ? 0 : spec.presentAmount;
    var surprise = spec.surprised || 0;

    // Arms: one raised forward to present, the other softly out.
    p.armL.swing = 0.42 + 0.1 * Math.sin(t * 1.6);
    p.armL.bend = 0.95;
    if (present) {
      p.armR.swing = M.lerp(0.4, 0.92, amt);
      p.armR.bend = M.lerp(1.1, 1.62, amt);
    } else {
      p.armR.swing = 0.4 + 0.12 * Math.sin(t * 1.4 + 0.7);
      p.armR.bend = 1.05;
    }
    p.head.tilt = 0.06 * Math.sin(t * 0.9) - 0.1 * surprise;
    p.hair = Math.sin(t * 1.1) * 0.18;
    p.cape = 0.5 + 0.5 * Math.sin(t * 1.8);
    p.face.mood = surprise > 0.55 ? "wow" : "smile";
    p.face.blink = blinkAt(spec.tGlobal == null ? t : spec.tGlobal, 1.7);
    p.glow = spec.glow == null ? 1 : spec.glow;

    p.axe.visible = !!present && amt > 0.02;
    p.axe.metal = present === "gold" ? "gold" : (present === "silver" ? "silver" : "iron");
    p.axe.angle = M.lerp(0, -0.22, amt) + Math.sin(t * 1.2) * 0.03;
    p.axe.lift = M.lerp(-30, 0, amt);
    p.axe.all = present === "all";
    p.axeAt = fairyHandAnchor(p);
    return p;
  }

  function fairyHandAnchor(p) {
    var F = Gax.Geo.C.fairyBody;
    var s = p.scale;
    var y = p.y + p.hover;
    var sx = p.x + 13 * s;
    var sy = y - F.shoulderY * s;
    var a = p.armR.swing;
    var ex = sx + Math.sin(a) * F.armLen * s;
    var ey = sy + Math.cos(a) * F.armLen * s;
    var b = a + p.armR.bend;
    var hx = ex + Math.sin(b) * F.armLen * 0.9 * s;
    var hy = ey + Math.cos(b) * F.armLen * 0.9 * s;
    return { x: hx, y: hy, rot: b + p.axe.angle };
  }

  Gax.Anim = {
    MOODS: MOODS,
    blendFace: blendFace,
    basePose: basePose,
    fairyBase: fairyBase,
    poseWoodcutter: poseWoodcutter,
    poseFairy: poseFairy,
    handAnchor: handAnchor,
    fairyHandAnchor: fairyHandAnchor,
    blinkAt: blinkAt
  };
})(window.Gax = window.Gax || {});
