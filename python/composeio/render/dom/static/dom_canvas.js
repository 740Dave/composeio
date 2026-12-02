// ComposeUX DOM Canvas — the browser realization of the Layer-1 drawing
// contract ([CXC-DOM-CANVAS-SUBCLASS], realizing [CXC-R-DRAW-CONTRACT]).
//
// This is the FALLBACK realization path ([CXC-DOM-REALIZATION-SPLIT]): a
// layout/chrome widget that draws through the Canvas primitives renders here as
// DOM elements, exactly as it draws on Skia/SVG — no widget author knows a DOM
// backend exists.  Interactive CONTROLS do NOT come through here; they are
// realized as native elements by the control renderer registry (controls.js).
//
// A DOM tree is discrete addressable elements, not one painted raster, so this
// class carries an explicit STYLE/TRANSFORM STACK — {fillColor, strokeColor,
// strokeWidth, opacity, shadow, transform, font, parent} — pushed by save() and
// popped by restore().  Every geometry/text/image call builds its element(s)
// from the CURRENT top-of-stack state at call time.  translate/rotate/scale
// COMPOSE into the current transform matrix; clip_rect/clip_round_rect push an
// overflow:hidden / clip-path boundary that bounds every element created before
// the matching restore().
//
// Element map ([CXC-DOM-CANVAS-SUBCLASS] element-map): fill_rect/round ->
// positioned div; stroke -> bordered div; circle -> div border-radius:50%;
// arc/path -> inline <svg><path>; line -> inline <svg><line>; text -> span;
// image -> <img>; shadow -> box-shadow/filter; opacity -> CSS opacity.

(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.ComposeDomCanvas = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  function rgbaStr(r, g, b, a) {
    return "rgba(" + (r | 0) + "," + (g | 0) + "," + (b | 0) + "," +
      (a === undefined ? 1 : a / 255) + ")";
  }
  // 2x3 affine [a,b,c,d,e,f]; point (x,y) -> (a*x+c*y+e, b*x+d*y+f).
  const IDENTITY = [1, 0, 0, 1, 0, 0];
  function matMul(m, n) {
    return [
      m[0] * n[0] + m[2] * n[1],
      m[1] * n[0] + m[3] * n[1],
      m[0] * n[2] + m[2] * n[3],
      m[1] * n[2] + m[3] * n[3],
      m[0] * n[4] + m[2] * n[5] + m[4],
      m[1] * n[4] + m[3] * n[5] + m[5],
    ];
  }
  // Pattern shader degradation ([CXC-R-DRAW-PATTERN-SHADER]).
  const PATTERN_MAX_CELLS = 4096;
  const PATTERN_REC_NAMES = ["fill_rect", "stroke_rect", "fill_round_rect", "stroke_round_rect",
    "fill_circle", "stroke_circle", "fill_arc", "stroke_arc", "draw_line", "draw_path", "fill_path",
    "set_fill_color", "set_stroke_color", "set_stroke_width", "set_linear_gradient",
    "set_radial_gradient", "set_shadow", "clear_shadow", "set_opacity", "save", "restore",
    "save_layer", "translate", "rotate", "scale", "clip_rect", "clip_round_rect", "clip_path",
    "draw_text", "draw_image", "set_pattern_shader"];
  // One-time contract warnings ([CXC-R-DRAW-PRIMITIVES-ENVELOPE]): a missing
  // primitive DEGRADES and warns once per process; it never throws.
  const _warned = new Set();
  function warnOnce(key, msg) {
    if (_warned.has(key)) return;
    _warned.add(key);
    if (typeof console !== "undefined" && console.warn) console.warn("[CXC-R-DRAW] " + msg);
  }
  // Conservative bounds over every coordinate of a command list (control
  // points included; an arc adds a box of its radii) -> [x0, y0, x1, y1].
  function pathBounds(commands) {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    const add = (x, y) => { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); };
    for (const cmd of commands) {
      const k = cmd[0];
      if (k === "M" || k === "L") add(cmd[1], cmd[2]);
      else if (k === "C") { add(cmd[1], cmd[2]); add(cmd[3], cmd[4]); add(cmd[5], cmd[6]); }
      else if (k === "Q") { add(cmd[1], cmd[2]); add(cmd[3], cmd[4]); }
      else if (k === "A") { const r = 2 * Math.max(Math.abs(cmd[1]), Math.abs(cmd[2])); add(cmd[6] - r, cmd[7] - r); add(cmd[6] + r, cmd[7] + r); }
    }
    return x0 === Infinity ? [0, 0, 0, 0] : [x0, y0, x1, y1];
  }
  function matStr(m) {
    return "matrix(" + m[0] + "," + m[1] + "," + m[2] + "," + m[3] + "," + m[4] + "," + m[5] + ")";
  }

  class DomCanvas {
    // opts: {document, parent}.  parent is the host element the scene root is
    // appended under; document defaults to the global document.
    constructor(opts) {
      opts = opts || {};
      this.doc = opts.document || (typeof document !== "undefined" ? document : null);
      if (!this.doc) throw new Error("DomCanvas needs a document (browser or a DOM shim)");
      this.hostParent = opts.parent || (this.doc.body || null);
      this.root = null;
      this.size = { width: 0, height: 0 };
      this._fontScale = 1.0;
      this._state = this._freshState();
      this._stack = [];
      this._probe = null;          // measure_text probe element (lazy)
      this._pending = null;        // present() DocumentFragment batch
    }

    _freshState() {
      return {
        fillColor: rgbaStr(0, 0, 0, 255),
        strokeColor: rgbaStr(0, 0, 0, 255),
        strokeWidth: 1.0,
        opacity: 1.0,
        shadow: null,               // {css} or null
        gradient: null,             // {css} background fill or null
        pattern: null,              // {handle, x, y, m} degraded pattern paint
        transform: IDENTITY.slice(),
        font: { family: "sans-serif", size: 16.0, weight: "regular" },
        parent: null,               // current clip container (null => root)
      };
    }
    _parent() { return this._state.parent || this.root; }

    // Element placement: encode the CURRENT transform AND the element's own
    // (x,y) origin into ONE CSS matrix so rotate/scale/translate compose
    // correctly.  Element boxes are laid out at (0,0) then transformed.
    _placeTransform(x, y) {
      return matStr(matMul(this._state.transform, [1, 0, 0, 1, x, y]));
    }
    _newEl(tag) { return this.doc.createElement(tag); }
    _append(el) {
      if (this._pending) this._pending.appendChild(el);
      else this._parent().appendChild(el);
      return el;
    }
    _applyCommon(el, x, y) {
      const s = el.style;
      s.position = "absolute";
      s.left = "0px";
      s.top = "0px";
      s.transform = this._placeTransform(x, y);
      s.transformOrigin = "0 0";
      if (this._state.opacity !== 1.0) s.opacity = String(this._state.opacity);
      if (this._state.shadow) s.boxShadow = this._state.shadow;
      return el;
    }

    // -- Geometry ---------------------------------------------------------
    _rect(x, y, w, h, radius, filled) {
      const el = this._applyCommon(this._newEl("div"), x, y);
      el.style.width = w + "px";
      el.style.height = h + "px";
      if (radius) el.style.borderRadius = radius + "px";
      if (filled) {
        el.style.background = this._state.gradient ? this._state.gradient : this._state.fillColor;
      } else {
        el.style.border = this._state.strokeWidth + "px solid " + this._state.strokeColor;
        el.style.boxSizing = "border-box";
      }
      el.setAttribute("data-prim", filled ? (radius ? "fill_round_rect" : "fill_rect")
        : (radius ? "stroke_round_rect" : "stroke_rect"));
      return this._append(el);
    }
    fill_rect(x, y, w, h) {
      if (this._state.pattern) return this._patternFill([x, y, x + w, y + h], () => this.clip_rect(x, y, w, h));
      return this._rect(x, y, w, h, 0, true);
    }
    stroke_rect(x, y, w, h) { return this._rect(x, y, w, h, 0, false); }
    fill_round_rect(x, y, w, h, radius) {
      if (this._state.pattern) return this._patternFill([x, y, x + w, y + h], () => this.clip_round_rect(x, y, w, h, radius));
      return this._rect(x, y, w, h, radius, true);
    }
    stroke_round_rect(x, y, w, h, radius) { return this._rect(x, y, w, h, radius, false); }

    _circle(cx, cy, r, filled) {
      const el = this._applyCommon(this._newEl("div"), cx - r, cy - r);
      el.style.width = (2 * r) + "px";
      el.style.height = (2 * r) + "px";
      el.style.borderRadius = "50%";
      if (filled) el.style.background = this._state.gradient ? this._state.gradient : this._state.fillColor;
      else { el.style.border = this._state.strokeWidth + "px solid " + this._state.strokeColor; el.style.boxSizing = "border-box"; }
      el.setAttribute("data-prim", filled ? "fill_circle" : "stroke_circle");
      return this._append(el);
    }
    fill_circle(cx, cy, r) {
      if (this._state.pattern) return this._patternFill([cx - r, cy - r, cx + r, cy + r], () => this.clip_round_rect(cx - r, cy - r, 2 * r, 2 * r, r));
      return this._circle(cx, cy, r, true);
    }
    stroke_circle(cx, cy, r) { return this._circle(cx, cy, r, false); }

    // arc/path/line -> inline SVG (no pure-CSS primitive for arbitrary beziers)
    _svgWrap(prim) {
      const svg = this.doc.createElementNS(SVG_NS, "svg");
      svg.setAttribute("overflow", "visible");
      const el = this._applyCommon(svg, 0, 0);
      el.style.width = "0px"; el.style.height = "0px";
      el.setAttribute("data-prim", prim);
      return svg;
    }
    _arcPathD(cx, cy, r, a0, a1, sector) {
      const x0 = cx + r * Math.cos(a0), y0 = cy + r * Math.sin(a0);
      const x1 = cx + r * Math.cos(a1), y1 = cy + r * Math.sin(a1);
      const large = (Math.abs(a1 - a0) % (2 * Math.PI)) > Math.PI ? 1 : 0;
      const sweep = a1 > a0 ? 1 : 0;
      let d = "M " + x0 + " " + y0 + " A " + r + " " + r + " 0 " + large + " " + sweep + " " + x1 + " " + y1;
      if (sector) d += " L " + cx + " " + cy + " Z";
      return d;
    }
    fill_arc(cx, cy, r, a0, a1) {
      if (this._state.pattern) return this._patternFill([cx - r, cy - r, cx + r, cy + r], () => this.clip_rect(cx - r, cy - r, 2 * r, 2 * r));
      const svg = this._svgWrap("fill_arc");
      const p = this.doc.createElementNS(SVG_NS, "path");
      p.setAttribute("d", this._arcPathD(cx, cy, r, a0, a1, true));
      p.setAttribute("fill", this._state.fillColor);
      svg.appendChild(p);
      return this._append(svg);
    }
    stroke_arc(cx, cy, r, a0, a1) {
      const svg = this._svgWrap("stroke_arc");
      const p = this.doc.createElementNS(SVG_NS, "path");
      p.setAttribute("d", this._arcPathD(cx, cy, r, a0, a1, false));
      p.setAttribute("fill", "none");
      p.setAttribute("stroke", this._state.strokeColor);
      p.setAttribute("stroke-width", String(this._state.strokeWidth));
      svg.appendChild(p);
      return this._append(svg);
    }
    draw_line(x1, y1, x2, y2) {
      const svg = this._svgWrap("draw_line");
      const ln = this.doc.createElementNS(SVG_NS, "line");
      ln.setAttribute("x1", x1); ln.setAttribute("y1", y1);
      ln.setAttribute("x2", x2); ln.setAttribute("y2", y2);
      ln.setAttribute("stroke", this._state.strokeColor);
      ln.setAttribute("stroke-width", String(this._state.strokeWidth));
      svg.appendChild(ln);
      return this._append(svg);
    }
    _pathD(commands) {
      const parts = [];
      for (const cmd of commands) {
        const k = cmd[0];
        if (k === "M") parts.push("M " + cmd[1] + " " + cmd[2]);
        else if (k === "L") parts.push("L " + cmd[1] + " " + cmd[2]);
        else if (k === "C") parts.push("C " + cmd[1] + " " + cmd[2] + " " + cmd[3] + " " + cmd[4] + " " + cmd[5] + " " + cmd[6]);
        else if (k === "Q") parts.push("Q " + cmd[1] + " " + cmd[2] + " " + cmd[3] + " " + cmd[4]);
        else if (k === "A") parts.push("A " + cmd[1] + " " + cmd[2] + " " + cmd[3] + " " + (cmd[4] ? 1 : 0) + " " + (cmd[5] ? 1 : 0) + " " + cmd[6] + " " + cmd[7]);
        else if (k === "Z") parts.push("Z");
      }
      return parts.join(" ");
    }
    draw_path(commands) {
      const svg = this._svgWrap("draw_path");
      const p = this.doc.createElementNS(SVG_NS, "path");
      p.setAttribute("d", this._pathD(commands));
      p.setAttribute("fill", "none");
      p.setAttribute("stroke", this._state.strokeColor);
      p.setAttribute("stroke-width", String(this._state.strokeWidth));
      svg.appendChild(p);
      return this._append(svg);
    }
    // [CXC-R-DRAW-FILL-RULE] DECLARED DEGRADATION on this backend: the rule
    // is ignored and the path fills with the native (SVG default, nonzero)
    // rule; requesting evenodd warns once.  Treated as degraded until this
    // backend passes the conformance golden ([CXC-R-DRAW-PRIMITIVES-ENVELOPE]).
    fill_path(commands, rule) {
      if (this._state.pattern) {
        const b = pathBounds(commands || []);
        return this._patternFill(b, () => this.clip_path(commands, rule));
      }
      if (rule !== undefined && rule !== "nonzero") warnOnce("fill_rule", "fill_path rule '" + rule + "' ignored (native nonzero)");
      const svg = this._svgWrap("fill_path");
      const p = this.doc.createElementNS(SVG_NS, "path");
      p.setAttribute("d", this._pathD(commands));
      p.setAttribute("fill", this._state.gradient ? "currentColor" : this._state.fillColor);
      svg.appendChild(p);
      return this._append(svg);
    }

    // -- Style state ------------------------------------------------------
    set_fill_color(r, g, b, a) { this._state.fillColor = rgbaStr(r, g, b, a); this._state.gradient = null; this._state.pattern = null; }
    set_stroke_color(r, g, b, a) { this._state.strokeColor = rgbaStr(r, g, b, a); }
    set_stroke_width(w) { this._state.strokeWidth = w; }
    _gradStops(stops) {
      return stops.map((s) => rgbaStr(s.r, s.g, s.b, s.a === undefined ? 255 : s.a) + " " + (s.offset * 100) + "%").join(", ");
    }
    set_linear_gradient(x1, y1, x2, y2, stops) {
      const ang = Math.atan2(y2 - y1, x2 - x1) * 180 / Math.PI + 90;
      this._state.pattern = null;
      this._state.gradient = "linear-gradient(" + ang + "deg, " + this._gradStops(stops) + ")";
    }
    set_radial_gradient(cx, cy, r, stops) {
      this._state.pattern = null;
      this._state.gradient = "radial-gradient(circle at " + cx + "px " + cy + "px, " + this._gradStops(stops) + ")";
    }
    set_shadow(ox, oy, blur, color) {
      this._state.shadow = ox + "px " + oy + "px " + blur + "px " + rgbaStr(color[0], color[1], color[2], color[3]);
    }
    clear_shadow() { this._state.shadow = null; }
    set_opacity(a) { this._state.opacity = a; }

    // -- Transform & clip -------------------------------------------------
    // [CXC-R-DRAW-SAVE-LAYER] DECLARED DEGRADATION: save() then per-paint
    // alpha (the group alpha multiplies into the opacity of every paint until
    // the matching restore(), which pops it with the rest of the state).
    // Overlapping children bleed during a fade; one-time warning.
    save_layer(alpha) {
      let a = Number(alpha);
      if (!isFinite(a)) { warnOnce("layer_alpha", "save_layer alpha not numeric; using 1.0"); a = 1.0; }
      a = Math.max(0, Math.min(1, a));
      warnOnce("save_layer", "save_layer degraded to per-paint alpha");
      this.save();
      this._state.opacity = this._state.opacity * a;
    }
    save() { this._stack.push(Object.assign({}, this._state, { transform: this._state.transform.slice(), font: Object.assign({}, this._state.font) })); }
    restore() { if (this._stack.length) this._state = this._stack.pop(); }
    translate(dx, dy) { this._state.transform = matMul(this._state.transform, [1, 0, 0, 1, dx, dy]); }
    rotate(angle) { const c = Math.cos(angle), s = Math.sin(angle); this._state.transform = matMul(this._state.transform, [c, s, -s, c, 0, 0]); }
    scale(sx, sy) { this._state.transform = matMul(this._state.transform, [sx, 0, 0, sy, 0, 0]); }

    _clip(x, y, w, h, radius) {
      const el = this._applyCommon(this._newEl("div"), x, y);
      el.style.width = w + "px";
      el.style.height = h + "px";
      el.style.overflow = "hidden";
      if (radius) el.style.borderRadius = radius + "px";
      el.setAttribute("data-prim", radius ? "clip_round_rect" : "clip_rect");
      this._append(el);
      // subsequent draws (until restore) nest inside the clip box.  Their own
      // (x,y) are logical, but the clip box is already placed at (x,y) via the
      // CTM, so children re-offset by (-x,-y) inside it.
      this._state = Object.assign({}, this._state, {
        transform: matMul(this._state.transform, [1, 0, 0, 1, x, y]),
        parent: el,
      });
      // re-anchor so a child drawn at logical (x,y) lands at the clip's (0,0)
      this._state.transform = matMul(this._state.transform, [1, 0, 0, 1, -x, -y]);
      return el;
    }
    clip_rect(x, y, w, h) { return this._clip(x, y, w, h, 0); }
    clip_round_rect(x, y, w, h, radius) { return this._clip(x, y, w, h, radius); }
    // [CXC-R-DRAW-CLIP-PATH] DECLARED DEGRADATION: clip to the path's bounding
    // box via clip_rect (in the current transform); an empty path is an empty
    // clip.  One-time warning.
    clip_path(commands, rule) {
      warnOnce("clip_path", "clip_path degraded to its bounding box");
      const b = pathBounds(commands || []);
      if (b[2] <= b[0] || b[3] <= b[1]) return this._clip(0, 0, 0, 0, 0);
      return this._clip(b[0], b[1], b[2] - b[0], b[3] - b[1], 0);
    }


    // -- Pattern shader ([CXC-R-DRAW-PATTERN-SHADER]) -----------------------
    // DECLARED DEGRADATION: begin_pattern .. end_pattern RECORD the calls
    // (instance methods shadowed by a recorder); a fill under the pattern
    // replays the tile once per cell (save, the matrix, translate to the
    // cell, clip_rect on the cell, the tile, restore) inside a clip to the
    // shape, capped at 4096 cells.  Seams at cell edges are the known cost.
    begin_pattern(w, h) {
      if (this._patRec) {
        warnOnce("pattern_nested", "nested begin_pattern ignored (and its end_pattern)");
        this._patRec.depth += 1;
        return;
      }
      const fw = Number(w), fh = Number(h);
      const ok = isFinite(fw) && isFinite(fh) && fw > 0 && fh > 0;
      if (!ok) warnOnce("pattern_size", "begin_pattern size <= 0 or non-numeric; records nothing, fills paint nothing");
      const rec = { ops: [], w: fw, h: fh, ok: ok, depth: 0 };
      for (const n of PATTERN_REC_NAMES) this[n] = (...a) => { rec.ops.push([n, a]); };
      this._patRec = rec;
    }
    end_pattern() {
      const rec = this._patRec;
      if (!rec) { warnOnce("pattern_end", "end_pattern without begin_pattern: null handle"); return null; }
      if (rec.depth > 0) { rec.depth -= 1; return null; }
      for (const n of PATTERN_REC_NAMES) delete this[n];
      this._patRec = null;
      return rec.ok ? { ops: rec.ops, w: rec.w, h: rec.h } : null;
    }
    set_pattern_shader(handle, x, y, matrix) {
      warnOnce("pattern_shader", "pattern shader degraded to one tile replay per cell (hairline seams at cell edges)");
      let m = null;
      if (matrix && matrix.length === 6 && matrix.every((v) => isFinite(Number(v)))) {
        m = matrix.map(Number);
        if (m[0] * m[3] - m[1] * m[2] === 0) m = null;
      }
      if (!m) warnOnce("pattern_matrix", "set_pattern_shader matrix is not invertible or not numeric: fills paint nothing");
      this._state.pattern = { handle: handle, x: Number(x), y: Number(y), m: m };
    }
    _patternFill(bounds, clip) {
      const p = this._state.pattern;
      if (!p.handle || !p.m) return null;
      const [a, b, c, d, e, f] = p.m;
      const det = a * d - b * c;
      const inv = [d / det, -b / det, -c / det, a / det, (c * f - d * e) / det, (b * e - a * f) / det];
      const us = [], vs = [];
      for (const [px, py] of [[bounds[0], bounds[1]], [bounds[2], bounds[1]], [bounds[2], bounds[3]], [bounds[0], bounds[3]]]) {
        us.push(inv[0] * px + inv[2] * py + inv[4]);
        vs.push(inv[1] * px + inv[3] * py + inv[5]);
      }
      const w = p.handle.w, h = p.handle.h;
      const i0 = Math.floor((Math.min(...us) - p.x) / w);
      const i1 = Math.max(i0, Math.ceil((Math.max(...us) - p.x) / w) - 1);
      const j0 = Math.floor((Math.min(...vs) - p.y) / h);
      const j1 = Math.max(j0, Math.ceil((Math.max(...vs) - p.y) / h) - 1);
      if ((i1 - i0 + 1) * (j1 - j0 + 1) > PATTERN_MAX_CELLS) {
        warnOnce("pattern_cells", "degraded pattern fill needs more than " + PATTERN_MAX_CELLS + " cells: paints nothing");
        return null;
      }
      this.save();
      this._state.pattern = null;
      clip();
      for (let j = j0; j <= j1; j++) {
        for (let i = i0; i <= i1; i++) {
          this.save();
          this._state.transform = matMul(this._state.transform, p.m);
          this.translate(p.x + i * w, p.y + j * h);
          this.clip_rect(0, 0, w, h);
          for (const [n, args] of p.handle.ops) this[n](...args);
          this.restore();
        }
      }
      this.restore();
      return null;
    }

    // -- Text -------------------------------------------------------------
    set_font_scale(scale) { this._fontScale = scale || 1.0; }
    set_font(family, size, weight) {
      this._state.font = { family: family, size: size * this._fontScale, weight: weight || "regular" };
    }
    _cssFont(f) {
      const w = f.weight === "bold" ? "700" : f.weight === "medium" ? "500" : "400";
      return w + " " + f.size + "px " + f.family;
    }
    draw_text(text, x, y, align) {
      const el = this._applyCommon(this._newEl("span"), x, y);
      const f = this._state.font;
      el.style.font = this._cssFont(f);
      el.style.color = this._state.fillColor;
      el.style.whiteSpace = "pre";
      el.style.lineHeight = "1";
      // (x,y) is the text BASELINE on the Canvas contract; place the span so
      // its baseline sits at y by offsetting up by the ascent (~0.8em).
      el.style.transform = matStr(matMul(this._state.transform, [1, 0, 0, 1, x, y - f.size * 0.8]));
      if (align === "center") el.style.transform += " translateX(-50%)";
      else if (align === "right") el.style.transform += " translateX(-100%)";
      el.setAttribute("data-prim", "draw_text");
      el.textContent = text;
      return this._append(el);
    }
    measure_text(text) {
      const f = this._state.font;
      // Synchronous DOM measurement against a hidden probe carrying the SAME
      // font ([CXC-DOM-CANVAS-SUBCLASS] measure-text-decision).  A real browser
      // returns the actual rendering metrics; a layout-less headless DOM
      // (jsdom/shim) returns 0, so fall back to an advance estimate and mark
      // the metric as approximate (glass verification covers the real path).
      if (!this._probe) {
        this._probe = this._newEl("span");
        const ps = this._probe.style;
        ps.position = "absolute"; ps.visibility = "hidden"; ps.whiteSpace = "pre";
        ps.left = "-9999px"; ps.top = "-9999px";
        (this.doc.body || this._parent()).appendChild(this._probe);
      }
      this._probe.style.font = this._cssFont(f);
      this._probe.textContent = text;
      let w = 0, h = f.size;
      const rect = this._probe.getBoundingClientRect ? this._probe.getBoundingClientRect() : null;
      if (rect && rect.width > 0) { w = rect.width; h = rect.height || f.size; }
      else { w = text.length * f.size * 0.5; }         // headless fallback
      return { width: w, height: h, ascent: f.size * 0.8, descent: f.size * 0.2, approximate: !(rect && rect.width > 0) };
    }

    // -- Image ------------------------------------------------------------
    draw_image(handle, x, y, w, h) {
      const el = this._applyCommon(this._newEl("img"), x, y);
      el.style.width = w + "px"; el.style.height = h + "px";
      if (handle && handle.src) el.setAttribute("src", handle.src);
      el.setAttribute("data-prim", "draw_image");
      return this._append(el);
    }
    load_image(uri) { return { src: uri }; }
    decode_image(data) {
      // bytes -> a handle.  A browser wraps them in a Blob URL; a headless shim
      // just carries the length so a test can assert a decode happened.
      if (typeof Blob !== "undefined" && typeof URL !== "undefined" && URL.createObjectURL) {
        try { return { src: URL.createObjectURL(new Blob([data])) }; } catch (e) { /* fall through */ }
      }
      return { src: null, bytes: (data && data.length) || 0 };
    }

    // -- Surface ----------------------------------------------------------
    create_surface(width, height) {
      this.size = { width: width, height: height };
      this.root = this._newEl("div");
      this.root.style.position = "relative";
      this.root.style.width = width + "px";
      this.root.style.height = height + "px";
      this.root.setAttribute("data-compose-root", "1");
      if (this.hostParent) this.hostParent.appendChild(this.root);
      return this.root;
    }
    present() {
      // DOM mutations are already live; batch a same-frame fragment if one was
      // opened.  A raster backend flushes pixels here — the DOM equivalent is a
      // single fragment append to avoid one reflow per draw call.
      if (this._pending && this.root) { this._parent().appendChild(this._pending); this._pending = null; }
    }
    present_partial(rects) { this.present(); }
    get_surface_size() { return { width: this.size.width, height: this.size.height }; }

    // -- convenience for the runtime: clear the whole surface -------------
    clear() {
      if (this.root) { while (this.root.firstChild) this.root.removeChild(this.root.firstChild); }
      this._state = this._freshState();
      this._stack = [];
    }
  }

  DomCanvas.matMul = matMul;
  DomCanvas.IDENTITY = IDENTITY;
  return DomCanvas;
});
