# CISC RTL-to-GDSII Python Orchestrator v2.26

Tkinter-based orchestration GUI for the CISC RTL-to-GDSII training flow.

## Run

```bash
python3 -m pip install -r requirements.txt --user
python3 app.py
```

## v2.26 changes

- Added `FM_POST_ROUTING` immediately after `ICC2_ROUTING`.
- All Formality stages now share one equivalence policy:
  - PASS when `Verification SUCCEEDED` appears.
  - `Failing (not equivalent) 0 ... 0` is not treated as a failure.
  - non-zero failing equivalence counts or `Verification FAILED` cause FAIL.
- `ICC2_FILLER` now requires `post_Filler_Insertion-report_qor-summary.rpt` to have:
  - Design Setup NVE = 0
  - Design Hold NVE = 0
  - Nets with DRC Violations = 0
- Routing, Apply-PT-ECO, and Filler reuse the same physical-check helper functions for:
  - check_routes
  - check_pg_missing_vias
  - check_pg_drc
  - check_pg_connectivity
  - check_lvs
  - check_legality
  - check_mv_design
- Check-report parsing was validated against the uploaded route/apply-PTECO/floorplan/placement/CTS sample reports.

## Notes

The detailed PASS/FAIL policy is documented in the assistant response for v2.26 and implemented in `cisc_flow/parsers.py`.

## v2.27 notes

- Default Project Root is `/home/user/Desktop/all_lab_student/tools_cisc`.
- `Import Existing Logs` is intentionally a superset of `Read Existing Reports`: it reconstructs stage status/issues from logs and then refreshes/saves the PPA table from existing report files under the same Project Root.
- Floorplan PNS checks reuse the same low-level PG report helpers as Routing / Apply-PT-ECO / Filler. `check_mv_design` is centralized in one helper and reused by all stages that require MV clean checks.

## v2.28 notes

- Cycle rename dialog no longer uses Tk `grab_set()`, avoiding remote X11/VNC
  failures such as `TclError: grab failed: keyboard or pointer frozen`.
- The user-facing CSV export is now located in `Cycle DB` as
  `Export Metrics CSV Selected Cycle`.
- The exporter writes one CSV file per selected cycle into a user-selected
  folder. Each file is named `<cycle_name>.csv` and mirrors `PPA Graphs -> Table`:
  `metric` rows by PPA stage columns.

## v2.29 notes

- Stage runtime metadata is persisted to `${ProjectRoot}/_orchestrator/stage_runtime_cache.json` after every stage.  `Import Existing Logs` uses this cache to restore `rc` and `elapsed` values when the original tool logs do not contain orchestrator footer metadata.
- The flow status label now always includes total elapsed time in the format `00h 00m 00.0s`.
- During a running flow, total elapsed time updates as wall-clock time.  After completion or import, it shows the sum of stage elapsed values currently displayed in the stage table.
- The stage table and Console are now inside a vertical resizable pane.  Drag the horizontal sash between them to increase the stage-table height or console height.
- The stage table now has vertical and horizontal scrollbars.

## v2.30 note

- Fixed the initial left-pane split so the stage status table is visible immediately on startup.
- The stage table / console split now uses `tk.PanedWindow` with explicit pane minsize values and a one-time delayed sash placement after Tk geometry is ready. This avoids a remote X11/Tk issue where `ttk.PanedWindow` could initialize the top pane at zero height.
