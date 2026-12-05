"""Pure-Python analysis used by mnova-bridge tools: solvent table, solvent pattern search,
axis alignment, 2D peak clustering / correlation extraction, and the cross-spectrum table.

Nothing here talks to Mnova: functions take the JSON returned by bridge.qs.
No chemical assignment is made anywhere: only data grouping.
"""

from __future__ import annotations

import math
import re
from statistics import median
from typing import Any

# --------------------------------------------------------------------------------------------
# Residual solvent signals: Fulmer et al., Organometallics 2010, 29, 2176 (1H residual, 13C).
# pattern: multiplicity of the residual signal from 2H coupling, J in Hz (approximate, used only
# to recognise the pattern, with a tolerance).
# --------------------------------------------------------------------------------------------
SOLVENTS: dict[str, dict[str, Any]] = {
    "CDCl3": {"aliases": ["cdcl3", "chloroform", "chloroformd", "chcl3"],
              "1H": [{"shift": 7.26, "pattern": "s", "J": None}],
              "13C": [{"shift": 77.16, "pattern": "t", "J": 32.0}]},
    "DMSO-d6": {"aliases": ["dmso", "dmsod6", "dmsod", "dimethylsulfoxide"],
                "1H": [{"shift": 2.50, "pattern": "quint", "J": 1.9}],
                "13C": [{"shift": 39.52, "pattern": "sept", "J": 21.0}]},
    "CD3OD": {"aliases": ["cd3od", "meod", "methanold4", "methanol", "cd3odd"],
              "1H": [{"shift": 3.31, "pattern": "quint", "J": 1.7}],
              "13C": [{"shift": 49.00, "pattern": "sept", "J": 21.4}]},
    "D2O": {"aliases": ["d2o", "water", "hdo"],
            "1H": [{"shift": 4.79, "pattern": "s", "J": None}],
            "13C": []},
    "Acetone-d6": {"aliases": ["acetone", "acetoned6", "cd3cocd3"],
                   "1H": [{"shift": 2.05, "pattern": "quint", "J": 2.2}],
                   "13C": [{"shift": 29.84, "pattern": "sept", "J": 19.4},
                           {"shift": 206.26, "pattern": "s", "J": None}]},
    "C6D6": {"aliases": ["c6d6", "benzene", "benzened6"],
             "1H": [{"shift": 7.16, "pattern": "s", "J": None}],
             "13C": [{"shift": 128.06, "pattern": "t", "J": 24.3}]},
    "CD3CN": {"aliases": ["cd3cn", "acetonitrile", "acetonitriled3", "acn"],
              "1H": [{"shift": 1.94, "pattern": "quint", "J": 2.5}],
              "13C": [{"shift": 1.32, "pattern": "sept", "J": 21.0},
                      {"shift": 118.26, "pattern": "s", "J": None}]},
    "CD2Cl2": {"aliases": ["cd2cl2", "dichloromethane", "dichloromethaned2", "dcm", "methylenechloride"],
               "1H": [{"shift": 5.32, "pattern": "t", "J": 1.0}],
               "13C": [{"shift": 53.84, "pattern": "quint", "J": 27.2}]},
}

# relative line intensities of 2H-coupled multiplets (n equivalent D, spin 1)
PATTERNS = {
    "s": [1],
    "t": [1, 1, 1],                      # one D
    "quint": [1, 2, 3, 2, 1],            # two D
    "sept": [1, 3, 6, 7, 6, 3, 1],       # three D
}


def solvent_key(name: str | None) -> str | None:
    if not name:
        return None
    k = re.sub(r"[^a-z0-9]", "", str(name).lower())
    for key, s in SOLVENTS.items():
        if k == re.sub(r"[^a-z0-9]", "", key.lower()) or k in s["aliases"]:
            return key
    for key, s in SOLVENTS.items():  # looser: alias contained
        if any(a in k for a in s["aliases"] if len(a) >= 4):
            return key
    return None


def nucleus_key(n: str | None) -> str | None:
    if not n:
        return None
    n = str(n).strip()
    return n if n in ("1H", "13C") else None


# --------------------------------------------------------------------------------------------
# Solvent pattern search in a 1D peak list
# --------------------------------------------------------------------------------------------

def find_solvent_candidates(peaks: list[dict], nucleus: str, freq_mhz: float, solvent: str | None,
                            near_window: float | None = None) -> dict:
    """peaks: [{delta, intensity, type?}]. Returns candidates for each residual signal of the solvent:
    - 'pattern' hits: a multiplet with the expected 2H splitting and roughly the expected line ratios,
      anywhere in the spectrum (independent of any assumed referencing);
    - 'near_expected' hits: the strongest peak(s) within near_window ppm of the literature value.
    """
    key = solvent_key(solvent)
    if key is None:
        return {"solvent": solvent, "known": False, "signals": [],
                "note": f"Solvent '{solvent}' is not in the table: {', '.join(SOLVENTS)}"}
    sigs = SOLVENTS[key].get(nucleus, [])
    if near_window is None:
        near_window = 0.3 if nucleus == "1H" else 3.0
    pk = sorted(({"d": float(p["delta"]), "i": float(p["intensity"]), "t": p.get("type")} for p in peaks),
                key=lambda p: p["d"])
    imax = max((abs(p["i"]) for p in pk), default=1.0) or 1.0
    out = []
    for sig in sigs:
        res = {"literature_shift": sig["shift"], "pattern": sig["pattern"], "J_hz": sig["J"],
               "pattern_hits": [], "near_expected": []}
        # near expected
        near = [p for p in pk if abs(p["d"] - sig["shift"]) <= near_window]
        near.sort(key=lambda p: -abs(p["i"]))
        for p in near[:3]:
            res["near_expected"].append({"delta": round(p["d"], 4), "rel_intensity": round(abs(p["i"]) / imax, 4),
                                         "marked_solvent_by_mnova": p["t"] == 3,
                                         "implied_shift_ppm": round(sig["shift"] - p["d"], 4)})
        # pattern search
        if sig["J"] and sig["pattern"] in PATTERNS and freq_mhz:
            ratios = PATTERNS[sig["pattern"]]
            n = len(ratios)
            half = n // 2
            step = sig["J"] / freq_mhz
            tol = max(0.2 * step, 0.0004)
            core = half if n <= 3 else half - 1     # lines each side that must be found (septet: inner 5)
            for c in pk:
                if abs(c["i"]) < 0.002 * imax:
                    continue
                lines = {0: c}
                for k in range(1, half + 1):
                    for sgn in (-1, 1):
                        target = c["d"] + sgn * k * step
                        best = min(pk, key=lambda p: abs(p["d"] - target))
                        if abs(best["d"] - target) <= tol and best is not c:
                            lines[sgn * k] = best
                if not all((k in lines and -k in lines) for k in range(1, core + 1)):
                    continue
                # intensity ratios against the central line, loose (factor 2.5)
                ok = True
                ci = abs(c["i"])
                for k, p in lines.items():
                    exp = ratios[half + k] / ratios[half]
                    got = abs(p["i"]) / ci if ci else 0
                    if not (exp / 2.5 <= got <= exp * 2.5):
                        ok = False
                        break
                    if (p["i"] > 0) != (c["i"] > 0):
                        ok = False
                        break
                if not ok:
                    continue
                spacing = median(abs(lines[k]["d"] - lines[k - 1 if k > 0 else k + 1]["d"])
                                 for k in lines if k != 0)
                res["pattern_hits"].append({
                    "center": round(c["d"], 4), "lines_found": len(lines), "lines_expected": n,
                    "spacing_hz": round(spacing * freq_mhz, 2), "rel_intensity": round(ci / imax, 4),
                    "implied_shift_ppm": round(sig["shift"] - c["d"], 4)})
            # de-duplicate centers
            seen, uniq = [], []
            for h in sorted(res["pattern_hits"], key=lambda h: (-h["lines_found"], -h["rel_intensity"])):
                if all(abs(h["center"] - s) > tol for s in seen):
                    seen.append(h["center"]); uniq.append(h)
            res["pattern_hits"] = uniq[:5]
        out.append(res)
    return {"solvent": solvent, "solvent_key": key, "known": True, "nucleus": nucleus, "signals": out}


def pick_solvent_reference(found: dict) -> dict | None:
    """A confident (old_ppm, new_ppm) only when the evidence is unambiguous:
    exactly one pattern hit for a multiplet signal, or (singlet signals) a single peak near the
    literature value that Mnova itself marks as solvent."""
    for sig in found.get("signals", []):
        hits = sig.get("pattern_hits", [])
        if sig["J_hz"] and len(hits) == 1:
            return {"old_ppm": hits[0]["center"], "new_ppm": sig["literature_shift"], "why": "unique 2H-multiplet pattern"}
        if sig["J_hz"] and len(hits) > 1 and hits[0]["lines_found"] > hits[1]["lines_found"]:
            return {"old_ppm": hits[0]["center"], "new_ppm": sig["literature_shift"],
                    "why": "best 2H-multiplet pattern (more lines than the others)"}
    for sig in found.get("signals", []):
        near = [n for n in sig.get("near_expected", []) if n["marked_solvent_by_mnova"]]
        if not sig["J_hz"] and len(near) == 1:
            return {"old_ppm": near[0]["delta"], "new_ppm": sig["literature_shift"],
                    "why": "single peak near the literature value, marked as solvent by Mnova"}
    return None


# --------------------------------------------------------------------------------------------
# Axis alignment: shift that best superimposes target positions on reference positions
# --------------------------------------------------------------------------------------------

def _dedup(values: list[float], tol: float) -> list[float]:
    out: list[float] = []
    for v in sorted(values):
        if not out or abs(v - out[-1]) > tol:
            out.append(v)
    return out


def best_offset(target: list[float], reference: list[float], tol: float, max_shift: float | None) -> dict:
    t = _dedup(target, tol)
    r = _dedup(reference, tol)
    if len(t) < 2 or len(r) < 2:
        return {"ok": False, "reason": f"not enough positions (target {len(t)}, reference {len(r)})"}
    cands = []
    for a in t:
        for b in r:
            d = b - a
            if max_shift is None or abs(d) <= max_shift:
                cands.append(d)
    if not cands:
        return {"ok": False, "reason": "no candidate shift within max_shift"}

    def score(off: float):
        matched, res = 0, []
        for a in t:
            near = min(r, key=lambda b: abs(b - (a + off)))
            if abs(near - (a + off)) <= tol:
                matched += 1
                res.append(near - a)
        return matched, res

    scored = []
    for d in _dedup(cands, tol / 4):
        m, res = score(d)
        if m:
            scored.append((m, median(res), d))
    scored.sort(key=lambda x: -x[0])
    best_m, best_off, _ = scored[0]
    best_m, res = score(best_off)
    best_off = median(res) if res else best_off
    second = next((s for s in scored if abs(s[1] - best_off) > 2 * tol), None)
    second_m = second[0] if second else 0
    confident = best_m >= 3 and best_m >= 1.5 * max(second_m, 1) and best_m >= 0.3 * len(t)
    return {"ok": True, "offset_ppm": round(best_off, 4), "matched": best_m, "target_positions": len(t),
            "reference_positions": len(r), "second_best_matched": second_m,
            "second_best_offset_ppm": round(second[1], 4) if second else None, "confident": confident}


# --------------------------------------------------------------------------------------------
# 2D peak clustering and correlation extraction
# --------------------------------------------------------------------------------------------

def classify_2d(info: dict) -> dict:
    exp = f"{info.get('experiment') or ''} {info.get('pulse_sequence') or ''}".lower()
    n2, n1 = info.get("nucleus"), info.get("nucleus_f1")
    homo = bool(n2) and n2 == n1
    kind = "unknown"
    if homo:
        for k in ("tocsy", "noesy", "roesy", "cosy"):
            if k in exp:
                kind = k.upper(); break
        if kind == "unknown":
            if "mlev" in exp or "dipsi" in exp:
                kind = "TOCSY"
            elif "jres" in exp or "2dj" in exp:
                kind = "JRES"
            else:
                kind = "HOMONUCLEAR"
    else:
        if "hmbc" in exp:
            kind = "HMBC"
        elif "h2bc" in exp:
            kind = "H2BC"
        elif "hsqc" in exp or "hmqc" in exp or "hetcor" in exp:
            kind = "HSQC" if "hsqc" in exp else ("HMQC" if "hmqc" in exp else "HETCOR")
        else:
            kind = "HETERONUCLEAR"
    edited = kind in ("HSQC", "HMQC") and bool(re.search(r"edit|hsqced|hmqced|\bed", exp))
    return {"kind": kind, "homonuclear": homo, "edited": edited, "f2_nucleus": n2, "f1_nucleus": n1}


def default_tols(state_spec: dict) -> tuple[float, float]:
    """~3 digital points, at least 0.01 ppm (1H) / 0.15 ppm (other nuclei)."""
    full = state_spec.get("full_scale_limits") or state_spec.get("scale_limits") or {}
    npts = state_spec.get("n_points") or {}
    def res(width, n):
        try:
            return abs(width) / float(n)
        except Exception:
            return 0.0
    w2 = abs((full.get("toX") or 0) - (full.get("fromX") or 0))
    w1 = abs((full.get("toY") or 0) - (full.get("fromY") or 0))
    r2 = res(w2, npts.get("f2", 0)) if isinstance(npts, dict) else 0
    r1 = res(w1, npts.get("f1", 0)) if isinstance(npts, dict) else 0
    m2 = 0.01 if state_spec.get("nucleus") == "1H" else 0.15
    m1 = 0.01 if state_spec.get("nucleus_f1") == "1H" else 0.15
    return max(m2, 3 * r2), max(m1, 3 * r1)


def cluster_peaks(peaks: list[dict], tol_f2: float, tol_f1: float) -> list[dict]:
    """Single-linkage grouping of 2D peaks lying within (tol_f2, tol_f1) of each other."""
    pts = [p for p in peaks if p.get("delta_f2") is not None and p.get("delta_f1") is not None]
    n = len(pts)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    order = sorted(range(n), key=lambda i: pts[i]["delta_f2"])
    for a_idx, i in enumerate(order):
        for j in order[a_idx + 1:]:
            if pts[j]["delta_f2"] - pts[i]["delta_f2"] > tol_f2:
                break
            if abs(pts[j]["delta_f1"] - pts[i]["delta_f1"]) <= tol_f1:
                parent[find(i)] = find(j)
    groups: dict[int, list[dict]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(pts[i])
    out = []
    for g in groups.values():
        w = [abs(p["intensity"]) or 1e-12 for p in g]
        sw = sum(w)
        f2 = sum(p["delta_f2"] * wi for p, wi in zip(g, w)) / sw
        f1 = sum(p["delta_f1"] * wi for p, wi in zip(g, w)) / sw
        ssum = sum(p["intensity"] for p in g)
        imax = max(g, key=lambda p: abs(p["intensity"]))["intensity"]
        out.append({"f2": f2, "f1": f1, "intensity": imax, "sign": 1 if ssum >= 0 else -1,
                    "n_peaks": len(g), "solvent": any(p.get("type") == 3 for p in g),
                    "mixed_signs": any((p["intensity"] > 0) != (ssum >= 0) for p in g)})
    return out


def _in_range(v: float, rng: list[float] | None) -> bool:
    if not rng:
        return True
    lo, hi = min(rng), max(rng)
    return lo <= v <= hi


def correlations(info: dict, state_spec: dict, peaks: list[dict], *, min_rel_intensity: float = 0.02,
                 f2_range: list[float] | None = None, f1_range: list[float] | None = None,
                 tol_f2: float | None = None, tol_f1: float | None = None, include_solvent: bool = False,
                 ch2_sign: str = "auto", solvent: str | None = None) -> dict:
    cls = classify_2d(info)
    d2, d1 = default_tols(state_spec)
    tol_f2 = tol_f2 or d2
    tol_f1 = tol_f1 or d1
    clusters = cluster_peaks(peaks, tol_f2, tol_f1)
    imax = max((abs(c["intensity"]) for c in clusters), default=0) or 1.0
    full = state_spec.get("full_scale_limits") or {}
    f1lo, f1hi = sorted([full.get("fromY", -1e9), full.get("toY", 1e9)])
    edge = 0.04 * (f1hi - f1lo)
    notes: list[str] = []

    solv_clusters = [c for c in clusters if c["solvent"]]
    kept = []
    for c in clusters:
        c["rel_intensity"] = abs(c["intensity"]) / imax
        if c["rel_intensity"] < min_rel_intensity:
            continue
        if c["solvent"] and not include_solvent:
            continue
        if not (_in_range(c["f2"], f2_range) and _in_range(c["f1"], f1_range)):
            continue
        if f1hi - f1lo < 1e8 and (c["f1"] - f1lo < edge or f1hi - c["f1"] < edge):
            c["near_f1_window_edge"] = True
        kept.append(c)

    def rnd(c, extra=None):
        o = {"f2": round(c["f2"], 3 if cls["f2_nucleus"] == "1H" else 2),
             "f1": round(c["f1"], 3 if cls["f1_nucleus"] == "1H" else 2),
             "sign": c["sign"], "rel_intensity": round(c["rel_intensity"], 3), "n_peaks": c["n_peaks"]}
        if c.get("near_f1_window_edge"):
            o["near_f1_window_edge"] = True
        if c.get("mixed_signs"):
            o["mixed_signs"] = True
        if extra:
            o.update(extra)
        return o

    result: dict[str, Any] = {"type": cls, "tolerances_ppm": {"f2": round(tol_f2, 4), "f1": round(tol_f1, 4)},
                              "n_raw_peaks": len(peaks), "n_clusters": len(clusters), "n_kept": len(kept)}

    if cls["homonuclear"]:
        dtol = max(tol_f2, tol_f1) * 1.5
        diag = [c for c in kept if abs(c["f2"] - c["f1"]) <= dtol]
        cross = [c for c in kept if abs(c["f2"] - c["f1"]) > dtol]
        diag_sign = None
        if diag:
            s = sum(c["intensity"] for c in diag)
            diag_sign = 1 if s >= 0 else -1
        used = set()
        pairs = []
        for i, a in enumerate(cross):
            if i in used:
                continue
            mate = None
            for j, b in enumerate(cross):
                if j == i or j in used:
                    continue
                if abs(a["f2"] - b["f1"]) <= max(tol_f2, tol_f1) and abs(a["f1"] - b["f2"]) <= max(tol_f2, tol_f1):
                    mate = j; break
            used.add(i)
            ha, hb = (a["f2"], a["f1"])
            if mate is not None:
                used.add(mate)
                b = cross[mate]
                ha = (a["f2"] + b["f1"]) / 2
                hb = (a["f1"] + b["f2"]) / 2
                rel = max(a["rel_intensity"], b["rel_intensity"])
                sign = a["sign"] if a["sign"] == b["sign"] else 0
            else:
                rel, sign = a["rel_intensity"], a["sign"]
            hi_, lo_ = max(ha, hb), min(ha, hb)
            entry = {"delta_a": round(hi_, 3), "delta_b": round(lo_, 3), "symmetric": mate is not None,
                     "rel_intensity": round(rel, 3), "sign": sign}
            if diag_sign is not None and sign != 0 and cls["kind"] in ("NOESY", "ROESY", "HOMONUCLEAR"):
                entry["same_sign_as_diagonal"] = (sign == diag_sign)
            pairs.append(entry)
        pairs.sort(key=lambda p: (-p["delta_a"], -p["delta_b"]))
        result["diagonal"] = sorted({round(c["f2"], 3) for c in diag}, reverse=True)
        result["diagonal_sign"] = diag_sign
        result["correlations"] = pairs
        result["n_unsymmetric"] = sum(1 for p in pairs if not p["symmetric"])
        if cls["kind"] in ("NOESY", "ROESY"):
            notes.append("NOESY/ROESY: for small molecules, NOE cross peaks usually have the opposite sign "
                         "to the diagonal (NOESY) and chemical exchange the same sign; check same_sign_as_diagonal.")
        notes.append("Unsymmetric cross peaks (symmetric=false) may be artefacts or lie outside the filters.")
        return {**result, "notes": notes}

    # heteronuclear
    if cls["kind"] in ("HSQC", "HMQC", "HETCOR"):
        ch_sign = None
        how = None
        if cls["edited"]:
            if ch2_sign in ("positive", "negative"):
                ch_sign = -1 if ch2_sign == "positive" else 1
                how = f"ch2_sign={ch2_sign} given"
            else:
                # residual solvent CHDn carries a single H: it behaves like CH
                sk = solvent_key(solvent)
                ref_sig = None
                if sk:
                    h = SOLVENTS[sk].get("1H", [])
                    c = SOLVENTS[sk].get("13C", [])
                    if h and c:
                        ref_sig = (h[0]["shift"], c[0]["shift"])
                cand = list(solv_clusters)
                if not cand and ref_sig:
                    cand = [x for x in clusters if abs(x["f2"] - ref_sig[0]) <= 0.05 and abs(x["f1"] - ref_sig[1]) <= 1.0]
                if cand:
                    big = max(cand, key=lambda x: abs(x["intensity"]))
                    ch_sign = big["sign"]
                    how = (f"residual solvent cross peak at {big['f2']:.2f}/{big['f1']:.1f} (one H on C, CH-like) "
                           f"has sign {big['sign']:+d}")
            if ch_sign is None:
                notes.append("Edited HSQC/HMQC but the CH/CH2 sign convention could not be set (no solvent "
                             "cross peak): signs are given raw; pass ch2_sign='positive' or 'negative'.")
            else:
                notes.append(f"Multiplicity from edited sign: CH/CH3 = {ch_sign:+d}, CH2 = {-ch_sign:+d} ({how}).")
        corr = []
        for c in sorted(kept, key=lambda c: (-c["f1"], -c["f2"])):
            extra = {}
            # weak opposite-sign spot right next to a much stronger one: phase/decoupling artefact suspect
            near = [o for o in clusters if o is not c and o["sign"] != c["sign"]
                    and abs(o["f2"] - c["f2"]) <= 2 * tol_f2 and abs(o["f1"] - c["f1"]) <= 4 * tol_f1]
            nb = [o for o in near if abs(o["intensity"]) >= 2 * abs(c["intensity"])]
            pair = [o for o in near if abs(c["intensity"]) / 2 < abs(o["intensity"]) < 2 * abs(c["intensity"])]
            if nb:
                extra["possible_artifact"] = "weak opposite-sign spot next to a stronger cross peak"
            elif pair:
                nb = pair
                extra["possible_artifact"] = ("opposite-sign pair of similar intensity on the same proton, close in F1 "
                                              "(phase/dispersive artefact?): sign not reliable, check the real CH "
                                              "position in the 13C/DEPT")
            if cls["edited"] and ch_sign is not None:
                extra["multiplicity"] = ("?" if nb else ("CH or CH3" if c["sign"] == ch_sign else "CH2"))
            corr.append(rnd(c, extra))
        # several protons on the same carbon (diastereotopic CH2 or overlap)
        for i, a in enumerate(corr):
            same = [b["f2"] for j, b in enumerate(corr) if j != i and abs(b["f1"] - a["f1"]) <= tol_f1]
            if same:
                a["other_protons_same_carbon"] = same
        result["correlations"] = corr
        if any(c.get("near_f1_window_edge") for c in corr):
            notes.append("Some cross peaks lie within 4% of the F1 window edge: their sign/intensity may be "
                         "unreliable (aliasing, F1 phase), compare with another spectrum if possible.")
        return {**result, "notes": notes}

    # HMBC / long range: group by proton
    corr = [rnd(c) for c in kept]
    # group by proton: lines of one 1H multiplet are spread in F2, so use a wider tolerance
    gtol = max(2.5 * tol_f2, 0.02)
    by_h: list[dict] = []
    for c in sorted(corr, key=lambda c: -c["f2"]):
        g = next((g for g in by_h if abs(g["_last"] - c["f2"]) <= gtol), None)
        if g is None:
            g = {"f2": c["f2"], "_last": c["f2"], "_w": [], "carbons": []}
            by_h.append(g)
        g["_last"] = c["f2"]
        g["_w"].append((c["f2"], c["rel_intensity"]))
        old = next((x for x in g["carbons"] if abs(x["f1"] - c["f1"]) <= tol_f1), None)
        if old:
            old["rel_intensity"] = max(old["rel_intensity"], c["rel_intensity"])
        else:
            g["carbons"].append({"f1": c["f1"], "rel_intensity": c["rel_intensity"]})
    for g in by_h:
        sw = sum(w for _, w in g["_w"]) or 1
        g["f2"] = round(sum(f * w for f, w in g["_w"]) / sw, 3)
        g["f2_span"] = [max(f for f, _ in g["_w"]), min(f for f, _ in g["_w"])]
        del g["_w"], g["_last"]
        g["carbons"].sort(key=lambda x: -x["f1"])
    # possible residual one-bond (1J) doublets: at one carbon, two spots of similar intensity split by
    # 115-230 Hz in F2 with no spot at their midpoint; at most one pair per carbon.
    freq = state_spec.get("frequency_mhz") or 0
    flagged = []
    if freq:
        best_per_c: dict[float, dict] = {}
        for i, a in enumerate(corr):
            for b in corr[i + 1:]:
                if abs(a["f1"] - b["f1"]) > tol_f1:
                    continue
                hz = abs(a["f2"] - b["f2"]) * freq
                if not 115 <= hz <= 230:
                    continue
                ra, rb = a["rel_intensity"], b["rel_intensity"]
                if max(ra, rb) > 3 * min(ra, rb):
                    continue
                mid = (a["f2"] + b["f2"]) / 2
                if any(abs(x["f1"] - a["f1"]) <= tol_f1 and abs(x["f2"] - mid) <= gtol for x in corr):
                    continue
                key = round(a["f1"], 1)
                cand = {"f1": a["f1"], "f2_pair": sorted([a["f2"], b["f2"]], reverse=True),
                        "split_hz": round(hz, 1), "center_f2": round(mid, 3), "_q": abs(ra - rb)}
                if key not in best_per_c or cand["_q"] < best_per_c[key]["_q"]:
                    best_per_c[key] = cand
        for v in best_per_c.values():
            v.pop("_q", None)
            flagged.append(v)
    result["by_proton"] = by_h
    result["correlations"] = corr
    if flagged:
        result["possible_1J_artifacts"] = flagged
        notes.append("possible_1J_artifacts: unverified suspects (two similar spots 115-230 Hz apart at one carbon, "
                     "nothing at the midpoint). They are real 1J leaks only if the midpoint proton sits on that carbon "
                     "in the HSQC; mnova_build_table does that check.")
    return {**result, "notes": notes}


# --------------------------------------------------------------------------------------------
# Cross-spectrum table (no assignment)
# --------------------------------------------------------------------------------------------

def _cluster_1d(peaks: list[dict], tol: float, exclude_solvent=True) -> list[dict]:
    pk = sorted((p for p in peaks if not (exclude_solvent and p.get("type") == 3)), key=lambda p: p["delta"])
    out: list[dict] = []
    for p in pk:
        if out and abs(p["delta"] - out[-1]["_last"]) <= tol:
            g = out[-1]
            g["_p"].append(p); g["_last"] = p["delta"]
        else:
            out.append({"_p": [p], "_last": p["delta"]})
    res = []
    for g in out:
        w = [abs(p["intensity"]) or 1e-12 for p in g["_p"]]
        d = sum(p["delta"] * wi for p, wi in zip(g["_p"], w)) / sum(w)
        big = max(g["_p"], key=lambda p: abs(p["intensity"]))
        res.append({"delta": d, "intensity": big["intensity"]})
    return res


def _nearest(items: list[dict], key: str, value: float, tol: float):
    best = None
    for it in items:
        dv = abs(it[key] - value)
        if dv <= tol and (best is None or dv < abs(best[key] - value)):
            best = it
    return best


def build_table(*, h1_mult: list[dict] | None, c13_peaks: list[dict] | None, c13_kind: str | None,
                dept135: list[dict] | None, dept90: list[dict] | None, apt_peaks: list[dict] | None,
                hsqc: dict | None, cosy: dict | None, hmbc: dict | None,
                tol_h: float = 0.03, tol_c: float = 0.5, c13_min_rel: float = 0.02,
                solvent: str | None = None) -> dict:
    notes: list[str] = []
    carbons: list[dict] = []

    # 1) carbons from the 13C spectrum (solvent-marked lines removed; residual solvent signals removed too)
    sk = solvent_key(solvent)
    solv_c = [s["shift"] for s in SOLVENTS[sk]["13C"]] if sk else []
    if c13_peaks:
        imax = max(abs(p["intensity"]) for p in c13_peaks) or 1
        cl = _cluster_1d([p for p in c13_peaks if abs(p["intensity"]) >= c13_min_rel * imax], 0.05)
        for c in cl:
            if any(abs(c["delta"] - s) <= 0.8 for s in solv_c):
                continue
            carbons.append({"delta_c": round(c["delta"], 2), "source": [c13_kind or "13C"],
                            "sign_13c_spectrum": 1 if c["intensity"] >= 0 else -1})
        if solv_c:
            notes.append(f"13C lines within 0.8 ppm of the {sk} residual signal(s) {solv_c} were dropped "
                         "(a carbon hidden under the solvent can still appear from HSQC/HMBC).")

    # 2) carbons only seen in 2D
    def ensure_carbon(dc: float, src: str):
        c = _nearest(carbons, "delta_c", dc, tol_c)
        if c is None:
            c = {"delta_c": round(dc, 2), "source": [src]}
            carbons.append(c)
        elif src not in c["source"]:
            c["source"].append(src)
        return c

    hsqc_corr = (hsqc or {}).get("correlations", [])
    for x in hsqc_corr:
        ensure_carbon(x["f1"], "HSQC")
    hmbc_corr = (hmbc or {}).get("correlations", [])
    for x in hmbc_corr:
        if _nearest(carbons, "delta_c", x["f1"], tol_c) is None:
            ensure_carbon(x["f1"], "HMBC only")

    # 3) DEPT / APT evidence
    for c in carbons:
        ev = {}
        if dept135 is not None:
            p = _nearest(dept135, "delta", c["delta_c"], max(tol_c / 2, 0.15))
            ev["dept135"] = None if p is None else (1 if p["intensity"] > 0 else -1)
        if dept90 is not None:
            p = _nearest(dept90, "delta", c["delta_c"], max(tol_c / 2, 0.15))
            ev["dept90"] = p is not None
        if apt_peaks is not None:
            p = _nearest(apt_peaks, "delta", c["delta_c"], max(tol_c / 2, 0.15))
            ev["apt_jmod_sign"] = None if p is None else (1 if p["intensity"] > 0 else -1)
        if ev:
            c["edit_evidence"] = ev
        mult = None
        if dept135 is not None:
            if ev.get("dept90"):
                mult = "CH"
            elif ev.get("dept135") == -1:
                mult = "CH2"
            elif ev.get("dept135") == 1:
                mult = "CH3" if dept90 is not None else "CH or CH3"
            elif ev.get("dept135") is None and "HSQC" not in c["source"]:
                mult = "C (no DEPT signal)"
        c["multiplicity_from_dept"] = mult

    # 4) HSQC protons, matched to 1H multiplets
    mults = h1_mult or []

    def match_mult(dh: float):
        for m in mults:
            lo, hi = min(m["range_min"], m["range_max"]), max(m["range_min"], m["range_max"])
            if lo - tol_h <= dh <= hi + tol_h:
                return m
        return None

    def mult_summary(m):
        if not m:
            return None
        return {"delta": round(m["delta"], 3), "category": m.get("category"), "nH": m.get("nH"),
                "J_hz": [round(j, 2) for j in (m.get("J") or [])], "range": [round(m["range_min"], 3), round(m["range_max"], 3)]}

    def collapse(entries: list[dict]) -> list[dict]:
        """Merge entries whose delta_h fall in the same 1H multiplet (or within tol_h when no multiplet):
        one entry per proton, delta_h = multiplet centre, the raw positions kept in f2_lines."""
        out: list[dict] = []
        for e in sorted(entries, key=lambda e: -e["delta_h"]):
            m = match_mult(e["delta_h"]) if not e.get("possible_1J_artifact") else None
            g = next((g for g in out if (m is not None and g["_m"] is m) or
                      (m is None and g["_m"] is None and not g.get("possible_1J_artifact")
                       and not e.get("possible_1J_artifact") and abs(g["f2_lines"][-1] - e["delta_h"]) <= tol_h)), None)
            if g is None:
                g = dict(e)
                g["_m"] = m
                g["f2_lines"] = [e["delta_h"]]
                if m is not None:
                    g["delta_h"] = round(m["delta"], 3)
                out.append(g)
                continue
            g["f2_lines"].append(e["delta_h"])
            if "rel_intensity" in e:
                g["rel_intensity"] = max(g.get("rel_intensity", 0), e["rel_intensity"])
            if "symmetric" in e:
                g["symmetric"] = g["symmetric"] or e["symmetric"]
            if g.get("proton_on_carbon") is None and e.get("proton_on_carbon") is not None:
                g["proton_on_carbon"] = e["proton_on_carbon"]
            if g.get("on_carbon") is None and e.get("on_carbon") is not None:
                g["on_carbon"] = e["on_carbon"]
        for g in out:
            g["f2_lines"] = sorted(set(g["f2_lines"]), reverse=True)
            if len(g["f2_lines"]) == 1:
                del g["f2_lines"]
        return out

    proton_index: list[dict] = []   # every proton position we know about, with its carbon
    for c in carbons:
        hs = [x for x in hsqc_corr if abs(x["f1"] - c["delta_c"]) <= tol_c]
        c["attached_H"] = []
        for x in sorted(hs, key=lambda x: -x["f2"]):
            m = match_mult(x["f2"])
            entry = {"delta_h": x["f2"], "hsqc_sign": x["sign"], "multiplet_1h": mult_summary(m)}
            if "multiplicity" in x:
                entry["hsqc_multiplicity"] = x["multiplicity"]
            for k in ("possible_artifact", "near_f1_window_edge"):
                if k in x:
                    entry[k] = x[k]
            c["attached_H"].append(entry)
            proton_index.append({"delta_h": x["f2"], "carbon": c["delta_c"]})
        if hs and any("multiplicity" in x for x in hs):
            ms = {x["multiplicity"] for x in hs if "multiplicity" in x and x["multiplicity"] != "?"}
            c["multiplicity_from_hsqc"] = (ms.pop() if len(ms) == 1 else ("inconsistent" if ms else "?"))
            if any(x.get("near_f1_window_edge") for x in hs):
                c["multiplicity_from_hsqc_warning"] = "cross peak near the F1 window edge: edited sign may be wrong"

    # 4b) APT/JMOD cross-check. The sign convention is learned from this data set: the sign carried by
    # 13C carbons that have no HSQC proton (quaternary-like) is the "C/CH2" sign.
    if apt_peaks is not None and hsqc is not None:
        q_signs = [c["edit_evidence"].get("apt_jmod_sign") for c in carbons
                   if "13C" in c["source"] and not c["attached_H"] and c.get("edit_evidence", {}).get("apt_jmod_sign")]
        if len(q_signs) >= 2 and abs(sum(q_signs)) >= 0.6 * len(q_signs):
            cq = 1 if sum(q_signs) > 0 else -1
            for c in carbons:
                s = c.get("edit_evidence", {}).get("apt_jmod_sign")
                if not s:
                    continue
                if c["attached_H"]:
                    c["multiplicity_from_apt"] = "CH2" if s == cq else "CH or CH3"
                    h = c.get("multiplicity_from_hsqc")
                    if h in ("CH2", "CH or CH3") and h != c["multiplicity_from_apt"]:
                        c["hsqc_apt_conflict"] = True
                else:
                    c["multiplicity_from_apt"] = "C" if s == cq else "CH/CH3 without HSQC peak?"
            notes.append(f"APT/JMOD convention learned from {len(q_signs)} carbons with no HSQC proton: "
                         f"C/CH2 sign = {cq:+d}. hsqc_apt_conflict marks carbons where both disagree.")
            if any(c.get("hsqc_apt_conflict") for c in carbons):
                notes.append("When they disagree: APT/JMOD signs assume 1J(CH) ~ 145 Hz; CH with much larger 1J "
                             "(heteroaromatic/sp2 next to N or O ~180-215 Hz, alkyne ~250 Hz) can come out inverted or "
                             "vanish. Edited-HSQC signs fail instead near the F1 window edge (folding) or on "
                             "artefacts. Use DEPT-135/DEPT-90 to settle it if available.")

    def carbon_of(dh: float):
        p = _nearest(proton_index, "delta_h", dh, tol_h)
        return p["carbon"] if p else None

    # 5) COSY partners of attached protons
    cosy_pairs = (cosy or {}).get("correlations", [])
    for c in carbons:
        for h in c["attached_H"]:
            partners = []
            for p in cosy_pairs:
                for a, b in ((p["delta_a"], p["delta_b"]), (p["delta_b"], p["delta_a"])):
                    if abs(a - h["delta_h"]) <= tol_h:
                        partners.append({"delta_h": b, "on_carbon": carbon_of(b), "symmetric": p["symmetric"]})
            if cosy is not None:
                own = match_mult(h["delta_h"])
                merged = collapse(partners)
                h["cosy_partners"] = [p for p in merged if own is None or p.get("_m") is not own]
                for p in h["cosy_partners"]:
                    p.pop("_m", None)

    # 6) HMBC: protons seen from each carbon
    if hmbc is not None:
        # keep only suspects whose midpoint proton is HSQC-attached to that same carbon
        arts = [a for a in hmbc.get("possible_1J_artifacts", [])
                if any(abs(c["delta_c"] - a["f1"]) <= tol_c and
                       any(abs(h["delta_h"] - a["center_f2"]) <= max(tol_h, 0.05) for h in c["attached_H"])
                       for c in carbons)]
        for c in carbons:
            hs = [x for x in hmbc_corr if abs(x["f1"] - c["delta_c"]) <= tol_c]
            lst = []
            for x in sorted(hs, key=lambda x: -x["f2"]):
                is_art = any(abs(a["f1"] - x["f1"]) <= tol_c and any(abs(x["f2"] - f) <= tol_h for f in a["f2_pair"]) for a in arts)
                lst.append({"delta_h": x["f2"], "proton_on_carbon": carbon_of(x["f2"]),
                            "rel_intensity": x["rel_intensity"], **({"possible_1J_artifact": True} if is_art else {})})
            c["hmbc_from_H"] = collapse(lst)
            for p in c["hmbc_from_H"]:
                p.pop("_m", None)

    carbons.sort(key=lambda c: -c["delta_c"])

    # 7) protons not on any carbon (exchangeable, or carbon not observed)
    other = []
    for m in mults:
        if not any(match_mult(p["delta_h"]) is m for p in proton_index):
            o = {"multiplet_1h": mult_summary(m)}
            if cosy is not None:
                o["cosy_partners"] = [p["delta_b"] if abs(p["delta_a"] - m["delta"]) <= tol_h else p["delta_a"]
                                      for p in cosy_pairs if abs(p["delta_a"] - m["delta"]) <= tol_h or abs(p["delta_b"] - m["delta"]) <= tol_h]
            if hmbc is not None:
                o["hmbc_to_C"] = sorted({x["f1"] for x in hmbc_corr if abs(x["f2"] - m["delta"]) <= tol_h}, reverse=True)
            other.append(o)

    notes.append("Raw cross-referencing only: no chemical assignment is made. Check every link: tolerances "
                 f"{tol_h} ppm (1H) and {tol_c} ppm (13C).")
    return {"carbons": carbons, "protons_without_carbon": other, "n_carbons": len(carbons), "notes": notes}
