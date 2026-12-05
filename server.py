"""mnova-bridge: MCP stdio server that drives a running MestReNova instance.

Each tool runs   MestReNova.exe bridge.qs -sf "function,<out.json>,args..." -w
and reads the JSON that the script writes ({ok, data, errors}).
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

import analysis

HERE = Path(__file__).resolve().parent
BRIDGE_QS = HERE / "bridge.qs"
MNOVA_EXE = os.environ.get("MNOVA_EXE", r"C:\Program Files\MestReNova\MestReNova.exe")
TIMEOUT_S = float(os.environ.get("MNOVA_TIMEOUT", "60"))


def _tmp_dir() -> Path:
    candidates = [
        os.environ.get("MNOVA_BRIDGE_TMP"),
        # Not under AppData: Mnova's script File API failed to write there in testing.
        str(HERE / "tmp"),
        os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "mnova-bridge-tmp"),
    ]
    for c in candidates:
        if c and not any(ch in c for ch in " ,'\""):
            p = Path(c)
            p.mkdir(parents=True, exist_ok=True)
            return p
    raise RuntimeError("No temp folder without spaces, commas or quotes found; set MNOVA_BRIDGE_TMP.")


TMP = _tmp_dir()
_lock = asyncio.Lock()


def _fmt(x: Any) -> str:
    s = repr(float(x)) if isinstance(x, (int, float)) and not isinstance(x, bool) else str(x)
    if any(c in s for c in ',"\'\r\n\0'):
        raise ValueError(f"argument may not contain commas, quotes or line breaks: {s!r}")
    return s


def _clamp(n: int, lo: int, hi: int) -> int:
    return max(lo, min(int(n), hi))


async def _mnova_running() -> bool:
    """True if a MestReNova.exe process is running (tasklist, no extra dependency)."""
    exe_name = Path(MNOVA_EXE).name
    try:
        proc = await asyncio.create_subprocess_exec(
            "tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        return exe_name.lower() in out.decode(errors="replace").lower()
    except Exception:
        return True  # if the check itself fails, do not block the call


async def _call(function: str, *args: Any) -> dict:
    """Run one bridge.qs function in Mnova and return its parsed {ok, data, errors}."""
    if not Path(MNOVA_EXE).exists():
        return {"ok": False, "data": {}, "errors": [f"MestReNova.exe not found at {MNOVA_EXE} (set MNOVA_EXE)"]}
    if not await _mnova_running():
        return {"ok": False, "data": {}, "errors": [
            "MestReNova is not open. Open it (with your document) first: otherwise each call would start "
            "a hidden, empty Mnova instance."]}
    out = TMP / f"out_{uuid.uuid4().hex}.json"
    sf = ",".join([function, str(out), *(_fmt(a) for a in args)])
    async with _lock:
        try:
            proc = await asyncio.create_subprocess_exec(
                MNOVA_EXE, str(BRIDGE_QS), "-sf", sf, "-w",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            loop = asyncio.get_running_loop()
            try:
                await asyncio.wait_for(proc.wait(), timeout=TIMEOUT_S)
            except asyncio.TimeoutError:
                proc.kill()
                return {"ok": False, "data": {}, "errors": [f"Mnova did not answer within {TIMEOUT_S:.0f} s"]}
            deadline = loop.time() + 5  # the launcher returns when the script has run; allow a short flush delay
            # Success is judged on the JSON, not on the exit code (Mnova can return 105 on success).
            while not out.exists() and loop.time() < deadline:
                await asyncio.sleep(0.1)
            if not out.exists():
                return {"ok": False, "data": {}, "errors": [
                    f"No result file written (exit code {proc.returncode}). Is MestReNova open?"]}
            text = ""
            for _ in range(20):  # file may still be being flushed
                text = out.read_text(encoding="utf-8", errors="replace")
                if text.strip():
                    break
                await asyncio.sleep(0.1)
            try:
                return json.loads(text)
            except json.JSONDecodeError as e:
                return {"ok": False, "data": {}, "errors": [f"Invalid JSON from Mnova: {e}"]}
        finally:
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass


SPECTRUM_DOC = (
    "The `spectrum` argument: omit for the spectrum selected in Mnova, an index from mnova_list_spectra (e.g. '2'), "
    "or text matched against nucleus ('13C'), experiment ('DEPT-135', 'JMOD', 'COSY'), pulse sequence or title. "
    "It must match a single spectrum (if several match and one is selected, that one is used)."
)

mcp = MCPServer(
    "mnova-bridge",
    instructions=(
        "Drives the MestReNova window open on this PC. All tools act on the active (selected) "
        "spectrum of the active document. Results are {ok, data, errors}. Write tools change the "
        "open document in memory only (nothing is saved to disk); undo in Mnova is not guaranteed. "
        "Most spectra on this PC are in CDCl3 (residual CHCl3 7.26 ppm 1H / 77.16 ppm 13C). Imported spectra can be "
        "offset by many ppm, so never assume the solvent peak is near its literature value: use "
        "mnova_find_solvent_peak (searches the 2H-coupling pattern anywhere) on 1D spectra, then "
        "mnova_set_reference; reference 2D axes with mnova_align_axis against an already referenced 1D. "
        "A document can hold several spectra (1H, 13C, DEPT, COSY, HSQC, HMBC...): call mnova_list_spectra first, "
        "then pass `spectrum` to the other tools. Typical workflow: peak_picking on every spectrum, "
        "multiplet_analysis on the 1H, reference 1D spectra, align 2D axes, then mnova_get_correlations and "
        "mnova_build_table (raw cross-referencing, no automatic assignment). " + SPECTRUM_DOC
    ),
)


def _safe(fn):
    """Return invalid arguments (ValueError, e.g. a bad spectrum selector) as {ok: false} like other errors."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ValueError as e:
            return {"ok": False, "data": {}, "errors": [str(e)]}
    return wrapper


# ---------------- read tools ----------------

# Selectors end up inside Mnova's "-sf function,arg,..." string: allow only plain characters
# (letters, digits, space and - _ . + / ( ) # : [ ] =), which covers indexes, nuclei, experiments and titles.
_SEL_OK = re.compile(r"[\w .+\-/()#:\[\]=]{1,100}")


def _sel(spectrum: str | int | None) -> str:
    s = "-" if spectrum is None or str(spectrum).strip() == "" else str(spectrum).strip()
    if not _SEL_OK.fullmatch(s):
        raise ValueError("spectrum selector: up to 100 letters, digits, spaces or - _ . + / ( ) # : [ ] =")
    return s


@mcp.tool()
@_safe
async def mnova_list_spectra() -> dict:
    """List every NMR spectrum of the active Mnova document: index, page, dim (1D/2D), nucleus
    (F2 for 2D, plus nucleus_f1), experiment type, pulse sequence, solvent, title, which one is
    selected (active), and counts of peaks/multiplets/integrals. Use the index or nucleus/experiment
    as the `spectrum` argument of the other tools."""
    return await _call("mb_listSpectra")


@mcp.tool()
@_safe
async def mnova_get_state(spectrum: str | int | None = None) -> dict:
    """Mnova version, document, number of spectra, and a summary of one spectrum: dim, nucleus,
    frequency (MHz), solvent, scale limits (displayed ppm range), counts of peaks, multiplets and integrals."""
    return await _call("mb_getState", _sel(spectrum))


@mcp.tool()
@_safe
async def mnova_get_multiplets(spectrum: str | int | None = None) -> dict:
    """Multiplets of a 1D spectrum: delta (ppm), range, category (s, d, t, m...), nH,
    raw integral and J couplings in Hz (empty list when the multiplet has none, e.g. 'm' or 's')."""
    return await _call("mb_getMultiplets", _sel(spectrum))


@mcp.tool()
@_safe
async def mnova_get_peaks(max_n: int = 100, spectrum: str | int | None = None) -> dict:
    """The max_n most intense picked peaks. 1D: delta (ppm), intensity, sorted by delta descending.
    2D: delta_f2 (direct), delta_f1, intensity."""
    return await _call("mb_getPeaks", _sel(spectrum), _clamp(max_n, 1, 5000))


@mcp.tool()
@_safe
async def mnova_get_integrals(spectrum: str | int | None = None) -> dict:
    """Integrals of a spectrum: ppm ranges, raw values, normalized values and norm_value."""
    return await _call("mb_getIntegrals", _sel(spectrum))


@mcp.tool()
@_safe
async def mnova_get_region(from_ppm: float, to_ppm: float, max_points: int = 512, spectrum: str | int | None = None) -> dict:
    """1D only. Spectrum intensities between from_ppm and to_ppm, downsampled to at most max_points
    (keeps the largest |intensity| of each bucket so peaks survive)."""
    return await _call("mb_getRegion", _sel(spectrum), from_ppm, to_ppm, _clamp(max_points, 2, 8192))


@mcp.tool()
@_safe
async def mnova_show(from_ppm: float | None = None, to_ppm: float | None = None, full: bool = False,
                     f1_from_ppm: float | None = None, f1_to_ppm: float | None = None,
                     spectrum: str | int | None = None) -> dict:
    """Zoom a spectrum to [from_ppm, to_ppm] (horizontal / F2 axis), or to the full spectrum with
    full=true. For 2D spectra, f1_from_ppm/f1_to_ppm also zoom the F1 (vertical) axis.
    Tries to bring the spectrum's page to the front."""
    if not full and (from_ppm is None or to_ppm is None):
        return {"ok": False, "data": {}, "errors": ["give from_ppm and to_ppm, or full=true"]}
    f1 = (f1_from_ppm, f1_to_ppm) if f1_from_ppm is not None and f1_to_ppm is not None else ("-", "-")
    return await _call("mb_show", _sel(spectrum), from_ppm if from_ppm is not None else 0,
                       to_ppm if to_ppm is not None else 0, 1 if full else 0, *f1)


# ---------------- write tools ----------------

@mcp.tool()
@_safe
async def mnova_set_reference(old_ppm: float, new_ppm: float, axis: Literal["f2", "f1"] = "f2",
                              autotune: bool = True, spectrum: str | int | None = None) -> dict:
    """Re-reference one axis so that old_ppm becomes new_ppm. axis: 'f2' = horizontal/direct axis
    (the only axis of a 1D), 'f1' = vertical/indirect axis of a 2D. autotune (1D only): snap old_ppm to the
    local maximum within ±0.05 ppm first. Returns applied_shift_ppm. Turns off automatic referencing by
    solvent so it does not override this. Check where the solvent peak really is before using it."""
    return await _call("mb_setReference", _sel(spectrum), old_ppm, new_ppm, axis, 1 if autotune else 0, "-")


# ---------------- solvent / alignment / 2D analysis ----------------

async def _state(sel: str) -> dict:
    r = await _call("mb_getState", sel)
    if not r.get("ok") or not r.get("data", {}).get("spectrum"):
        raise RuntimeError("; ".join(r.get("errors") or []) or r.get("data", {}).get("message") or "spectrum not found")
    return r["data"]


async def _peaks(sel: str) -> list[dict]:
    r = await _call("mb_getPeaks", sel, 1000000)
    if not r.get("ok"):
        raise RuntimeError("; ".join(r.get("errors") or ["could not read peaks"]))
    return r["data"]["peaks"]


def _err(msg: str, **data) -> dict:
    return {"ok": False, "data": data, "errors": [msg]}


def _info(st: dict) -> dict:
    info = dict(st.get("spectrum_used") or {})
    sp = st["spectrum"]
    info.setdefault("nucleus", sp.get("nucleus"))
    info.setdefault("nucleus_f1", sp.get("nucleus_f1"))
    return info


@mcp.tool()
@_safe
async def mnova_find_solvent_peak(spectrum: str | int | None = None, apply: bool = False) -> dict:
    """1D only (1H or 13C). Looks for the residual solvent signal of the spectrum's Solvent parameter
    (table: CDCl3, DMSO-d6, CD3OD, D2O, acetone-d6, C6D6, CD3CN, CD2Cl2; Fulmer et al. 2010) WITHOUT assuming
    the referencing is right: 'pattern_hits' are 2H-coupling multiplets (1:1:1 triplet, quintet, septet) found
    anywhere in the peak list; 'near_expected' are peaks near the literature value. Needs peak picking first.
    With apply=true, re-references only if the evidence is unambiguous (see 'decision')."""
    sel = _sel(spectrum)
    try:
        st = await _state(sel)
        sp = st["spectrum"]
        if sp.get("dim", 1) != 1:
            return _err("find_solvent_peak works on 1D spectra; for a 2D axis use mnova_align_axis against a referenced 1D.")
        nuc = sp.get("nucleus")
        if nuc not in ("1H", "13C"):
            return _err(f"nucleus {nuc} not supported (1H, 13C)")
        peaks = await _peaks(sel)
    except RuntimeError as e:
        return _err(str(e))
    if not peaks:
        return _err("No picked peaks: run mnova_process(['peak_picking']) on this spectrum first.")
    found = analysis.find_solvent_candidates(peaks, nuc, sp.get("frequency_mhz") or 0, sp.get("solvent"))
    decision = analysis.pick_solvent_reference(found) if found.get("known") else None
    data = {"spectrum_used": st.get("spectrum_used"), "found": found, "decision": decision, "applied": False}
    if apply and decision:
        r = await _call("mb_setReference", sel, decision["old_ppm"], decision["new_ppm"], "f2", 1, "-")
        data["applied"] = r.get("ok", False)
        data["reference_result"] = r.get("data")
        if not r.get("ok"):
            return {"ok": False, "data": data, "errors": r.get("errors", [])}
    elif apply:
        data["note"] = "Not applied: the evidence is ambiguous. Pick a candidate and call mnova_set_reference."
    return {"ok": True, "data": data, "errors": []}


async def _axis_positions(sel: str, axis: str) -> tuple[list[float], str, dict]:
    st = await _state(sel)
    sp = st["spectrum"]
    pk = await _peaks(sel)
    if sp.get("dim", 1) == 1:
        if axis == "f1":
            raise RuntimeError("a 1D spectrum has no F1 axis")
        return [p["delta"] for p in pk], sp.get("nucleus"), st
    nuc = sp.get("nucleus") if axis == "f2" else sp.get("nucleus_f1")
    t2, t1 = analysis.default_tols(sp)
    cl = analysis.cluster_peaks(pk, t2, t1)
    return [c["f2"] if axis == "f2" else c["f1"] for c in cl], nuc, st


@mcp.tool()
@_safe
async def mnova_align_axis(spectrum: str | int, reference_spectrum: str | int, axis: Literal["f2", "f1"] = "f2",
                           reference_axis: Literal["f2", "f1"] = "f2", tolerance_ppm: float | None = None,
                           max_shift_ppm: float | None = None, apply: bool = False) -> dict:
    """Copy the referencing of an already referenced spectrum onto one axis of another spectrum (typically a
    2D axis from a referenced 1H or 13C), by finding the shift that superimposes the most peak positions
    (both spectra need picked peaks; the nuclei must match). Reports matched counts and the runner-up shift;
    'confident' requires >=3 matches and 1.5x the runner-up. apply=true re-references only when confident.
    tolerance default: 0.02 ppm (1H) / 0.4 ppm (13C)."""
    try:
        tpos, tnuc, tst = await _axis_positions(_sel(spectrum), axis)
        rpos, rnuc, rst = await _axis_positions(_sel(reference_spectrum), reference_axis)
    except RuntimeError as e:
        return _err(str(e))
    if tnuc != rnuc:
        return _err(f"nuclei differ: target {axis} is {tnuc}, reference {reference_axis} is {rnuc}")
    if not tpos or not rpos:
        return _err("No picked peaks on one of the spectra: run peak_picking first.")
    tol = tolerance_ppm or (0.02 if tnuc == "1H" else 0.4)
    res = analysis.best_offset(tpos, rpos, tol, max_shift_ppm)
    data = {"target": tst.get("spectrum_used"), "reference": rst.get("spectrum_used"), "axis": axis,
            "nucleus": tnuc, "tolerance_ppm": tol, **res, "applied": False}
    if apply and res.get("ok") and res.get("confident"):
        x = sorted(tpos)[len(tpos) // 2]
        r = await _call("mb_setReference", _sel(spectrum), x, x + res["offset_ppm"], axis, 0, "-")
        data["applied"] = r.get("ok", False)
        data["reference_result"] = r.get("data")
        if not r.get("ok"):
            return {"ok": False, "data": data, "errors": r.get("errors", [])}
    elif apply:
        data["note"] = "Not applied: alignment not confident (or failed). Inspect and use mnova_set_reference."
    return {"ok": res.get("ok", False), "data": data, "errors": [] if res.get("ok") else [res.get("reason", "")]}


@mcp.tool()
@_safe
async def mnova_get_region_2d(f2_from_ppm: float, f2_to_ppm: float, f1_from_ppm: float, f1_to_ppm: float,
                              max_f2: int = 32, max_f1: int = 32, spectrum: str | int | None = None) -> dict:
    """2D only. Coarse intensity grid of a zone (rows = F1, columns = F2), each cell keeping the signed value of
    largest magnitude. Useful to check a weak or ambiguous cross peak and its sign."""
    return await _call("mb_getRegion2D", _sel(spectrum), f2_from_ppm, f2_to_ppm, f1_from_ppm, f1_to_ppm,
                       _clamp(max_f2, 2, 256), _clamp(max_f1, 2, 256))


@mcp.tool()
@_safe
async def mnova_get_correlations(spectrum: str | int | None = None, min_rel_intensity: float = 0.02,
                                 f2_range: list[float] | None = None, f1_range: list[float] | None = None,
                                 tolerance_f2: float | None = None, tolerance_f1: float | None = None,
                                 include_solvent: bool = False,
                                 ch2_sign: Literal["auto", "positive", "negative"] = "auto") -> dict:
    """Cross peaks of a 2D spectrum, grouped and interpreted by experiment type (from experiment/pulse
    sequence/nuclei): COSY/TOCSY/NOESY/ROESY -> diagonal removed, symmetric pairs merged (NOESY/ROESY: sign vs
    diagonal); HSQC/HMQC -> one-bond H/C pairs, with CH/CH3 vs CH2 from the sign only if the experiment is
    edited (sign convention taken from the residual solvent cross peak, or from ch2_sign); HMBC -> grouped by
    proton, possible residual 1J doublets flagged. Peaks of one spot are merged within tolerances (default ~3
    digital points). Needs peak picking first. No assignment is made."""
    sel = _sel(spectrum)
    try:
        st = await _state(sel)
        if st["spectrum"].get("dim") != 2:
            return _err("get_correlations needs a 2D spectrum.")
        peaks = await _peaks(sel)
    except RuntimeError as e:
        return _err(str(e))
    if not peaks:
        return _err("No picked peaks: run mnova_process(['peak_picking']) on this spectrum first.")
    res = analysis.correlations(_info(st), st["spectrum"], peaks, min_rel_intensity=min_rel_intensity,
                                f2_range=f2_range, f1_range=f1_range, tol_f2=tolerance_f2, tol_f1=tolerance_f1,
                                include_solvent=include_solvent, ch2_sign=ch2_sign,
                                solvent=st["spectrum"].get("solvent"))
    return {"ok": True, "data": {"spectrum_used": st.get("spectrum_used"), **res}, "errors": []}


def _auto_pick(spectra: list[dict], want: str) -> list[dict]:
    def exp(s):
        return f"{s.get('experiment') or ''} {s.get('pulse_sequence') or ''}".lower()
    if want == "h1":
        return [s for s in spectra if s["dim"] == 1 and s.get("nucleus") == "1H"]
    if want == "c13":
        return [s for s in spectra if s["dim"] == 1 and s.get("nucleus") == "13C"
                and not any(k in exp(s) for k in ("dept", "jmod", "apt"))]
    if want == "apt":
        return [s for s in spectra if s["dim"] == 1 and s.get("nucleus") == "13C" and any(k in exp(s) for k in ("jmod", "apt"))]
    if want == "dept135":
        return [s for s in spectra if s["dim"] == 1 and "dept" in exp(s) and "135" in exp(s)]
    if want == "dept90":
        return [s for s in spectra if s["dim"] == 1 and "dept" in exp(s) and "90" in exp(s)]
    kinds = {"hsqc": ("HSQC", "HMQC", "HETCOR"), "cosy": ("COSY", "TOCSY"), "hmbc": ("HMBC",)}[want]
    return [s for s in spectra if s["dim"] == 2 and analysis.classify_2d(s)["kind"] in kinds]


@mcp.tool()
@_safe
async def mnova_build_table(h1: str | int | None = None, c13: str | int | None = None,
                            apt: str | int | None = None, dept135: str | int | None = None,
                            dept90: str | int | None = None, hsqc: str | int | None = None,
                            cosy: str | int | None = None, hmbc: str | int | None = None,
                            tolerance_h: float = 0.03, tolerance_c: float = 0.5,
                            auto_select: bool = True) -> dict:
    """Raw cross-spectrum table, one entry per carbon: delta C (from 13C, or HSQC/HMBC when hidden),
    DEPT-135/DEPT-90/APT evidence and the multiplicity they imply, HSQC-attached protons with their 1H
    multiplet (delta, category, J, nH), COSY partners of those protons (and the carbon they sit on), and HMBC
    protons seen from the carbon; plus 1H multiplets on no carbon (e.g. OH/NH). Each argument selects a
    spectrum (index or text); with auto_select, missing ones are chosen by type (the first if several, listed
    in 'selection'). Needs peak picking on all spectra and multiplet analysis on the 1H. All spectra must
    already be referenced. No chemical assignment is made."""
    lst = await _call("mb_listSpectra")
    if not lst.get("ok"):
        return lst
    spectra = lst["data"]["spectra"]
    given = {"h1": h1, "c13": c13, "apt": apt, "dept135": dept135, "dept90": dept90,
             "hsqc": hsqc, "cosy": cosy, "hmbc": hmbc}
    selection, sels = {}, {}
    for k, v in given.items():
        if v is not None and str(v).strip() != "":
            sels[k] = _sel(v)
            selection[k] = {"given": str(v)}
        elif auto_select:
            c = _auto_pick(spectra, k)
            if c:
                sels[k] = str(c[0]["index"])
                selection[k] = {"auto": c[0]["index"], "title": c[0].get("title"), "experiment": c[0].get("experiment"),
                                "alternatives": [x["index"] for x in c[1:]]}
    errors: list[str] = []

    async def peaks_of(k):
        if k not in sels:
            return None
        try:
            p = await _peaks(sels[k])
            if not p:
                errors.append(f"{k}: no picked peaks (run peak_picking)")
            return p
        except RuntimeError as e:
            errors.append(f"{k}: {e}")
            return None

    async def corr_of(k):
        if k not in sels:
            return None
        try:
            st = await _state(sels[k])
            p = await _peaks(sels[k])
        except RuntimeError as e:
            errors.append(f"{k}: {e}")
            return None
        if not p:
            errors.append(f"{k}: no picked peaks (run peak_picking)")
            return None
        return analysis.correlations(_info(st), st["spectrum"], p, solvent=st["spectrum"].get("solvent"))

    h1_mult = None
    solvent = None
    if "h1" in sels:
        r = await _call("mb_getMultiplets", sels["h1"])
        if r.get("ok"):
            h1_mult = r["data"].get("multiplets") or []
            if not h1_mult:
                errors.append("h1: no multiplets (run multiplet_analysis)")
        else:
            errors.extend(f"h1: {e}" for e in r.get("errors", []))
        try:
            solvent = (await _state(sels["h1"]))["spectrum"].get("solvent")
        except RuntimeError:
            pass
    table = analysis.build_table(
        h1_mult=h1_mult, c13_peaks=await peaks_of("c13") if "c13" in sels else await peaks_of("apt"),
        c13_kind="13C" if "c13" in sels else ("APT/JMOD" if "apt" in sels else None),
        dept135=await peaks_of("dept135"), dept90=await peaks_of("dept90"), apt_peaks=await peaks_of("apt"),
        hsqc=await corr_of("hsqc"), cosy=await corr_of("cosy"), hmbc=await corr_of("hmbc"),
        tol_h=tolerance_h, tol_c=tolerance_c, solvent=solvent)
    return {"ok": True, "data": {"selection": selection, **table}, "errors": errors}


Step = Literal["auto_phase", "baseline", "reference_solvent", "peak_picking", "multiplet_analysis", "auto_integration"]


@mcp.tool()
@_safe
async def mnova_process(steps: list[Step], spectrum: str | int | None = None) -> dict:
    """Apply processing steps in order: auto_phase (Regions Analysis), baseline (Bernstein, order 3),
    reference_solvent (may mis-reference a badly referenced spectrum: check the result),
    peak_picking (GSD), multiplet_analysis (1D only), auto_integration."""
    if not steps:
        return {"ok": False, "data": {}, "errors": ["no steps given"]}
    return await _call("mb_process", _sel(spectrum), "+".join(steps))


@mcp.tool()
@_safe
async def mnova_add_integral(from_ppm: float, to_ppm: float, spectrum: str | int | None = None) -> dict:
    """1D only. Add an integral over [from_ppm, to_ppm] and return the updated integral list."""
    return await _call("mb_addIntegral", _sel(spectrum), from_ppm, to_ppm)


@mcp.tool()
@_safe
async def mnova_remove_integral(from_ppm: float, to_ppm: float, spectrum: str | int | None = None) -> dict:
    """1D only. Remove the integral(s) lying inside [from_ppm, to_ppm]; if none lies fully inside,
    remove the one overlapping it most. Returns what was removed and the remaining integrals."""
    return await _call("mb_removeIntegral", _sel(spectrum), from_ppm, to_ppm)


@mcp.tool()
@_safe
async def mnova_normalize_integrals(from_ppm: float, to_ppm: float, n_h: float, spectrum: str | int | None = None) -> dict:
    """1D only. Normalize integrals so that the existing integral overlapping [from_ppm, to_ppm]
    (e.g. a multiplet's range) reads n_h."""
    return await _call("mb_normalizeIntegrals", _sel(spectrum), from_ppm, to_ppm, n_h)


if __name__ == "__main__":
    mcp.run()
