from __future__ import annotations
import re
from pathlib import Path
from typing import Dict, Optional

PPA_COLUMNS = [
    "DC_SYNTH",
    "ICC2_PLACEMENT",
    "ICC2_CTS",
    "ICC2_ROUTING",
    "ICC2_APPLY_PT_ECO",
    "ICC2_FILLER",
]

PPA_METRICS = [
    "Setup_WNS", "Setup_TNS", "Setup_NVE",
    "Hold_WNS", "Hold_TNS", "Hold_NVE",
    "Logic_DRC", "Cell_Area",
    "Internal_Power_func_0p78v", "Switching_Power_func_0p78v", "Leakage_Power_func_0p78v", "Total_Power_func_0p78v",
    "Internal_Power_func_0p85v", "Switching_Power_func_0p85v", "Leakage_Power_func_0p85v", "Total_Power_func_0p85v",
    "Internal_Power_func_1p05v", "Switching_Power_func_1p05v", "Leakage_Power_func_1p05v", "Total_Power_func_1p05v",
    "LVt_Count",
]

PPA_ROW_LABELS = {
    "Setup_WNS": "Setup_WNS[ns]",
    "Setup_TNS": "Setup_TNS[ns]",
    "Setup_NVE": "Setup_NVE",
    "Hold_WNS": "Hold_WNS[ns]",
    "Hold_TNS": "Hold_TNS[ns]",
    "Hold_NVE": "Hold_NVE",
    "Logic_DRC": "Logic_DRC",
    "Cell_Area": "Cell_Area[um2]",
    "Internal_Power_func_0p78v": "Internal_Power_func_0p78v[uW]",
    "Switching_Power_func_0p78v": "Switching_Power_func_0p78v[uW]",
    "Leakage_Power_func_0p78v": "Leakage_Power_func_0p78v[uW]",
    "Total_Power_func_0p78v": "Total_Power_func_0p78v[uW]",
    "Internal_Power_func_0p85v": "Internal_Power_func_0p85v[uW]",
    "Switching_Power_func_0p85v": "Switching_Power_func_0p85v[uW]",
    "Leakage_Power_func_0p85v": "Leakage_Power_func_0p85v[uW]",
    "Total_Power_func_0p85v": "Total_Power_func_0p85v[uW]",
    "Internal_Power_func_1p05v": "Internal_Power_func_1p05v[uW]",
    "Switching_Power_func_1p05v": "Switching_Power_func_1p05v[uW]",
    "Leakage_Power_func_1p05v": "Leakage_Power_func_1p05v[uW]",
    "Total_Power_func_1p05v": "Total_Power_func_1p05v[uW]",
    "LVt_Count": "LVt_Count[%]",
}
PPA_ROWS = [PPA_ROW_LABELS[m] for m in PPA_METRICS]
LABEL_TO_METRIC = {v: k for k, v in PPA_ROW_LABELS.items()}

SCENARIOS = ["func_0p78v", "func_0p85v", "func_1p05v"]
_FLOAT = r"[-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?"

ICC2_PPA_SOURCES = {
    "ICC2_PLACEMENT": ("icc2/{MCMM}/{TOPO}/4.Placement/post_place_opt", "post_place_opt"),
    "ICC2_CTS": ("icc2/{MCMM}/{TOPO}/5.CTS/from_final_opto", "from_final_opto"),
    "ICC2_ROUTING": ("icc2/{MCMM}/{TOPO}/6.Routing/route_opt-3", "route_opt-3"),
    "ICC2_APPLY_PT_ECO": ("icc2/{MCMM}/{TOPO}/7.PT_ECO/post_PT_ECO", "post_PT_ECO"),
    "ICC2_FILLER": ("icc2/{MCMM}/{TOPO}/8.Filler/post_Filler_Insertion", "post_Filler_Insertion"),
}


def blank_table() -> Dict[str, Dict[str, str]]:
    return {row: {col: "" for col in PPA_COLUMNS} for row in PPA_ROWS}


def to_float_or_none(value: str) -> Optional[float]:
    try:
        if value is None or str(value).strip() == "":
            return None
        return float(str(value).replace(",", ""))
    except Exception:
        return None


def _fmt(value: Optional[float], *, fixed6: bool = False) -> str:
    """Format table values without scientific notation.

    Tiny WNS values such as 3e-06 are displayed as 0.000003.
    Power rows use fixed 6 decimals; other real-valued rows keep up to
    6 decimals while dropping trailing zeros.
    """
    if value is None:
        return ""
    if fixed6:
        return f"{value:.6f}"
    text = f"{value:.6f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text == "-0":
        text = "0"
    return text


def _fmt_power_uw(value: Optional[float]) -> str:
    return _fmt(value, fixed6=True)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except FileNotFoundError:
        return ""


def _to_float(s: str) -> Optional[float]:
    return to_float_or_none(s)


def _unit_scale(unit: str) -> float:
    """Normalize power values to uW for table readability."""
    u = unit.strip().lower()
    if u == "uw":
        return 1.0
    if u == "mw":
        return 1e3
    if u == "w":
        return 1e6
    if u == "nw":
        return 1e-3
    if u == "pw":
        return 1e-6
    return 1.0


def _value_with_unit_to_uw(value: str, unit: str) -> Optional[float]:
    v = _to_float(value)
    if v is None:
        return None
    return v * _unit_scale(unit)


def _dc_violation_mag_to_signed(value: str) -> str:
    """DC summary uses positive magnitudes for violations; display them negative."""
    v = _to_float(value)
    if v is None:
        return ""
    if abs(v) == 0:
        return "0"
    return _fmt(-abs(v))


def _labelize(out: Dict[str, str]) -> Dict[str, str]:
    return {PPA_ROW_LABELS[k]: v for k, v in out.items() if k in PPA_ROW_LABELS}


def _parse_design_qor_summary(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    setup = re.search(r"^\s*Design\s+\(Setup\)\s+(%s)\s+(%s)\s+(\d+)" % (_FLOAT, _FLOAT), text, re.M)
    hold = re.search(r"^\s*Design\s+\(Hold\)\s+(%s)\s+(%s)\s+(\d+)" % (_FLOAT, _FLOAT), text, re.M)
    if setup:
        out["Setup_WNS"] = _fmt(_to_float(setup.group(1)))
        out["Setup_TNS"] = _fmt(_to_float(setup.group(2)))
        out["Setup_NVE"] = setup.group(3)
    if hold:
        out["Hold_WNS"] = _fmt(_to_float(hold.group(1)))
        out["Hold_TNS"] = _fmt(_to_float(hold.group(2)))
        out["Hold_NVE"] = hold.group(3)
    m = re.search(r"Nets\s+with\s+DRC\s+Violations\s*:\s*(\d+)", text, re.I)
    if m:
        out["Logic_DRC"] = m.group(1)
    m = re.search(r"Cell\s+Area\s+\(netlist\)\s*:\s*(%s)" % _FLOAT, text, re.I)
    if m:
        out["Cell_Area"] = _fmt(_to_float(m.group(1)))
    return out


def _parse_dc_qor(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    setup = re.search(r"^\s*Design\s+WNS:\s*(%s)\s+TNS:\s*(%s)\s+Number\s+of\s+Violating\s+Paths:\s*(\d+)" % (_FLOAT, _FLOAT), text, re.M)
    hold = re.search(r"^\s*Design\s+\(Hold\)\s+WNS:\s*(%s)\s+TNS:\s*(%s)\s+Number\s+of\s+Violating\s+Paths:\s*(\d+)" % (_FLOAT, _FLOAT), text, re.M)
    if setup:
        out["Setup_WNS"] = _dc_violation_mag_to_signed(setup.group(1))
        out["Setup_TNS"] = _dc_violation_mag_to_signed(setup.group(2))
        out["Setup_NVE"] = setup.group(3)
    if hold:
        out["Hold_WNS"] = _dc_violation_mag_to_signed(hold.group(1))
        out["Hold_TNS"] = _dc_violation_mag_to_signed(hold.group(2))
        out["Hold_NVE"] = hold.group(3)
    m = re.search(r"Nets\s+With\s+Violations\s*:\s*(\d+)", text, re.I)
    if m:
        out["Logic_DRC"] = m.group(1)
    m = re.search(r"Cell\s+Area\s*:\s*(%s)" % _FLOAT, text, re.I)
    if m:
        out["Cell_Area"] = _fmt(_to_float(m.group(1)))
    return out


def _parse_power_report(text: str, allow_bc: bool = False) -> Dict[str, str]:
    """Parse Synopsys DC/ICC2 power reports. Returned values are uW."""
    out: Dict[str, str] = {}
    current_scenario: Optional[str] = None
    for raw in text.splitlines():
        line = raw.strip()
        sm = re.match(r"Scenario\s*:\s*(\S+)", line)
        if sm:
            current_scenario = sm.group(1)
            continue
        tm = re.match(r"Total\s+(%s)\s+(\S+)\s+(%s)\s+(\S+)\s+(%s)\s+(\S+)\s+(%s)\s+(\S+)" % (_FLOAT, _FLOAT, _FLOAT, _FLOAT), line)
        if not tm:
            continue
        scenario = current_scenario or "__single__"
        if (not allow_bc) and scenario.endswith("_bc"):
            continue
        if scenario not in SCENARIOS and scenario != "__single__":
            continue
        vals = [
            _value_with_unit_to_uw(tm.group(1), tm.group(2)),
            _value_with_unit_to_uw(tm.group(3), tm.group(4)),
            _value_with_unit_to_uw(tm.group(5), tm.group(6)),
            _value_with_unit_to_uw(tm.group(7), tm.group(8)),
        ]
        labels = ["Internal_Power", "Switching_Power", "Leakage_Power", "Total_Power"]
        for label, val in zip(labels, vals):
            if val is not None:
                out[f"{label}_{scenario}"] = _fmt_power_uw(val)
    return out


def _parse_power_report_file(path: Path, allow_bc: bool = False) -> Dict[str, str]:
    text = _read(path)
    out = _parse_power_report(text, allow_bc=allow_bc)
    if "__single__" in " ".join(out.keys()):
        scenario = None
        for sc in SCENARIOS:
            if sc in path.name or sc in text:
                scenario = sc
                break
        if scenario:
            return {k.replace("__single__", scenario): v for k, v in out.items()}
    return out


def _parse_lvt_count(text: str) -> str:
    m = re.search(r"^\s*Low\s+vth\s+groups\s+\d+\s+\((%s)%%\)" % _FLOAT, text, re.I | re.M)
    return _fmt(_to_float(m.group(1))) if m else ""


def parse_dc_column(root: Path, mcmm: str, topo: str) -> Dict[str, str]:
    base = root / "dc" / mcmm / f"report-{topo}" / "compile-area"
    out = _parse_dc_qor(_read(base / "compile-area-report_qor.rpt"))
    for p in sorted(base.glob("compile-area-report_power-verbose-*.rpt")):
        out.update(_parse_power_report_file(p, allow_bc=True))
    out["LVt_Count"] = _parse_lvt_count(_read(base / "compile-area-report_threshold_voltage_group.rpt"))
    return _labelize(out)


def parse_icc2_column(root: Path, mcmm: str, topo: str, stage: str) -> Dict[str, str]:
    rel, prefix = ICC2_PPA_SOURCES[stage]
    base = root / rel.format(MCMM=mcmm, TOPO=topo)
    out = _parse_design_qor_summary(_read(base / f"{prefix}-report_qor-summary.rpt"))
    out.update(_parse_power_report_file(base / f"{prefix}-report_power.rpt", allow_bc=False))
    out["LVt_Count"] = _parse_lvt_count(_read(base / f"{prefix}-report_threshold_voltage_groups-datapath_cells_only.rpt"))
    return _labelize(out)


def parse_stage_column(root: Path, mcmm: str, topo: str, stage: str) -> Dict[str, str]:
    if stage == "DC_SYNTH":
        return parse_dc_column(root, mcmm, topo)
    if stage in ICC2_PPA_SOURCES:
        return parse_icc2_column(root, mcmm, topo, stage)
    return {}
