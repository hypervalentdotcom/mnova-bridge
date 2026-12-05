# mnova-bridge

MCP server (stdio, Python) that lets Claude read and drive the MestReNova window open on this PC.
Each tool runs `MestReNova.exe bridge.qs -sf "function,<out.json>,args" -w` in the running Mnova
instance and reads the JSON `{ok, data, errors}` that the script writes.

## Files

- `server.py` – the MCP server (SDK `mcp` 2.x, `MCPServer`).
- `bridge.qs` – the Mnova script functions called by the tools.
- `test_client.py` – small MCP stdio client: `.venv\Scripts\python.exe test_client.py mnova_get_state "{}"`.
- `claude_desktop_config.snippet.json` – the entry to add to Claude Desktop.
- `tmp\` – one result file per call, deleted after reading.

## Install

```powershell
& "C:\Program Files\Python314\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install mcp
```

## Claude Desktop

Add the `mnova-bridge` entry from `claude_desktop_config.snippet.json` under `mcpServers` in
`%APPDATA%\Claude\claude_desktop_config.json`, then fully quit and restart Claude Desktop.

Environment variables: `MNOVA_EXE` (default `C:\Program Files\MestReNova\MestReNova.exe`),
`MNOVA_TIMEOUT` (seconds, default 60), `MNOVA_BRIDGE_TMP` (result folder; no spaces or commas).

## Tools

Every tool except `mnova_list_spectra` takes an optional `spectrum`: omitted = the spectrum selected
in Mnova; an index from `mnova_list_spectra` ("2"); or text matched against nucleus ("13C"),
experiment ("DEPT-135", "JMOD", "COSY"), pulse sequence or title. It must match one spectrum (if
several match and one is selected, that one is used). `mnova_show` on another spectrum brings its
page to the front and makes it the selected one.

Read: `mnova_list_spectra`, `mnova_get_state`, `mnova_get_multiplets` (δ, range, category, nH, integral, J in Hz),
`mnova_get_peaks(max_n)`, `mnova_get_integrals`, `mnova_get_region(from_ppm, to_ppm, max_points)`,
`mnova_show(from_ppm, to_ppm | full=true)`.

Write: `mnova_set_reference(old_ppm, new_ppm)`, `mnova_process(steps)` with steps among
`auto_phase, baseline, reference_solvent, peak_picking, multiplet_analysis, auto_integration`,
`mnova_add_integral(from_ppm, to_ppm)`, `mnova_remove_integral(from_ppm, to_ppm)`,
`mnova_normalize_integrals(from_ppm, to_ppm, n_h)`.

Notes: peak lists are not recomputed when the spectrum is re-phased or baseline-corrected:
run `peak_picking` again afterwards. If MestReNova is not running, every tool refuses at once
(otherwise each call would start a hidden, empty Mnova).

There is deliberately no tool to run arbitrary scripts.

## Limits

- MestReNova must be open, with one instance only. Tools act on the active document
  (the Mnova tab in front); spectra are found on all its pages.
- 2D support is partial and untested so far: peaks (delta_f2, delta_f1), integrals, F1/F2 zoom.
  Multiplets, get_region, set_reference, add/normalize integrals are refused for 2D.
- Write tools change the document in memory only (nothing is saved), but Mnova's undo is not
  guaranteed to revert them.
- `reference_solvent` can mis-reference a spectrum that was badly referenced to begin with;
  prefer `mnova_set_reference` and check the result.
- Calls are serialized (one at a time), 60 s timeout. Success is judged on the JSON written,
  not on Mnova's exit code (105 was seen on success).
- Mnova's script `File` API could not write under `%AppData%`, hence `tmp\` next to the server.
- Peak `width` is returned in Mnova's own units (it looks like ppm).

## Hermes Agent

In `%LOCALAPPDATA%\hermes\config.yaml`, under `mcp_servers:`:

```yaml
  mnova-bridge:
    command: C:\Users\oscar\mnova-bridge\.venv\Scripts\python.exe
    args:
      - C:\Users\oscar\mnova-bridge\server.py
    env:
      MNOVA_EXE: C:\Program Files\MestReNova\MestReNova.exe
    timeout: 120
    connect_timeout: 30
    enabled: true
```

Then `/reload-mcp` (or restart the Hermes gateway).

## Requirements

Windows, MestReNova 14.3+ (tested with 14.3.3), Python 3.11+ (tested 3.14.3). `pip install -r requirements.txt`.
Not versioned here: `.venv\`, `tmp\`.
