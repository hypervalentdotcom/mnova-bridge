"""mnova-bridge: MCP stdio server that drives a running MestReNova instance.

Each tool runs   MestReNova.exe bridge.qs -sf "function,<out.json>,args..." -w
and reads the JSON that the script writes ({ok, data, errors}).
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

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
        if c and " " not in c and "," not in c:
            p = Path(c)
            p.mkdir(parents=True, exist_ok=True)
            return p
    raise RuntimeError("No temp folder without spaces/commas found; set MNOVA_BRIDGE_TMP.")


TMP = _tmp_dir()
_lock = asyncio.Lock()


def _fmt(x: Any) -> str:
    s = repr(float(x)) if isinstance(x, (int, float)) and not isinstance(x, bool) else str(x)
    if "," in s or '"' in s:
        raise ValueError(f"argument may not contain commas or quotes: {s!r}")
    return s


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
        "Most spectra on this PC are in CDCl3: reference on residual CHCl3 at 7.26 ppm (1H) / 77.16 ppm (13C) "
        "with mnova_set_reference; check that peak first with mnova_get_peaks or mnova_get_region, since "
        "imported spectra can be offset by several ppm and reference_solvent can then pick the wrong peak. "
        "A document can hold several spectra (1H, 13C, DEPT, COSY...): call mnova_list_spectra first, then "
        "pass `spectrum` to the other tools. " + SPECTRUM_DOC
    ),
)


# ---------------- read tools ----------------

def _sel(spectrum: str | int | None) -> str:
    s = "-" if spectrum is None or str(spectrum).strip() == "" else str(spectrum).strip()
    if "," in s or '"' in s:
        raise ValueError("spectrum selector may not contain commas or quotes")
    return s


@mcp.tool()
async def mnova_list_spectra() -> dict:
    """List every NMR spectrum of the active Mnova document: index, page, dim (1D/2D), nucleus
    (F2 for 2D, plus nucleus_f1), experiment type, pulse sequence, solvent, title, which one is
    selected (active), and counts of peaks/multiplets/integrals. Use the index or nucleus/experiment
    as the `spectrum` argument of the other tools."""
    return await _call("mb_listSpectra")


@mcp.tool()
async def mnova_get_state(spectrum: str | int | None = None) -> dict:
    """Mnova version, document, number of spectra, and a summary of one spectrum: dim, nucleus,
    frequency (MHz), solvent, scale limits (displayed ppm range), counts of peaks, multiplets and integrals."""
    return await _call("mb_getState", _sel(spectrum))


@mcp.tool()
async def mnova_get_multiplets(spectrum: str | int | None = None) -> dict:
    """Multiplets of a 1D spectrum: delta (ppm), range, category (s, d, t, m...), nH,
    raw integral and J couplings in Hz (empty list when the multiplet has none, e.g. 'm' or 's')."""
    return await _call("mb_getMultiplets", _sel(spectrum))


@mcp.tool()
async def mnova_get_peaks(max_n: int = 100, spectrum: str | int | None = None) -> dict:
    """The max_n most intense picked peaks. 1D: delta (ppm), intensity, sorted by delta descending.
    2D: delta_f2 (direct), delta_f1, intensity."""
    return await _call("mb_getPeaks", _sel(spectrum), int(max_n))


@mcp.tool()
async def mnova_get_integrals(spectrum: str | int | None = None) -> dict:
    """Integrals of a spectrum: ppm ranges, raw values, normalized values and norm_value."""
    return await _call("mb_getIntegrals", _sel(spectrum))


@mcp.tool()
async def mnova_get_region(from_ppm: float, to_ppm: float, max_points: int = 512, spectrum: str | int | None = None) -> dict:
    """1D only. Spectrum intensities between from_ppm and to_ppm, downsampled to at most max_points
    (keeps the largest |intensity| of each bucket so peaks survive)."""
    return await _call("mb_getRegion", _sel(spectrum), from_ppm, to_ppm, int(max_points))


@mcp.tool()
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
async def mnova_set_reference(old_ppm: float, new_ppm: float, spectrum: str | int | None = None) -> dict:
    """1D only. Re-reference the spectrum: the peak found near old_ppm (±0.05 ppm) is moved to new_ppm.
    Turns off automatic referencing by solvent so it does not override this."""
    return await _call("mb_setReference", _sel(spectrum), old_ppm, new_ppm)


Step = Literal["auto_phase", "baseline", "reference_solvent", "peak_picking", "multiplet_analysis", "auto_integration"]


@mcp.tool()
async def mnova_process(steps: list[Step], spectrum: str | int | None = None) -> dict:
    """Apply processing steps in order: auto_phase (Regions Analysis), baseline (Bernstein, order 3),
    reference_solvent (may mis-reference a badly referenced spectrum: check the result),
    peak_picking (GSD), multiplet_analysis (1D only), auto_integration."""
    if not steps:
        return {"ok": False, "data": {}, "errors": ["no steps given"]}
    return await _call("mb_process", _sel(spectrum), "+".join(steps))


@mcp.tool()
async def mnova_add_integral(from_ppm: float, to_ppm: float, spectrum: str | int | None = None) -> dict:
    """1D only. Add an integral over [from_ppm, to_ppm] and return the updated integral list."""
    return await _call("mb_addIntegral", _sel(spectrum), from_ppm, to_ppm)


@mcp.tool()
async def mnova_remove_integral(from_ppm: float, to_ppm: float, spectrum: str | int | None = None) -> dict:
    """1D only. Remove the integral(s) lying inside [from_ppm, to_ppm]; if none lies fully inside,
    remove the one overlapping it most. Returns what was removed and the remaining integrals."""
    return await _call("mb_removeIntegral", _sel(spectrum), from_ppm, to_ppm)


@mcp.tool()
async def mnova_normalize_integrals(from_ppm: float, to_ppm: float, n_h: float, spectrum: str | int | None = None) -> dict:
    """1D only. Normalize integrals so that the existing integral overlapping [from_ppm, to_ppm]
    (e.g. a multiplet's range) reads n_h."""
    return await _call("mb_normalizeIntegrals", _sel(spectrum), from_ppm, to_ppm, n_h)


if __name__ == "__main__":
    mcp.run()
