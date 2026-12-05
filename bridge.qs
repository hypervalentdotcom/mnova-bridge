/* mnova-bridge: functions called by server.py through
 *   MestReNova.exe bridge.qs -sf "function,outPath,selector,arg1,..." -w
 * Each function writes {ok, data, errors} as JSON to outPath.
 * Arguments arrive as strings. selector picks the spectrum:
 *   "-" = active (selected) spectrum, "3" = index from mb_listSpectra,
 *   otherwise matched (case-insensitive) against nucleus ("13C"), experiment ("DEPT-135",
 *   "JMOD", "COSY"), title substring or uuid. Must match exactly one spectrum.
 */

var NO_SPECTRUM_MSG = "No valid active NMR spectrum: open a spectrum in Mnova and select it (click on it), or pass a spectrum selector.";

function mb_write(outPath, r) {
  var f = new File(outPath);
  f.open(File.WriteOnly);
  var s = new TextStream(f);
  s.write(JSON.stringify(r));
  f.close();
}

// Runs body(r) with error capture; body may set r.data and push to r.errors.
function mb_run(outPath, body) {
  var r = {ok: false, data: {}, errors: []};
  try {
    body(r);
    if (r.ok === false && r.errors.length === 0) r.ok = true;
  } catch (e) {
    r.ok = false;
    r.errors.push(String(e));
  }
  try { mb_write(outPath, r); } catch (e2) { /* nothing else we can do */ }
}

function mb_num(x, name) {
  var n = Number(x);
  if (isNaN(n)) throw "Invalid number for " + name + ": " + x;
  return n;
}

/* ---------- spectrum discovery / selection ---------- */

function mb_activeUuid() {
  try { return String(nmr.activeSpectrum().uuid); } catch (e) { return ""; }
}

function mb_describe(spec, item, index, page, activeUuid) {
  var o = {index: index, page: page + 1, dim: spec.dimCount, title: null, nucleus: null, nucleus_f1: null,
           experiment: null, pulse_sequence: null, solvent: null, frequency_mhz: null, active: false, uuid: null};
  try { o.title = String(spec.title); } catch (e) {}
  try { o.uuid = String(item.uuid); o.active = (o.uuid === activeUuid); } catch (e) {}
  try { o.experiment = String(spec.experimentType); } catch (e) {}
  try { o.pulse_sequence = String(spec.getParam("Pulse Sequence")); } catch (e) {}
  try { o.solvent = String(spec.getParam("Solvent")); } catch (e) {}
  try { o.frequency_mhz = spec.frequency(); } catch (e) {}
  if (o.dim > 1) {
    try { o.nucleus = String(spec.nucleus(2, false)); } catch (e) {}   // direct dimension (F2)
    try { o.nucleus_f1 = String(spec.nucleus(1, false)); } catch (e) {}
  } else {
    try { o.nucleus = String(spec.nucleus(false)); } catch (e) {}
  }
  return o;
}

// Returns [{spec, info}] for every NMR spectrum of the active document, in page order.
function mb_allSpectra() {
  var out = [];
  var d = Application.mainWindow.activeDocument;
  if (d == undefined) return out;
  var act = mb_activeUuid();
  for (var p = 0; p < d.pageCount(); p++) {
    var pg = d.page(p);
    for (var i = 0; i < pg.itemCount(); i++) {
      var it = pg.item(i);
      if (String(it.name) !== "NMR Spectrum") continue;
      var s;
      try { s = new NMRSpectrum(it); if (!s.isValid()) continue; } catch (e) { continue; }
      out.push({spec: s, info: mb_describe(s, it, out.length, p, act)});
    }
  }
  return out;
}

function mb_matches(info, key) {
  var k = key.toLowerCase();
  var fields = [info.nucleus, info.experiment, info.pulse_sequence, info.title, info.uuid];
  if (info.nucleus_f1 && info.nucleus) fields.push(info.nucleus_f1 + "-" + info.nucleus, info.nucleus + "-" + info.nucleus_f1);
  for (var i = 0; i < fields.length; i++) {
    var f = fields[i];
    if (f === null || f === undefined) continue;
    f = String(f).toLowerCase();
    if (f === k) return 2;                 // exact match
    if (f.indexOf(k) >= 0) return 1;       // substring
  }
  return 0;
}

function mb_brief(info) {
  return "#" + info.index + " " + info.nucleus + " " + info.experiment + " '" + info.title + "' (page " + info.page + ")";
}

// Selects the spectrum and records which one in r.data.spectrum_used.
function mb_spectrum(sel, r) {
  var key = (sel === undefined || sel === null) ? "-" : String(sel).replace(/^\s+|\s+$/g, "");
  var all = mb_allSpectra();
  var chosen = null;
  if (key === "-" || key === "") {
    var spec;
    try { spec = new NMRSpectrum(nmr.activeSpectrum()); } catch (e) { throw NO_SPECTRUM_MSG; }
    var valid = false;
    try { valid = spec.isValid(); } catch (e2) {}
    if (!valid) throw NO_SPECTRUM_MSG;
    var act = mb_activeUuid();
    for (var a = 0; a < all.length; a++) if (all[a].info.uuid === act) chosen = all[a];
    if (chosen === null) chosen = {spec: spec, info: {index: null, dim: spec.dimCount, active: true}};
  } else if (/^\d+$/.test(key)) {
    var n = Number(key);
    if (n < 0 || n >= all.length) throw "No spectrum #" + n + ": the document has " + all.length + " spectra (indices 0-" + (all.length - 1) + ").";
    chosen = all[n];
  } else {
    var exact = [], partial = [];
    for (var j = 0; j < all.length; j++) {
      var m = mb_matches(all[j].info, key);
      if (m === 2) exact.push(all[j]); else if (m === 1) partial.push(all[j]);
    }
    var cands = exact.length > 0 ? exact : partial;
    if (cands.length === 0) {
      var names = []; for (var q = 0; q < all.length; q++) names.push(mb_brief(all[q].info));
      throw "No spectrum matches '" + key + "'. Available: " + names.join("; ");
    }
    if (cands.length > 1) {
      var act2 = null;
      for (var c = 0; c < cands.length; c++) if (cands[c].info.active) act2 = cands[c];
      if (act2 === null) {
        var cn = []; for (var w = 0; w < cands.length; w++) cn.push(mb_brief(cands[w].info));
        throw "'" + key + "' matches " + cands.length + " spectra: " + cn.join("; ") + ". Use the index.";
      }
      chosen = act2;   // ambiguous but one of them is the selected one: take it
    } else {
      chosen = cands[0];
    }
  }
  if (r) r.data.spectrum_used = chosen.info;
  return chosen.spec;
}

function mb_require1D(spec, what) {
  if (spec.dimCount !== 1) throw what + " is only available for 1D spectra (this one is " + spec.dimCount + "D).";
}

function mb_refresh(spec) {
  try { spec.update(); } catch (e) {}
  try { Application.mainWindow.activeDocument.update(); } catch (e2) {}
}

function mb_multiplets(spec) {
  var out = [];
  var m = spec.multiplets();
  for (var j = 0; j < m.count; j++) {
    var x = m.at(j);
    var o = {delta: x.delta, range_min: x.rangeMin, range_max: x.rangeMax, category: x.category, nH: x.nH, integral: null, J: null};
    try { o.integral = x.integralValue(); } catch (e) {}
    try {
      var jl = new JList(x.jList(true));
      o.J = [];
      for (var q = 0; q < jl.length; q++) o.J.push(jl.at(q));
    } catch (e2) { o.J = null; o.J_note = "J list not readable: " + e2; }
    out.push(o);
  }
  return out;
}

function mb_integrals(spec) {
  var ig = spec.integrals();
  var norm = null;
  try { norm = ig.normValue; } catch (e) {}
  var list = [];
  var dim = spec.dimCount;
  for (var i = 0; i < ig.count; i++) {
    var g = ig.at(i);
    var o = {raw: null, normalized: null};
    try {
      if (dim > 1) { o.f2_from = g.rangeMin(2); o.f2_to = g.rangeMax(2); o.f1_from = g.rangeMin(1); o.f1_to = g.rangeMax(1); }
      else { o.from_ppm = g.rangeMin(1); o.to_ppm = g.rangeMax(1); }
    } catch (e1) {}
    try { o.raw = g.integralValue(); } catch (e2) {}
    try { if (norm !== null && norm !== undefined) o.normalized = g.integralValue(norm); } catch (e3) {}
    list.push(o);
  }
  return {norm_value: norm, integrals: list};
}

/* ---------- read tools ---------- */

function mb_listSpectra(outPath) {
  mb_run(outPath, function (r) {
    var all = mb_allSpectra();
    var list = [];
    for (var i = 0; i < all.length; i++) {
      var o = all[i].info, s = all[i].spec;
      try { o.n_peaks = s.peaks().count; } catch (e) {}
      try { o.n_multiplets = s.multiplets().count; } catch (e) {}
      try { o.n_integrals = s.integrals().count; } catch (e) {}
      list.push(o);
    }
    try { r.data.pages = Application.mainWindow.activeDocument.pageCount(); } catch (e) {}
    r.data.spectra = list;
    r.ok = true;
  });
}

function mb_getState(outPath, sel) {
  mb_run(outPath, function (r) {
    var d = r.data;
    try { d.version = Application.version.full; } catch (e) { r.errors.push("version: " + e); }
    try { var doc = Application.mainWindow.activeDocument; d.has_document = (doc != undefined); d.pages = doc.pageCount(); } catch (e2) { d.has_document = false; }
    try { d.n_spectra = mb_allSpectra().length; } catch (e) {}
    var spec = null;
    try { spec = mb_spectrum(sel, r); } catch (e3) { d.spectrum = null; d.message = String(e3); r.ok = true; return; }
    var s = {dim: spec.dimCount};
    try { s.nucleus = (spec.dimCount > 1) ? spec.nucleus(2, false) : spec.nucleus(false); } catch (e) { r.errors.push("nucleus: " + e); }
    try { if (spec.dimCount > 1) s.nucleus_f1 = spec.nucleus(1, false); } catch (e) {}
    try { s.frequency_mhz = spec.frequency(); } catch (e) { r.errors.push("frequency: " + e); }
    try { s.solvent = spec.getParam("Solvent"); } catch (e) { r.errors.push("solvent: " + e); }
    try { s.title = spec.title; } catch (e) {}
    try { if (spec.dimCount > 1) s.n_points = {f2: spec.count(2), f1: spec.count(1)}; else s.n_points = spec.count(1); } catch (e) {}
    try { s.scale_limits = spec.getScaleLimits(); } catch (e) { r.errors.push("scale: " + e); }
    try { s.full_scale_limits = spec.getFullScaleLimits(); } catch (e) {}
    try { if (spec.dimCount > 1) s.frequency_f1_mhz = spec.frequency(1); } catch (e) {}
    try { if (spec.dimCount > 1) s.frequency_mhz = spec.frequency(2); } catch (e) {}
    try { s.n_peaks = spec.peaks().count; } catch (e) { r.errors.push("peaks: " + e); }
    try { s.n_multiplets = spec.multiplets().count; } catch (e) {}
    try { s.n_integrals = spec.integrals().count; } catch (e) { r.errors.push("integrals: " + e); }
    d.spectrum = s;
    r.ok = true;
  });
}

function mb_getMultiplets(outPath, sel) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    mb_require1D(spec, "Multiplet analysis");
    r.data.multiplets = mb_multiplets(spec);
    r.ok = true;
  });
}

function mb_getPeaks(outPath, sel, maxN) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    var n = mb_num(maxN, "max_n");
    var twoD = spec.dimCount > 1;
    var pk = spec.peaks();
    var all = [];
    for (var i = 0; i < pk.count; i++) {
      var k = pk.at(i);
      var o = {intensity: k.intensity};
      if (twoD) {
        try { o.delta_f2 = k.delta(2); o.delta_f1 = k.delta(1); } catch (e) { o.delta_note = String(e); }
      } else {
        o.delta = k.delta();
        try { o.width = k.width(); } catch (e) {} // units as returned by Mnova (looks like ppm)
      }
      try { o.type = k.type; } catch (e) {}
      all.push(o);
    }
    all.sort(function (a, b) { return Math.abs(b.intensity) - Math.abs(a.intensity); });
    r.data.total = all.length;
    r.data.peaks = all.slice(0, n).sort(function (a, b) { return twoD ? (b.delta_f2 - a.delta_f2) : (b.delta - a.delta); });
    r.ok = true;
  });
}

function mb_getIntegrals(outPath, sel) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    var res = mb_integrals(spec);
    r.data.norm_value = res.norm_value;
    r.data.integrals = res.integrals;
    r.ok = true;
  });
}

function mb_getRegion(outPath, sel, fromPpm, toPpm, maxPoints) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    mb_require1D(spec, "get_region");
    var a = mb_num(fromPpm, "from_ppm"), b = mb_num(toPpm, "to_ppm"), mp = Math.max(2, mb_num(maxPoints, "max_points"));
    var pa = Math.round(spec.unitsToUnits("ppm", "pt", a, 1));
    var pb = Math.round(spec.unitsToUnits("ppm", "pt", b, 1));
    var lo = Math.max(0, Math.min(pa, pb)), hi = Math.min(spec.count(1) - 1, Math.max(pa, pb));
    var n = hi - lo + 1;
    var stride = Math.max(1, Math.ceil(n / mp));
    var ppm = [], y = [];
    for (var i = lo; i <= hi; i += stride) {
      // keep the max |y| inside each bucket so narrow peaks survive downsampling
      var best = i, bestV = spec.real(i);
      for (var k = i + 1; k < Math.min(i + stride, hi + 1); k++) { var v = spec.real(k); if (Math.abs(v) > Math.abs(bestV)) { bestV = v; best = k; } }
      ppm.push(spec.unitsToUnits("pt", "ppm", best, 1));
      y.push(bestV);
    }
    r.data.from_ppm = a; r.data.to_ppm = b; r.data.n_source_points = n; r.data.stride = stride;
    r.data.ppm = ppm; r.data.intensity = y;
    r.ok = true;
  });
}

// 2D only: intensity grid over F2 [f2From,f2To] x F1 [f1From,f1To], at most maxF2 x maxF1 cells.
// Each cell keeps the value of largest |intensity| (sign preserved). In 2D, dim 2 = F2 (direct), dim 1 = F1.
function mb_getRegion2D(outPath, sel, f2From, f2To, f1From, f1To, maxF2, maxF1) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    if (spec.dimCount !== 2) throw "get_region_2d needs a 2D spectrum (this one is " + spec.dimCount + "D).";
    var mx = Math.max(2, mb_num(maxF2, "max_f2")), my = Math.max(2, mb_num(maxF1, "max_f1"));
    var x0 = Math.round(spec.unitsToUnits("ppm", "pt", mb_num(f2From, "f2_from"), 2));
    var x1 = Math.round(spec.unitsToUnits("ppm", "pt", mb_num(f2To, "f2_to"), 2));
    var y0 = Math.round(spec.unitsToUnits("ppm", "pt", mb_num(f1From, "f1_from"), 1));
    var y1 = Math.round(spec.unitsToUnits("ppm", "pt", mb_num(f1To, "f1_to"), 1));
    var nx = spec.count(2), ny = spec.count(1);
    var xl = Math.max(0, Math.min(x0, x1)), xh = Math.min(nx - 1, Math.max(x0, x1));
    var yl = Math.max(0, Math.min(y0, y1)), yh = Math.min(ny - 1, Math.max(y0, y1));
    var sx = Math.max(1, Math.ceil((xh - xl + 1) / mx)), sy = Math.max(1, Math.ceil((yh - yl + 1) / my));
    var f2 = [], f1 = [], grid = [], gmax = 0;
    for (var i = xl; i <= xh; i += sx) f2.push(spec.unitsToUnits("pt", "ppm", Math.min(i + (sx - 1) / 2, xh), 2));
    for (var j = yl; j <= yh; j += sy) {
      f1.push(spec.unitsToUnits("pt", "ppm", Math.min(j + (sy - 1) / 2, yh), 1));
      var row = [];
      for (var i2 = xl; i2 <= xh; i2 += sx) {
        var best = 0;
        for (var jj = j; jj < Math.min(j + sy, yh + 1); jj++)
          for (var ii = i2; ii < Math.min(i2 + sx, xh + 1); ii++) { var v = spec.real(jj, ii); if (Math.abs(v) > Math.abs(best)) best = v; }
        if (Math.abs(best) > gmax) gmax = Math.abs(best);
        row.push(best);
      }
      grid.push(row);
    }
    r.data.f2_ppm = f2; r.data.f1_ppm = f1; r.data.grid_rows_are_f1 = true;
    r.data.max_abs = gmax; r.data.intensity = grid;
    r.data.points_per_cell = {f2: sx, f1: sy};
    r.ok = true;
  });
}

// For 2D: (fromPpm,toPpm) zoom F2 (direct, horizontal); (f1From,f1To) zoom F1 when given ("-" = unchanged).
function mb_show(outPath, sel, fromPpm, toPpm, full, f1From, f1To) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    // bring the spectrum's page to front when possible
    try { var pg = r.data.spectrum_used.page; if (pg) Application.mainWindow.activeDocument.setCurPageIndex(pg - 1); } catch (e) {}
    if (String(full) === "1") {
      try { spec.zoom(); } catch (e1) {
        try { var lim = spec.getFullScaleLimits(); spec.horzZoom(lim.fromX, lim.toX); } catch (e2) { Application.mainWindow.doAction("action_View_Zoom_FullSpec"); }
      }
    } else {
      spec.horzZoom(mb_num(fromPpm, "from_ppm"), mb_num(toPpm, "to_ppm"));
      if (spec.dimCount > 1 && f1From !== undefined && String(f1From) !== "-") {
        spec.vertZoom(mb_num(f1From, "f1_from_ppm"), mb_num(f1To, "f1_to_ppm"));
      }
    }
    mb_refresh(spec);
    r.data.scale_limits = spec.getScaleLimits();
    r.ok = true;
  });
}

/* ---------- write tools ---------- */

function mb_procStep(spec, r, label, params) {
  var p = new NMRProcessing(spec.proc);
  for (var k in params) p.setParameter(k, params[k]);
  var ok = spec.process(p);
  r.data.steps.push({step: label, ok: ok !== false});
}

// axis: "x"/"f2" (direct, horizontal) or "f1" (indirect, 2D only). autotune "1": snap to the local
// maximum within +-tol ppm of oldPpm (1D only). In 2D, dim 2 = F2 and dim 1 = F1; in 1D, dim 1.
function mb_setReference(outPath, sel, oldPpm, newPpm, axis, autotune, tol) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    var o = mb_num(oldPpm, "old_ppm"), n = mb_num(newPpm, "new_ppm");
    var ax = String(axis || "f2").toLowerCase();
    var dim;
    if (spec.dimCount === 1) {
      if (ax === "f1") throw "A 1D spectrum has no F1 axis.";
      dim = 1;
    } else {
      dim = (ax === "f1") ? 1 : 2;
    }
    var at = (String(autotune) === "1") && spec.dimCount === 1;
    var t = (tol === undefined || String(tol) === "-") ? 0.05 : mb_num(tol, "tolerance");
    r.data.steps = [];
    // turn off solvent referencing so it does not override the manual reference later
    try { mb_procStep(spec, r, "ref_by_solvent_off", {"Ref.ReferenceBySolvent": false}); } catch (e) { r.data.steps.push({step: "ref_by_solvent_off", ok: false, note: String(e)}); }
    var before = spec.getScaleLimits();
    if (at) spec.reference(dim, o, n, true, t, ""); else spec.reference(dim, o, n, false);
    mb_refresh(spec);
    var after = spec.getScaleLimits();
    r.data.axis = (spec.dimCount === 1) ? "x" : (dim === 2 ? "f2" : "f1");
    r.data.autotune = at;
    r.data.scale_before = before; r.data.scale_after = after;
    r.data.applied_shift_ppm = (dim === 1 && spec.dimCount === 2) ? (after.fromY - before.fromY) : (after.fromX - before.fromX);
    r.ok = true;
  });
}

function mb_process(outPath, sel, stepsStr) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    var steps = String(stepsStr).split("+");
    r.data.steps = [];
    for (var i = 0; i < steps.length; i++) {
      var st = steps[i];
      try {
        if (st === "auto_phase") mb_procStep(spec, r, st, {"PC.Method": "Regions Analysis"});
        else if (st === "baseline") mb_procStep(spec, r, st, {"BC.Apply": true, "BC.algorithm": "Bernstein", "BC.PolyOrder": 3});
        else if (st === "reference_solvent") mb_procStep(spec, r, st, {"Ref.ReferenceBySolvent": true});
        else if (st === "peak_picking") mb_procStep(spec, r, st, {"PP.Apply": true, "PP.Method": "GSD", "PP.AutoClassify": true});
        else if (st === "multiplet_analysis") {
          mb_require1D(spec, "multiplet_analysis");
          mb_procStep(spec, r, "mult_reset", {"Mult.Apply": false}); mb_procStep(spec, r, st, {"Mult.Apply": true});
        }
        else if (st === "auto_integration") mb_procStep(spec, r, st, {"integration.method": "Auto", "integration.apply": true});
        else r.errors.push("unknown step: " + st);
      } catch (e) { r.errors.push(st + ": " + e); }
    }
    mb_refresh(spec);
    try { r.data.n_peaks = spec.peaks().count; r.data.n_multiplets = spec.multiplets().count; r.data.n_integrals = spec.integrals().count; } catch (e) {}
    r.ok = r.errors.length === 0;
  });
}

function mb_addIntegral(outPath, sel, fromPpm, toPpm) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    mb_require1D(spec, "add_integral");
    var a = mb_num(fromPpm, "from_ppm"), b = mb_num(toPpm, "to_ppm");
    var intList = new Integrals(spec.integrals());
    var newInt = new Integral(spec, new SpectrumRegion(Math.min(a, b), Math.max(a, b)), false);
    intList.append(newInt);
    spec.setIntegrals(intList);
    spec.process();
    mb_refresh(spec);
    r.data.added_raw = newInt.integralValue();
    var st = mb_integrals(spec);
    r.data.norm_value = st.norm_value;
    r.data.integrals = st.integrals;
    r.ok = true;
  });
}

// Remove the integral(s) lying inside [fromPpm,toPpm] (or, if none lies inside, the one overlapping it most).
function mb_removeIntegral(outPath, sel, fromPpm, toPpm) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    mb_require1D(spec, "remove_integral");
    var a = mb_num(fromPpm, "from_ppm"), b = mb_num(toPpm, "to_ppm");
    var lo = Math.min(a, b), hi = Math.max(a, b), eps = 1e-6;
    var intList = new Integrals(spec.integrals());
    var toRemove = [], best = -1, bestOv = 0;
    for (var i = 0; i < intList.count; i++) {
      var g = intList.at(i), gmin = g.rangeMin(1), gmax = g.rangeMax(1);
      if (gmin >= lo - eps && gmax <= hi + eps) toRemove.push(i);
      var ov = Math.min(hi, gmax) - Math.max(lo, gmin);
      if (ov > bestOv) { bestOv = ov; best = i; }
    }
    if (toRemove.length === 0 && best >= 0) toRemove.push(best);
    if (toRemove.length === 0) throw "No integral inside or overlapping " + lo + "-" + hi + " ppm.";
    r.data.removed = [];
    for (var k = toRemove.length - 1; k >= 0; k--) {
      var gi = intList.at(toRemove[k]);
      r.data.removed.push({from_ppm: gi.rangeMin(1), to_ppm: gi.rangeMax(1), raw: gi.integralValue()});
      intList.removeAt(toRemove[k]);
    }
    spec.setIntegrals(intList);
    spec.process();
    mb_refresh(spec);
    var st = mb_integrals(spec);
    r.data.norm_value = st.norm_value;
    r.data.integrals = st.integrals;
    r.ok = true;
  });
}

// Normalize so that the integral over [fromPpm,toPpm] reads nH.
function mb_normalizeIntegrals(outPath, sel, fromPpm, toPpm, nH) {
  mb_run(outPath, function (r) {
    var spec = mb_spectrum(sel, r);
    mb_require1D(spec, "normalize_integrals");
    var a = mb_num(fromPpm, "from_ppm"), b = mb_num(toPpm, "to_ppm"), h = mb_num(nH, "n_h");
    if (h <= 0) throw "n_h must be > 0";
    var lo = Math.min(a, b), hi = Math.max(a, b);
    var intList = new Integrals(spec.integrals());
    if (intList.count === 0) throw "No integrals on this spectrum: add integrals first (mnova_add_integral or process with auto_integration).";
    var ref = null, bestOverlap = 0;
    for (var i = 0; i < intList.count; i++) {
      var g = intList.at(i);
      var gmin = g.rangeMin(1), gmax = g.rangeMax(1);
      var ov = Math.min(hi, gmax) - Math.max(lo, gmin);
      if (ov > bestOverlap) { bestOverlap = ov; ref = g; }
    }
    if (ref === null) throw "No existing integral overlaps " + lo + "-" + hi + " ppm.";
    var raw = ref.integralValue();
    // normValue is the raw area that reads as 1.0
    intList.normValue = raw / h;
    spec.setIntegrals(intList);
    spec.process();
    mb_refresh(spec);
    var st = mb_integrals(spec);
    r.data.reference = {from_ppm: ref.rangeMin(1), to_ppm: ref.rangeMax(1), raw: raw, n_h: h};
    r.data.norm_value = st.norm_value;
    r.data.integrals = st.integrals;
    r.ok = true;
  });
}
