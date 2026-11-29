"""Unit tests that need no EDA tools or PDK files: run with `python3 -m pytest`."""
import json
from pathlib import Path

import pytest

from edaflow import design, parsers, ppa_table
from edaflow.orchestrator import FlowOrchestrator
from edaflow.sdf_patch import patch_iopath

CONFIGS = Path(__file__).resolve().parents[1] / "configs"


def _load(name, tmp_path):
    cfg = json.loads((CONFIGS / name).read_text())
    cfg["project_root"] = str(tmp_path)
    p = tmp_path / name
    p.write_text(json.dumps(cfg))
    return FlowOrchestrator(p, tmp_path / "db.sqlite")


@pytest.mark.parametrize("name", ["cisc.json", "orca.json"])
def test_example_configs_load(name, tmp_path):
    orch = _load(name, tmp_path)
    assert orch.stages()
    assert ppa_table.TOTAL_POWER_ROWS == [f"Total_Power_{s}[uW]" for s in orch.design.scenarios]


def test_cisc_thresholds_are_percent_of_clock_period(tmp_path):
    d = _load("cisc.json", tmp_path).design
    assert d.wns_threshold("ICC2_PLACEMENT") == pytest.approx(-0.014)
    assert d.wns_threshold("ICC2_CTS") == pytest.approx(-0.0014)
    assert d.wns_threshold("ICC2_ROUTING") == pytest.approx(-0.00014)
    assert d.report_var("ICC2_ROUTING") == "route_opt-3"


def test_orca_has_no_wns_limit_and_uses_route_opt_7(tmp_path):
    d = _load("orca.json", tmp_path).design
    assert d.wns_threshold("ICC2_ROUTING") is None
    assert ppa_table.ICC2_PPA_SOURCES["ICC2_ROUTING"][1] == "route_opt-7"
    # Power rows follow the parser's "<kind>_<scenario>" keys for every scenario.
    assert "Switching_Power_test_ff_125c[uW]" in ppa_table.PPA_ROWS


def test_policy_resolution():
    assert parsers.resolve_policy("PT_ROUTE_MAX") == "pt_route"
    assert parsers.resolve_policy("PT_ROUTE_func_ss_125c") is None
    assert parsers.resolve_policy("PT_ROUTE_func_ss_125c", "pt_route") == "pt_route"
    with pytest.raises(ValueError):
        parsers.resolve_policy("X", "no_such_policy")


QOR = """\
Design             (Setup)         {setup}       0.000000              0
Design             (Hold)          0.006041       0.000000              0
Cell Area (netlist):                        1704.543808
Nets with DRC Violations:        {drc}
"""


def _routing_status(tmp_path, setup, drc=0):
    stage_root = tmp_path / "icc2" / "6.Routing" / "route_opt-3"
    stage_root.mkdir(parents=True, exist_ok=True)
    (stage_root / "route_opt-3-report_qor-summary.rpt").write_text(QOR.format(setup=setup, drc=drc))
    issues, metrics = [], []
    var = design.current().report_var("ICC2_ROUTING")
    rpt = parsers._proc_report_qor_path(tmp_path / "icc2" / "icc2_shell-6.Routing.log", "ICC2_ROUTING", var)
    design_rows, _, ndrc = parsers._add_qor_metrics(metrics, "c", "ICC2_ROUTING", "ICC2", rpt, rpt.read_text())
    thr = design.current().wns_threshold("ICC2_ROUTING")
    bad = design_rows["setup"]["wns"] < thr or ndrc > design.current().max_drc_nets("ICC2_ROUTING", 1)
    return "FAIL" if bad else "PASS"


def test_routing_limit_boundaries(tmp_path):
    _load("cisc.json", tmp_path)
    assert _routing_status(tmp_path, "-0.000130") == "PASS"
    assert _routing_status(tmp_path, "-0.000150") == "FAIL"
    assert _routing_status(tmp_path, "0.000803", drc=2) == "FAIL"


SDF = """\
 (CELL
  (CELLTYPE "INVX1_RVT")
  (INSTANCE clk_gen1/U1)
  (DELAY
   (ABSOLUTE
   (IOPATH A Y (0.010:0.020:0.030) (0.011:0.021:0.031))
   )
  )
 )
"""


@pytest.mark.parametrize("slot,expected", [
    (0, "(0.0:0.020:0.030) (0.0:0.021:0.031)"),
    (1, "(0.010:0.0:0.030) (0.011:0.0:0.031)"),
    (2, "(0.010:0.020:0.0) (0.011:0.021:0.0)"),
])
def test_sdf_patch_zeroes_one_slot(slot, expected):
    out, n = patch_iopath(SDF, "clk_gen1/U1", "A", "Y", slot)
    assert n == 1 and expected in out
