# eda-flow-orchestrator

A Python (Tkinter) desktop tool that runs a Synopsys RTL-to-GDSII flow stage by stage, reads every log and report, and decides PASS or FAIL for each stage by explicit rules. PPA results of each run are stored in SQLite so that design iterations can be compared side by side.

I built it during the KDT system semiconductor design program for the [KDT_CISC](https://github.com/Minchan6847/KDT_CISC) project and reused it for [KDT_ORCA](https://github.com/Minchan6847/KDT_ORCA). This repository is the stand-alone version: the engine is design-independent, and everything that differs between designs lives in one config file.

![Stage table and PPA table](docs/images/orchestrator_PPA_table.png)

## What it does

- **Runs the flow.** Up to 29 stages across VCS, Design Compiler, Formality, IC Compiler II (including Library Manager), StarRC and PrimeTime (including DMSA ECO), with dependencies and hard stop on failure. You can run the full cycle or only selected stages.
- **Judges each stage by its reports, not only by its exit code.** For example:
  - ICC2 routing, post-ECO and filler stages must pass `check_routes`, `check_lvs`, `check_pg_drc`, `check_pg_connectivity`, `check_pg_missing_vias`, `check_legality` and `check_mv_design`.
  - Placement, CTS and routing WNS must stay within a tolerance of the clock period.
  - PrimeTime ECO stages fail on any real `VIOLATED` line in the all-violators report.
  - Formality stages fail on `Verification FAILED` or any non-zero `Failing (not equivalent)` count.
- **Tracks PPA.** WNS/TNS/NVE for setup and hold, logic DRC, cell area, power per scenario and LVT ratio at DC and at each ICC2 checkpoint, saved per cycle and plotted across cycles.
- **Imports existing runs.** It rebuilds stage status, issues and the PPA table from a finished flow directory without rerunning any tool.

## Design profiles

The `design` section of a flow config holds every design-specific setting. Two real examples are included:

| Setting | [`configs/cisc.json`](configs/cisc.json) | [`configs/orca.json`](configs/orca.json) |
|---|---|---|
| STA scenarios | 3 (`func_0p78v`, `func_0p85v`, `func_1p05v`) | 6 (`func/test` × `ff/ss` × `125c/m40c`) |
| Clock period | 1.4 ns | — (WNS checks off) |
| WNS tolerance | placement 1 %, CTS 0.1 %, routing 0.01 % of the period | — |
| Routing report checkpoint | `route_opt-3` | `route_opt-7` |
| Post-DC SDF fix-up | on (clock inverter `clk_gen1/U1`) | off |
| Stages | 25 | 29 (PrimeTime split per corner) |

```jsonc
"design": {
  "name": "CISC",
  "clock_period_ns": 1.4,
  "scenarios": ["func_0p78v", "func_0p85v", "func_1p05v"],
  "icc2_report_vars": { "ICC2_ROUTING": "route_opt-3" },
  "qor_policy": {
    "ICC2_PLACEMENT": { "wns_tolerance_pct": 1.0 },
    "ICC2_CTS":       { "wns_tolerance_pct": 0.1 },
    "ICC2_ROUTING":   { "wns_tolerance_pct": 0.01, "max_drc_nets": 1 }
  },
  "sdf_patch": { "enabled": true, "instance": "clk_gen1/U1", ... }
}
```

The PPA table rows are generated from `scenarios`. A stage can choose a PASS/FAIL rule explicitly with `"policy"`; for example, ORCA's per-corner `PT_ROUTE_func_ss_125c` stages use `"policy": "pt_route"`. Otherwise the rule is chosen by stage name.

**Why the SDF fix-up exists (CISC).** In post-synthesis gate-level simulation every register went to X. The inverter that derives `N_CLK` drove 57 flops, and its falling delay (0.855 ns) exceeded the half period (0.7 ns). Synthesis does not fix design rules on the clock network, and CTS absorbs this delay later, so the flow keeps the original SDF as `*.org` and zeroes only that one IOPATH delay for pre-layout GLS.

## Run

```bash
python3 -m pip install -r requirements.txt
python3 app.py --config configs/cisc.json     # or configs/orca.json
```

Set `project_root` in the config, or use **Browse → Save Root** in the GUI, to point at the flow directory (`tools_cisc/`, `tools_orca/`). Synopsys tools and the SAED32 library are not included; **Import Existing Logs** works on any finished run without them.

## Validation

The refactor from the project-specific version was checked against the real CISC run:

- On the full set of CISC logs and reports, all 25 stage results, issues, metrics and all 126 PPA table cells are identical to the original code's output.
- Report values were changed just above and below each PASS/FAIL limit (placement, CTS and routing WNS, routing DRC nets, filler NVE), and the original and the refactored versions agreed in every case.
- The SDF fix-up reproduces the committed patched SDF files byte for byte.
- `python3 -m pytest` runs the unit tests in `tests/`, which need no EDA tools.

## Layout

| Path | Contents |
|---|---|
| `edaflow/orchestrator.py` | Stage runner: dependencies, hard stop, log capture, runtime cache |
| `edaflow/parsers.py` | Log classification and per-stage PASS/FAIL policies |
| `edaflow/ppa_table.py` | PPA extraction from DC/ICC2 QoR, power and Vt reports |
| `edaflow/design.py` | Design profile loaded from the config |
| `edaflow/sdf_patch.py` | Optional SDF IOPATH fix-up |
| `edaflow/storage.py` | SQLite cycle DB and CSV export |
| `edaflow/gui.py` | Tkinter GUI with stage table, console, PPA table and graphs |
| `configs/` | Flow configs for CISC and ORCA |

<details>
<summary>More screenshots</summary>

![Stage table](docs/images/orchestrator_Stage_table.png)
![PPA graph across cycles](docs/images/orchestrator_PPA_graph_multi_cycle.png)
![Issues tab](docs/images/orchestrator_Issues_tap_PT_ECO_DMSA_error.png)
![Cycle DB](docs/images/orchestrator_Cycle_DB_tap.png)

</details>
