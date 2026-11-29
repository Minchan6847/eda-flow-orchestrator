"""Design profile: every design-specific setting the flow needs, read from config.

The orchestrator engine (stage runner, log/report parsers, PPA table, GUI) is
design-independent.  Anything that differs between designs -- STA scenarios,
clock period, QoR pass/fail tolerances, which ICC2 report checkpoint to read,
an optional SDF fix-up -- lives in the `design` section of the flow config:

    "design": {
      "name": "CISC",
      "clock_period_ns": 1.4,
      "scenarios": ["func_0p78v", "func_0p85v", "func_1p05v"],
      "icc2_report_vars": {"ICC2_ROUTING": "route_opt-3", ...},
      "qor_policy": {"ICC2_ROUTING": {"wns_tolerance_pct": 0.01, "max_drc_nets": 1}, ...},
      "sdf_patch": {"enabled": true, ...}
    }

`configure(config)` is called once by FlowOrchestrator; the other modules read
the active profile through `current()`.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# Report checkpoint names written by the ICC2 Tcl scripts (proc_report "<var>").
DEFAULT_ICC2_REPORT_VARS: Dict[str, str] = {
    "ICC2_PLACEMENT": "post_place_opt",
    "ICC2_CTS": "from_final_opto",
    "ICC2_ROUTING": "route_opt",
    "ICC2_APPLY_PT_ECO": "post_PT_ECO",
    "ICC2_FILLER": "post_Filler_Insertion",
}

_SLOT_INDEX = {"min": 0, "typ": 1, "max": 2}


@dataclass
class SdfPatch:
    """Zero one min/typ/max slot of one IOPATH in the post-synthesis SDF.

    Used by the CISC flow: the clock inverter that derives N_CLK from CLK gets
    an un-balanced DC SDF delay before CTS, which breaks the half-cycle path in
    post-DC gate-level simulation.  Disabled by default.
    """
    enabled: bool = False
    after_stage: str = "DC_SYNTH"
    sdf_dir: str = "dc/{MCMM}/write/sdf"
    file_pattern: str = "{SCENARIO}.sdf"          # placeholders: {MCMM} {TOPO} {SCENARIO}
    instance: str = ""
    from_pin: str = "A"
    to_pin: str = "Y"
    zero_slot: Dict[str, str] = field(default_factory=dict)   # scenario -> min|typ|max

    def slot_index(self, scenario: str) -> int:
        return _SLOT_INDEX[self.zero_slot[scenario].lower()]


@dataclass
class DesignProfile:
    name: str = "design"
    title: str = ""
    clock_period_ns: Optional[float] = None
    scenarios: List[str] = field(default_factory=list)
    icc2_report_vars: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_ICC2_REPORT_VARS))
    qor_policy: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    extra_ignore_error_patterns: List[str] = field(default_factory=list)
    sdf_patch: SdfPatch = field(default_factory=SdfPatch)

    @property
    def window_title(self) -> str:
        return self.title or f"{self.name} RTL-to-GDSII Python Orchestrator"

    def report_var(self, stage: str) -> str:
        return self.icc2_report_vars.get(stage.upper(), DEFAULT_ICC2_REPORT_VARS.get(stage.upper(), ""))

    def wns_threshold(self, stage: str) -> Optional[float]:
        """Negative WNS limit for a stage, or None when the check is disabled.

        Tolerance is a percentage of the clock period, e.g. 1 % of 1.4 ns
        gives -0.014 ns.  A stage without `wns_tolerance_pct` (or with null)
        skips the WNS comparison; missing QoR rows are still reported.
        """
        pct = self.qor_policy.get(stage.upper(), {}).get("wns_tolerance_pct")
        if pct is None or self.clock_period_ns is None:
            return None
        return round(-abs(self.clock_period_ns) * float(pct) / 100.0, 12)

    def max_drc_nets(self, stage: str, default: int) -> int:
        return int(self.qor_policy.get(stage.upper(), {}).get("max_drc_nets", default))


_ACTIVE = DesignProfile()


def from_config(config: Dict[str, Any]) -> DesignProfile:
    d = dict(config.get("design", {}) or {})
    vars_ = dict(DEFAULT_ICC2_REPORT_VARS)
    vars_.update({k.upper(): v for k, v in (d.get("icc2_report_vars") or {}).items()})
    sdf = SdfPatch(**(d.get("sdf_patch") or {}))
    if sdf.enabled:
        missing = [s for s in sdf.zero_slot if s not in d.get("scenarios", [])]
        if missing:
            raise ValueError(f"sdf_patch.zero_slot has scenarios not in design.scenarios: {missing}")
        if not sdf.instance:
            raise ValueError("sdf_patch.enabled requires sdf_patch.instance")
    return DesignProfile(
        name=d.get("name", "design"),
        title=d.get("title", ""),
        clock_period_ns=d.get("clock_period_ns"),
        scenarios=list(d.get("scenarios", [])),
        icc2_report_vars=vars_,
        qor_policy={k.upper(): dict(v or {}) for k, v in (d.get("qor_policy") or {}).items()},
        extra_ignore_error_patterns=list(d.get("extra_ignore_error_patterns", [])),
        sdf_patch=sdf,
    )


def configure(config: Dict[str, Any]) -> DesignProfile:
    """Activate the design profile of `config` for every module."""
    global _ACTIVE
    _ACTIVE = from_config(config)
    from . import ppa_table, parsers   # late import: both modules read the profile
    ppa_table.configure(_ACTIVE)
    parsers.configure(_ACTIVE)
    return _ACTIVE


def current() -> DesignProfile:
    return _ACTIVE
