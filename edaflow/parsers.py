from __future__ import annotations
import re
from pathlib import Path
from typing import List, Tuple, Optional, Dict
from .models import Issue, Metric
from .design import current as _design

FLOAT_RE = r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"

# Generic signatures. Stage policies below decide which signatures are hard-fail.
ERROR_RE = re.compile(r"\b(Error|ERROR|Fatal|FATAL|Segmentation fault|Internal error|UVM_FATAL)\b|\*\*ERROR", re.I)
WARNING_RE = re.compile(r"\b(Warning|WARNING|UVM_WARNING)\b", re.I)
VIOLATION_RE = re.compile(r"\(VIOLATED\)|slack\s*\(VIOLATED\)|timing violation|X propagation|Verification FAILED|Verification failed", re.I)
SUCCESS_RE = re.compile(r"Verification SUCCEEDED|No violations|0 violations|Simulation complete|TEST PASS|Finish", re.I)

BENIGN_WARNING_CODES = {"CMD-029", "UITE-136", "SEL-004", "UITE-305", "PTE-003"}

# Errors that are known to be recoverable/irrelevant with the SAED32 training
# tech and DC->ICC2 hand-off.  Designs can add more via
# design.extra_ignore_error_patterns in the flow config.
IGNORE_ERROR_PATTERNS = [
    r"Error:\s+Can.?t use non-metal layer ['\"]?PO['\"]?\.\s+\(PSYN-883\)",
    r"\(PSYN-883\).*non-metal layer ['\"]?PO['\"]?",
    r"During the execution of write_icc2_files error messages were issued",
    r"please check .*write_icc2_files.*log files.*\(DCT-\d+\)",
    r"Resource file error",
    r"No error or warning message",
    r"Default error view",
]
IGNORE_ERROR_RE = [re.compile(p, re.I) for p in IGNORE_ERROR_PATTERNS]


def configure(profile) -> None:
    """Apply design-specific parser settings (extra ignore patterns)."""
    IGNORE_ERROR_RE[:] = [re.compile(p, re.I) for p in IGNORE_ERROR_PATTERNS + list(profile.extra_ignore_error_patterns)]


def _is_tcl_comment(line: str) -> bool:
    """Ignore Tcl/script comment lines everywhere, including '# Error:' lines."""
    return line.lstrip().startswith("#")


def _is_blank_or_comment(line: str) -> bool:
    return (not line.strip()) or _is_tcl_comment(line)


def _is_ignored_error_line(line: str) -> bool:
    s = line.strip()
    return any(p.search(s) for p in IGNORE_ERROR_RE)


def read_text(path: Path, max_mb: int = 80) -> str:
    if not path.exists():
        return ""
    if path.is_dir():
        chunks = []
        files = sorted(path.rglob("*.log"))
        budget = max_mb * 1024 * 1024
        used = 0
        for f in files:
            try:
                b = f.read_bytes()
            except Exception:
                continue
            if used + len(b) > budget:
                b = b[: max(0, budget - used)]
            chunks.append(f"\n===== FILE: {f} =====\n" + b.decode("utf-8", errors="ignore"))
            used += len(b)
            if used >= budget:
                break
        return "".join(chunks)
    return path.read_bytes()[: max_mb * 1024 * 1024].decode("utf-8", errors="ignore")


def _line_has_ndm032_direction_mismatch(lines: List[str], idx: int) -> bool:
    """Library Manager prints NDM-032 as a multi-line error.

    Example:
      Error: Direction 'inout' for port VSS on .../design
             does not match expected value 'in' from .../timing (NDM-032)
    The first line itself has no NDM-032 token, so parser must look ahead.
    """
    cur = lines[idx].strip()
    nxt = lines[idx + 1].strip() if idx + 1 < len(lines) else ""
    return bool(
        re.search(r"Error:\s+Direction ['\"](?:inout|in)['\"] for port", cur, re.I)
        and re.search(r"does not match expected value ['\"](?:in|inout)['\"].*\(NDM-032\)", nxt, re.I)
    )


def classify_log(text: str, tool: str, fail_on_violation: bool = True) -> Tuple[str, List[Issue]]:
    issues: List[Issue] = []
    lines = text.splitlines()
    tool_u = tool.upper().replace(" ", "_")
    is_icc2_lm_tool = tool_u in {"ICC2_LM", "ICC2_NDM"}

    skip_next = False
    for idx, raw in enumerate(lines):
        line_no = idx + 1
        if skip_next:
            skip_next = False
            continue
        if _is_blank_or_comment(raw):
            continue
        s = raw.strip()

        # Ignore benign zero summaries.
        if re.search(r"\b0\s+error\(s\)", s, re.I):
            continue
        if re.search(r"Violations?:\s*0+(?:\.0+)?\b", s, re.I):
            continue

        # ICC2 Library Manager NDM-032 direction mismatch is recoverable when
        # followed by LM-054/LM-037 messages. Treat the multi-line pair as benign.
        if is_icc2_lm_tool and _line_has_ndm032_direction_mismatch(lines, idx):
            skip_next = True
            continue
        if is_icc2_lm_tool and re.search(r"\b(NDM-032|LM-054|LM-037)\b", s, re.I):
            continue

        if _is_ignored_error_line(s):
            continue

        if ERROR_RE.search(s):
            issues.append(Issue("ERROR", "tool_error", line_no, s[:700]))
            continue
        if WARNING_RE.search(s):
            code = re.search(r"\(([A-Z]+-\d+)\)", s)
            sev = "INFO" if code and code.group(1) in BENIGN_WARNING_CODES else "WARN"
            issues.append(Issue(sev, "warning", line_no, s[:700]))
            continue
        if fail_on_violation and VIOLATION_RE.search(s):
            if re.search(r"Failing\s*\(not equivalent\)", s, re.I):
                nums = [int(x) for x in re.findall(r"\b\d+\b", s)]
                if nums and all(n == 0 for n in nums):
                    continue
            issues.append(Issue("ERROR", "violation", line_no, s[:700]))

    if tool.lower().startswith("formality") and "Verification SUCCEEDED" in text:
        issues = [x for x in issues if x.severity != "ERROR"]
        return "PASS", issues

    if tool_u in {"ICC2_LM", "ICC2_NDM"}:
        if any(x.severity == "ERROR" for x in issues):
            return "FAIL", issues
        if re.search(r"Workspace check succeeded|commit_workspace|END ICC2_NDM", text, re.I):
            return "PASS", issues

    if tool_u == "VCS":
        has_error = any(x.severity == "ERROR" for x in issues)
        completed = bool(re.search(r"\$finish\s+(?:called|at)", text, re.I)) and "V C S   S i m u l a t i o n   R e p o r t" in text
        if has_error:
            return "FAIL", issues
        if completed:
            return "PASS", issues
        return "UNKNOWN", issues

    if "Verification SUCCEEDED" in text and not any(x.severity == "ERROR" for x in issues):
        return "PASS", issues
    if any(x.severity == "ERROR" for x in issues):
        return "FAIL", issues
    # Warnings remain visible in the Issues tab and warning counter, but a
    # warning-only transcript is still a completed PASS.
    return "PASS" if (SUCCESS_RE.search(text) or text.strip()) else "UNKNOWN", issues


def _add(metrics: List[Metric], cycle: str, stage: str, tool: str, name: str, value, unit: str = "", source: str = "", corner: str = "", text: str = ""):
    try:
        v = float(value) if value is not None else None
    except Exception:
        v = None
    metrics.append(Metric(cycle, stage, tool, name, v, unit, corner, source, text))


def parse_metrics(text: str, cycle_id: str, stage: str, tool: str, source: str) -> List[Metric]:
    """Fast line-based generic metric extraction.

    Detailed timing/DRC metrics for ICC2 PNR stages are extracted from the
    stage-specific QoR reports below. This generic parser intentionally avoids
    expensive multi-line regexes over multi-MB ICC2 logs.
    """
    m: List[Metric] = []
    line_patterns = [
        ("wns", rf"(?:Critical Path Slack|Worst Negative Slack|\bWNS\b)\s*[:=]?\s*({FLOAT_RE})", "ns"),
        ("tns", rf"(?:Total Negative Slack|\bTNS\b)\s*[:=]?\s*({FLOAT_RE})", "ns"),
        ("num_violating_paths", r"(?:No\. of Violating Paths|Number of Violating Paths)\s*[:=]?\s*(\d+)", ""),
        ("total_cell_area", rf"(?:Total cell area|Design Area|Cell Area)\s*[:=]?\s*({FLOAT_RE})", "um^2"),
        ("num_floating_std_cells", r"Number of floating std cells:\s*(\d+)", ""),
        ("utilization", rf"(?:Utilization Ratio|utilization ratio|Core Utilization)\s*[:=]?\s*({FLOAT_RE})", "%"),
        ("lvt_percent", rf"(?:LVT|Low Vt|low_vt).*?({FLOAT_RE})\s*%", "%"),
    ]
    for raw in text.splitlines():
        if _is_blank_or_comment(raw):
            continue
        s = raw.strip()
        for name, pat, unit in line_patterns:
            mo = re.search(pat, s, re.I)
            if mo:
                _add(m, cycle_id, stage, tool, name, mo.group(1), unit, source)
        if re.search(r"Total\s+(?:Dynamic|Power)|Cell Internal Power|Net Switching Power|Leakage Power", s, re.I):
            nums = re.findall(FLOAT_RE, s)
            if nums:
                _add(m, cycle_id, stage, tool, "power_value", nums[-1], "", source, text=s[:200])
    return m


def _icc2_stage_dir_name(stage: str) -> str:
    return {
        "ICC2_DESIGN_LIBRARY": "2.Design_Library",
        "ICC2_FLOORPLAN": "3.Floorplan",
        "ICC2_PLACEMENT": "4.Placement",
        "ICC2_CTS": "5.CTS",
        "ICC2_ROUTING": "6.Routing",
        "ICC2_APPLY_PT_ECO": "7.PT_ECO",
        "ICC2_FILLER": "8.Filler",
    }.get(stage.upper(), "")


def _icc2_stage_root(log_path: Path, stage: str) -> Path:
    """Return $MCMM_on_off/$TOPO_WLM/$STAGE from the stage log path.

    This follows scripts/icc2_procs.tcl:
      set PATH_REPORTS $MCMM_on_off/$TOPO_WLM/$STAGE/$var
      $PATH_REPORTS/$var-report_qor-summary.rpt

    The orchestrator log column points to:
      icc2/$MCMM/$TOPO/icc2_shell-<stage>.log
    so the stage report root is the log parent plus the Tcl STAGE name.
    """
    log_path = Path(log_path)
    base = log_path if log_path.is_dir() else log_path.parent
    stage_dir = _icc2_stage_dir_name(stage)
    return base / stage_dir if stage_dir else base


def _proc_report_file(log_path: Path, stage: str, var: str, suffix: str = "report_qor-summary.rpt") -> Path:
    """Build a report path exactly as proc_report writes it.

    proc_report "route_opt-3" writes:
      $MCMM/$TOPO/6.Routing/route_opt-3/route_opt-3-report_qor-summary.rpt
    (the checkpoint name per stage comes from design.icc2_report_vars)
    """
    return _icc2_stage_root(log_path, stage) / var / f"{var}-{suffix}"


def _proc_report_qor_path(log_path: Path, stage: str, var: str) -> Optional[Path]:
    p = _proc_report_file(log_path, stage, var, "report_qor-summary.rpt")
    if p.exists():
        return p
    # Small fallback for imported one-folder test bundles only. Production flow
    # should hit the exact proc_report path above.
    same_dir = (Path(log_path) if Path(log_path).is_dir() else Path(log_path).parent) / f"{var}-report_qor-summary.rpt"
    if same_dir.exists():
        return same_dir
    return None


def _icc2_check_design_log_paths(log_path: Path, stage: str) -> List[Path]:
    root = _icc2_stage_root(log_path, stage)
    su = stage.upper()
    if su == "ICC2_PLACEMENT":
        return [
            root / "check_design-pre_placement_stage.log",
            root / "check_design-physical_constraints.log",
        ]
    if su == "ICC2_CTS":
        return [root / "check_design-pre_clock_tree_stage.log"]
    if su == "ICC2_ROUTING":
        return [root / "check_design-pre_route_stage.log"]
    return []


def _parse_qor_summary_timing(text: str):
    rows = []
    design: Dict[str, Dict] = {}
    row_re = re.compile(r"^\s*(\S+)\s+\((Setup|Hold)\)\s+(%s)\s+(%s)\s+(\d+)\s*$" % (FLOAT_RE, FLOAT_RE), re.I)
    for raw in text.splitlines():
        if _is_blank_or_comment(raw):
            continue
        mo = row_re.match(raw)
        if not mo:
            continue
        ctx, typ, wns, tns, nve = mo.groups()
        rec = {"context": ctx, "type": typ.lower(), "wns": float(wns), "tns": float(tns), "nve": int(nve)}
        rows.append(rec)
        if ctx.lower() == "design":
            design[rec["type"]] = rec
    return design, rows


def _parse_nets_with_drc_violations(text: str) -> Optional[int]:
    for raw in text.splitlines():
        if _is_blank_or_comment(raw):
            continue
        mo = re.search(r"Nets with DRC Violations:\s*(\d+)", raw, re.I)
        if mo:
            return int(mo.group(1))
    return None


def _add_qor_metrics(metrics: List[Metric], cycle_id: str, stage: str, tool: str, rpt: Path, rpt_text: str):
    design, rows = _parse_qor_summary_timing(rpt_text)
    for rec in rows:
        _add(metrics, cycle_id, stage, tool, f"{rec['type']}_wns", rec["wns"], "ns", str(rpt), corner=rec["context"])
        _add(metrics, cycle_id, stage, tool, f"{rec['type']}_tns", rec["tns"], "ns", str(rpt), corner=rec["context"])
        _add(metrics, cycle_id, stage, tool, f"{rec['type']}_nve", rec["nve"], "", str(rpt), corner=rec["context"])
    ndrc = _parse_nets_with_drc_violations(rpt_text)
    if ndrc is not None:
        _add(metrics, cycle_id, stage, tool, "nets_with_drc_violations", ndrc, "", str(rpt))
    # Common PPA extras.
    for raw in rpt_text.splitlines():
        if _is_blank_or_comment(raw):
            continue
        mo = re.search(r"Cell Area \(netlist\):\s*(%s)" % FLOAT_RE, raw, re.I)
        if mo:
            _add(metrics, cycle_id, stage, tool, "total_cell_area", mo.group(1), "um^2", str(rpt))
    return design, rows, ndrc


def _demote_violated_errors(issues: List[Issue]) -> List[Issue]:
    out: List[Issue] = []
    for x in issues:
        if x.severity == "ERROR" and VIOLATION_RE.search(x.text):
            out.append(Issue("WARN", x.kind, x.line_no, x.text))
        else:
            out.append(x)
    return out


def _hard_errors(issues: List[Issue]) -> List[Issue]:
    return [x for x in issues if x.severity == "ERROR"]


def _ems_error_count(text: str) -> Optional[int]:
    found = False
    total = 0
    for raw in text.splitlines():
        if _is_blank_or_comment(raw):
            continue
        # ICC2 style: Total 3 EMS messages : 0 errors, ...
        for mo in re.finditer(r"Total\s+\d+\s+(?:non-EMS|EMS)\s+messages\s*:\s*(\d+)\s+errors?", raw, re.I):
            found = True
            total += int(mo.group(1))
        # Alternate compact style: EMS messages : 0 errors, non-EMS messages : 0 errors
        for mo in re.finditer(r"(?:non-EMS|EMS)\s+messages\s*:\s*(\d+)\s+errors?", raw, re.I):
            found = True
            total += int(mo.group(1))
    return total if found else None


def _append_required_ems_policy_from_files(log_path: Path, text: str, issues: List[Issue], stage: str) -> List[Issue]:
    """Check check_design -log_file outputs written by each ICC2 PNR stage.

    Tcl source defines these files with $PATH_STAGE/check_design-*.log.  We use
    those deterministic paths instead of scraping random text from the main ICC2
    transcript.  If a required check_design log is absent, treat it as FAIL:
    the stage may have skipped the intended pre-check.
    """
    paths = _icc2_check_design_log_paths(log_path, stage)
    if not paths:
        return issues
    for p in paths:
        if not p.exists():
            issues.append(Issue("ERROR", "icc2_check_design_log_missing", 0, f"{stage}: required check_design log not found: {p}"))
            continue
        t = read_text(p)
        cnt = _ems_error_count(t)
        if cnt is None:
            issues.append(Issue("ERROR", "icc2_check_design_ems_missing", 0, f"{stage}: EMS/non-EMS summary not found in {p}"))
        elif cnt > 0:
            issues.append(Issue("ERROR", "icc2_check_design_ems", 0, f"{stage}: {p} reports {cnt} EMS/non-EMS error(s)."))
    return issues


def _stage_common_pnr_issues(log_path: Path, text: str, issues: List[Issue], stage: str, require_ems: bool = True) -> List[Issue]:
    # Intermediate timing/DRC VIOLATED lines in ICC2 logs are WARN; final QoR
    # report controls PASS/FAIL.
    soft = _demote_violated_errors(issues)
    if require_ems:
        soft = _append_required_ems_policy_from_files(log_path, text, soft, stage)
    return soft




# -----------------------------------------------------------------------------
# Formality equivalence policy
# -----------------------------------------------------------------------------

def _formality_policy(stage: str, issues: List[Issue], text: str) -> Tuple[str, List[Issue]]:
    """Apply one consistent Formality PASS/FAIL rule to every FM stage.

    PASS:
      - The transcript contains `Verification SUCCEEDED`; or
      - the final `Failing (not equivalent)` summary exists and all counts are 0.

    FAIL:
      - `Verification FAILED` appears; or
      - `Failing (not equivalent)` has any non-zero count; or
      - a real tool ERROR remains after benign/warning demotion.

    WARN/INFO lines remain in Issues, but do not make Formality fail.
    """
    soft = list(issues)

    # Keep zero failing summaries from being treated as failure.  The generic
    # classifier already tries to do this, but keep the Formality rule explicit
    # here so all FM stages share exactly the same behavior.
    failing_rows = []
    for raw in text.splitlines():
        if _is_blank_or_comment(raw):
            continue
        if re.search(r"Failing\s*\(not equivalent\)", raw, re.I):
            nums = [int(x) for x in re.findall(r"\b\d+\b", raw)]
            failing_rows.append((raw.strip(), nums))

    if re.search(r"Verification\s+FAILED", text, re.I):
        # Replace generic "violation" noise with a single explicit FM issue.
        soft = [x for x in soft if not (x.severity == "ERROR" and re.search(r"Verification\s+FAILED", x.text, re.I))]
        soft.append(Issue("ERROR", "formality_verification_failed", 0, f"{stage}: Verification FAILED"))
        return "FAIL", _errors_first(soft)

    for row, nums in failing_rows:
        if nums and any(n != 0 for n in nums):
            soft.append(Issue("ERROR", "formality_not_equivalent", 0, f"{stage}: non-zero failing point summary: {row[:700]}"))
            return "FAIL", _errors_first(soft)

    # Verification SUCCEEDED is the primary sign-off marker.
    if re.search(r"Verification\s+SUCCEEDED", text, re.I):
        soft = [x for x in soft if not (x.severity == "ERROR" and re.search(r"not equivalent|Verification", x.text, re.I))]
        return ("FAIL" if _hard_errors(soft) else "PASS"), _errors_first(soft)

    # If a clean zero failing summary exists without the SUCCEEDED banner, treat
    # it as PASS unless some true tool error is present.
    if failing_rows and all(nums and all(n == 0 for n in nums) for _, nums in failing_rows):
        return ("FAIL" if _hard_errors(soft) else "PASS"), _errors_first(soft)

    return ("FAIL" if _hard_errors(soft) else "UNKNOWN"), _errors_first(soft)

def _errors_first(issues: List[Issue]) -> List[Issue]:
    order = {"ERROR": 0, "WARN": 1, "INFO": 2}
    return sorted(issues, key=lambda x: (order.get(x.severity, 9), x.line_no))


def _policy_from_report_missing(report_name: str, stage: str) -> Tuple[str, Issue]:
    return "FAIL", Issue("ERROR", "report_missing", 0, f"{stage}: required QoR report '{report_name}' not found; cannot determine PASS/FAIL.")


# -----------------------------------------------------------------------------
# ICC2 physical/check report policy helpers
# -----------------------------------------------------------------------------

def _report_fail(issues: List[Issue], kind: str, rpt: Path, msg: str):
    issues.append(Issue("ERROR", kind, 0, f"{rpt}: {msg}"))


def _read_required_report(issues: List[Issue], kind: str, rpt: Path) -> str:
    if not rpt.exists():
        _report_fail(issues, kind, rpt, "required report not found")
        return ""
    return read_text(rpt)


def _parse_power_nets_from_pg_connectivity(text: str) -> List[str]:
    nets = []
    for m in re.finditer(r"Verify\s+net\s+(\S+)\s+connectivity", text, re.I):
        n = m.group(1).strip("{}[]()")
        if n and n not in nets:
            nets.append(n)
    return nets


def _looks_like_power_net(net: str, known_power_nets: Optional[List[str]] = None) -> bool:
    n = net.strip().strip("{}[](),;")
    if known_power_nets and n in known_power_nets:
        return True
    return bool(re.match(r"^(VDD|VSS|VCC|GND|VPWR|VGND|AVDD|AVSS|DVDD|DVSS|VDDL|VDDH|VSSA|VDDA)", n, re.I))


def _check_mv_design_report(rpt: Path, issues: List[Issue]) -> bool:
    text = _read_required_report(issues, "check_mv_design_missing", rpt)
    if not text:
        return False
    m = re.search(r"Total\s+(\d+)\s+error\(s\)\s+and\s+(\d+)\s+warning\(s\)", text, re.I)
    if not m:
        _report_fail(issues, "check_mv_design_parse", rpt, "summary 'Total N error(s) and N warning(s)' not found")
        return False
    e, w = int(m.group(1)), int(m.group(2))
    if e != 0 or w != 0:
        _report_fail(issues, "check_mv_design", rpt, f"Total {e} error(s) and {w} warning(s); expected 0/0")
        return False
    return True


def _check_pin_placement_report(rpt: Path, issues: List[Issue]) -> bool:
    text = _read_required_report(issues, "check_pin_placement_missing", rpt)
    if not text:
        return False
    m = re.search(r"Total\s+Violations\s*(?:[:=]|\|)?\s*(\d+)", text, re.I)
    if not m:
        _report_fail(issues, "check_pin_placement_parse", rpt, "Summary Total Violations not found")
        return False
    if int(m.group(1)) != 0:
        _report_fail(issues, "check_pin_placement", rpt, f"Total Violations = {m.group(1)}; expected 0")
        return False
    return True


def _check_pg_drc_report(rpt: Path, issues: List[Issue]) -> bool:
    text = _read_required_report(issues, "check_pg_drc_missing", rpt)
    if not text:
        return False
    if re.search(r"No\s+errors\s+found\.", text, re.I):
        return True
    _report_fail(issues, "check_pg_drc", rpt, "'No errors found.' not found")
    return False


def _check_pg_missing_vias_report(rpt: Path, issues: List[Issue]) -> bool:
    text = _read_required_report(issues, "check_pg_missing_vias_missing", rpt)
    if not text:
        return False
    found = False
    bad = []
    for m in re.finditer(r"Number\s+of\s+missing\s+vias\s*[:=]?\s*(\d+)", text, re.I):
        found = True
        if int(m.group(1)) != 0:
            bad.append(m.group(0))
    if not found:
        for raw in text.splitlines():
            if _is_blank_or_comment(raw):
                continue
            if not re.search(r"\b(VDD|VSS|VCC|GND|VPWR|VGND|VDDL|VDDH)\b", raw, re.I):
                continue
            nums = re.findall(r"\b\d+\b", raw)
            if nums:
                found = True
                if int(nums[-1]) != 0:
                    bad.append(raw.strip())
    if bad:
        for b in bad[:10]:
            _report_fail(issues, "check_pg_missing_vias", rpt, f"missing via count is non-zero: {b}")
        return False
    if not found:
        _report_fail(issues, "check_pg_missing_vias_parse", rpt, "missing-via counts not found")
        return False
    return True


def _check_pg_connectivity_report(rpt: Path, issues: List[Issue], allow_floating_terminals: int = 1) -> Tuple[bool, List[str]]:
    text = _read_required_report(issues, "check_pg_connectivity_missing", rpt)
    if not text:
        return False, []
    power_nets = _parse_power_nets_from_pg_connectivity(text)
    if not power_nets:
        _report_fail(issues, "check_pg_connectivity_parse", rpt, "no 'Verify net <power> connectivity' block found")
        return False, []
    ok = True
    current_net = None
    for raw in text.splitlines():
        if _is_blank_or_comment(raw):
            continue
        # check_pg_connectivity prints setup counters such as "Number of VDD Wires"
        # before each Verify block.  Those are inventory counts, not failures.
        # Only counters inside "Verify net <power> connectivity" blocks and
        # whose label begins with "floating" are pass/fail relevant here.
        if re.match(r"\*{5,}", raw.strip()):
            current_net = None
            continue
        vm = re.search(r"Verify\s+net\s+(\S+)\s+connectivity", raw, re.I)
        if vm:
            current_net = vm.group(1).strip("{}[]()")
            continue
        if current_net is None:
            continue
        m = re.search(r"Number\s+of\s+([^:]+):\s*(-?\d+)", raw, re.I)
        if not m:
            continue
        label = m.group(1).strip().lower()
        if not label.startswith("floating"):
            continue
        val = int(m.group(2))
        if "floating terminals" in label:
            if val > allow_floating_terminals:
                _report_fail(issues, "check_pg_connectivity", rpt, f"{current_net}: Number of floating terminals = {val}; allowed <= {allow_floating_terminals}")
                ok = False
        elif val != 0:
            _report_fail(issues, "check_pg_connectivity", rpt, f"{current_net}: Number of {m.group(1).strip()} = {val}; expected 0")
            ok = False
    return ok, power_nets


def _check_lvs_report(rpt: Path, issues: List[Issue], known_power_nets: Optional[List[str]] = None) -> bool:
    text = _read_required_report(issues, "check_lvs_missing", rpt)
    if not text:
        return False
    ok = True
    m_short = re.search(r"Total\s+number\s+of\s+short\s+violations\s+is\s+(\d+)", text, re.I)
    m_open = re.search(r"Total\s+number\s+of\s+open\s+locations\s+is\s+(\d+)\s*\((\d+)\s+open\s+nets?\)", text, re.I)
    m_float = re.search(r"Total\s+number\s+of\s+floating\s+route\s+violations\s+is\s+(\d+)", text, re.I)
    if not m_short:
        _report_fail(issues, "check_lvs_parse", rpt, "short violation summary not found"); ok = False
    elif int(m_short.group(1)) != 0:
        _report_fail(issues, "check_lvs", rpt, f"short violations = {m_short.group(1)}; expected 0"); ok = False
    if not m_float:
        _report_fail(issues, "check_lvs_parse", rpt, "floating route violation summary not found"); ok = False
    elif int(m_float.group(1)) != 0:
        _report_fail(issues, "check_lvs", rpt, f"floating route violations = {m_float.group(1)}; expected 0"); ok = False
    if not m_open:
        m_open0 = re.search(r"Total\s+number\s+of\s+open\s+locations\s+is\s+(\d+)", text, re.I)
        if not m_open0:
            _report_fail(issues, "check_lvs_parse", rpt, "open location summary not found"); ok = False
        elif int(m_open0.group(1)) != 0:
            _report_fail(issues, "check_lvs", rpt, f"open locations = {m_open0.group(1)} but open-net details not found"); ok = False
    else:
        open_locations = int(m_open.group(1)); open_nets_count = int(m_open.group(2))
        if open_locations != 0 or open_nets_count != 0:
            m_nets = re.search(r"Open\s+nets\s+are\s+(.+)", text, re.I)
            nets = []
            if m_nets:
                nets = [n.strip().strip(",.;{}[]()") for n in re.split(r"\s+|,", m_nets.group(1).strip()) if n.strip()]
            if not nets:
                _report_fail(issues, "check_lvs", rpt, f"open locations/nets = {open_locations}/{open_nets_count}, but 'Open nets are ...' not found"); ok = False
            elif len(nets) != open_nets_count:
                _report_fail(issues, "check_lvs", rpt, f"open-net count mismatch: summary={open_nets_count}, listed={len(nets)} ({' '.join(nets)})"); ok = False
            elif not all(_looks_like_power_net(n, known_power_nets) for n in nets):
                _report_fail(issues, "check_lvs", rpt, f"open nets are not all power nets: {' '.join(nets)}"); ok = False
            elif known_power_nets and len(nets) != len(known_power_nets):
                _report_fail(issues, "check_lvs", rpt, f"open power-net count {len(nets)} != known power-net count {len(known_power_nets)} ({' '.join(known_power_nets)})"); ok = False
    return ok


def _check_legality_report(rpt: Path, issues: List[Issue]) -> bool:
    text = _read_required_report(issues, "check_legality_missing", rpt)
    if not text:
        return False
    ok = True
    if not re.search(r"TOTAL\s+0\s+Violations\.", text, re.I):
        _report_fail(issues, "check_legality", rpt, "'TOTAL 0 Violations.' not found"); ok = False
    if not re.search(r"check_legality\s+for\s+block\s+design\s+\S+\s+succeeded!", text, re.I):
        _report_fail(issues, "check_legality", rpt, "'check_legality for block design ... succeeded!' not found"); ok = False
    if not re.search(r"check_legality\s+succeeded\.", text, re.I):
        _report_fail(issues, "check_legality", rpt, "'check_legality succeeded.' not found"); ok = False
    return ok


def _check_routes_report(rpt: Path, issues: List[Issue]) -> bool:
    text = _read_required_report(issues, "check_routes_missing", rpt)
    if not text:
        return False
    ok = True
    m_rate = re.search(r"optimized\s+via\s+conversion\s+rate\s+based\s+on\s+total\s+routed\s+via\s+count[^\n]*?(%s)\s*%%" % FLOAT_RE, text, re.I)
    if not m_rate:
        m_rate = re.search(r"optimized\s+via\s+conversion\s+rate\s+based\s+on\s+total\s+routed\s+via\s+count[^\n]*?(%s)" % FLOAT_RE, text, re.I)
    if not m_rate:
        _report_fail(issues, "check_routes_parse", rpt, "optimized via conversion rate not found"); ok = False
    elif float(m_rate.group(1)) < 95.0:
        _report_fail(issues, "check_routes", rpt, f"optimized via conversion rate {float(m_rate.group(1)):.3f}% < 95%"); ok = False
    checks = [
        (r"of\s+which\s+0\s+are\s+not\s+extracted", "not-extracted route count is not zero or summary missing"),
        (r"Total\s+number\s+of\s+open\s+nets\s*=\s*0\s*,\s*of\s+which\s+0\s+are\s+frozen", "open nets/frozen open nets not zero"),
        (r"Total\s+number\s+of\s+DRCs\s*=\s*0", "Total number of DRCs is not 0"),
        # SAED training tech often has no antenna rules.  Treat either an
        # explicit 0 or the tool's "no antenna rules defined" summary as clean.
        (r"Total\s+number\s+of\s+antenna\s+violations\s*=\s*(?:0|no\s+antenna\s+rules\s+defined)", "antenna violations not 0 or no-antenna-rules summary missing"),
    ]
    for pat, msg in checks:
        if not re.search(pat, text, re.I):
            _report_fail(issues, "check_routes", rpt, msg); ok = False
    excl_patterns = [
        r"Total\s+number\s+of\s+excluded\s+ports\s*=\s*0\s+ports\s+of\s+0\s+unplaced\s+cells\s+connected\s+to\s+0\s+nets",
        r"0\s+ports\s+without\s+pins\s+of\s+0\s+cells\s+connected\s+to\s+0\s+nets",
        r"0\s+ports\s+of\s+0\s+cover\s+cells\s+connected\s+to\s+0\s+non-pg\s+nets",
    ]
    for pat in excl_patterns:
        if not re.search(pat, text, re.I):
            _report_fail(issues, "check_routes", rpt, "excluded-port summary is missing or non-zero"); ok = False; break
    for label in ["tie to rail violations", "tie to rail directly violations"]:
        m = re.search(r"Total\s+number\s+of\s+%s\s*=\s*(not\s+checked|\d+)" % re.escape(label), text, re.I)
        if not m:
            _report_fail(issues, "check_routes", rpt, f"{label} summary missing"); ok = False
        elif not re.search(r"not\s+checked", m.group(1), re.I) and int(m.group(1)) != 0:
            _report_fail(issues, "check_routes", rpt, f"{label} = {m.group(1)}; expected 0 or not checked"); ok = False
    return ok


def _post_route_check_base(log_path: Path, stage: str) -> Tuple[Path, str]:
    su = stage.upper()
    if su not in {"ICC2_ROUTING", "ICC2_APPLY_PT_ECO", "ICC2_FILLER"}:
        raise ValueError(stage)
    var = _design().report_var(su)
    return _icc2_stage_root(log_path, stage) / var, var


def _apply_post_route_physical_checks(log_path: Path, stage: str, issues: List[Issue]) -> List[str]:
    base, prefix = _post_route_check_base(log_path, stage)
    pg_report = base / f"{prefix}-check_pg_connectivity.rpt"
    known_power_nets = _parse_power_nets_from_pg_connectivity(read_text(pg_report) if pg_report.exists() else "")
    _check_routes_report(base / f"{prefix}-check_routes.rpt", issues)
    _check_pg_missing_vias_report(base / f"{prefix}-check_pg_missing_vias.rpt", issues)
    _check_pg_drc_report(base / f"{prefix}-check_pg_drc.rpt", issues)
    _ok_pg, nets = _check_pg_connectivity_report(pg_report, issues)
    if nets: known_power_nets = nets
    _check_lvs_report(base / f"{prefix}-check_lvs.rpt", issues, known_power_nets)
    _check_legality_report(base / f"{prefix}-check_legality.rpt", issues)
    _check_mv_design_report(base / f"{prefix}-check_mv_design.rpt", issues)
    return known_power_nets


def _icc2_design_library_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    soft = _demote_violated_errors(issues)
    # The same MV-design helper is reused by Design Library, Placement, CTS,
    # Routing, Apply-PT-ECO, and Filler. The criterion is identical everywhere:
    # Summary must report Total 0 error(s) and 0 warning(s).
    _check_mv_design_report(_icc2_stage_root(log_path, stage) / "check_mv_design.rpt", soft)
    return ("FAIL" if _hard_errors(soft) else "PASS"), soft, metrics


def _apply_floorplan_pns_checks(root: Path, issues: List[Issue]) -> None:
    """Apply Floorplan/PNS PG checks with the same helpers used post-route.

    Floorplan report filenames differ from Routing / Apply-PT-ECO / Filler,
    but the semantics are shared:
      * PG connectivity: floating failure counters must be 0; one floating
        terminal is tolerated for top-level PG terminals.
      * PG DRC: the report must say `No errors found.`
      * PG missing vias: every reported missing-via count must be 0.

    Keeping the low-level checks in `_check_pg_*_report` avoids policy drift
    across ICC2_FLOORPLAN, ICC2_ROUTING, ICC2_APPLY_PT_ECO, and ICC2_FILLER.
    """
    _check_pg_connectivity_report(root / "b.PNS-check_pg_connectivity-check_std_cell_pins+none.rpt", issues)
    _check_pg_drc_report(root / "b.PNS-check_pg_drc-ignore_std_cells.rpt", issues)
    _check_pg_missing_vias_report(root / "b.PNS-check_pg_missing_vias.rpt", issues)


def _icc2_floorplan_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    soft = _demote_violated_errors(issues)
    root = _icc2_stage_root(log_path, stage)
    _check_pin_placement_report(root / "a.Port_Placement-check_pin_placement.rpt", soft)
    _apply_floorplan_pns_checks(root, soft)
    return ("FAIL" if _hard_errors(soft) else "PASS"), soft, metrics


def _icc2_placement_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    soft = _stage_common_pnr_issues(log_path, text, issues, stage, require_ems=True)
    var = _design().report_var("ICC2_PLACEMENT")
    _check_mv_design_report(_icc2_stage_root(log_path, stage) / var / f"{var}-check_mv_design.rpt", soft)
    # Keep actual hard tool errors hard. Only VIOLATED was demoted.
    hard = _hard_errors(soft)
    if hard:
        return "FAIL", soft, metrics

    report_name = f"{var}-report_qor-summary.rpt"
    rpt = _proc_report_qor_path(log_path, stage, var)
    if not rpt:
        status, issue = _policy_from_report_missing(report_name, stage)
        soft.append(issue)
        return status, soft, metrics

    rpt_text = read_text(rpt)
    design, _, ndrc = _add_qor_metrics(metrics, cycle_id, stage, tool, rpt, rpt_text)
    if ndrc is not None and ndrc > 0:
        soft.append(Issue("WARN", "placement_drc", 0, f"{stage}: Nets with DRC Violations = {ndrc} in {rpt}; accepted at placement stage."))

    setup = design.get("setup")
    threshold = _design().wns_threshold("ICC2_PLACEMENT")   # e.g. 1 % of the clock period
    if setup is None:
        soft.append(Issue("ERROR", "placement_qor_parse", 0, f"{stage}: Design Setup row not found in {rpt}"))
        return "FAIL", soft, metrics
    if threshold is not None and setup["wns"] < threshold:
        soft.append(Issue("ERROR", "placement_setup_wns", 0, f"{stage}: Design Setup WNS {setup['wns']:.6f} ns < {threshold:.6f} ns in {rpt}"))
        return "FAIL", soft, metrics
    return "PASS", soft, metrics


def _icc2_cts_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    soft = _stage_common_pnr_issues(log_path, text, issues, stage, require_ems=True)
    var = _design().report_var("ICC2_CTS")
    _check_mv_design_report(_icc2_stage_root(log_path, stage) / var / f"{var}-check_mv_design.rpt", soft)
    hard = _hard_errors(soft)
    if hard:
        return "FAIL", soft, metrics

    report_name = f"{var}-report_qor-summary.rpt"
    rpt = _proc_report_qor_path(log_path, stage, var)
    if not rpt:
        status, issue = _policy_from_report_missing(report_name, stage)
        soft.append(issue)
        return status, soft, metrics

    rpt_text = read_text(rpt)
    design, _, ndrc = _add_qor_metrics(metrics, cycle_id, stage, tool, rpt, rpt_text)
    if ndrc is not None and ndrc > 0:
        soft.append(Issue("WARN", "cts_drc", 0, f"{stage}: Nets with DRC Violations = {ndrc} in {rpt}; accepted at CTS stage."))

    threshold = _design().wns_threshold("ICC2_CTS")   # e.g. 0.1 % of the clock period
    bad = []
    for typ in ("setup", "hold"):
        row = design.get(typ)
        if row is None:
            bad.append(f"Design {typ.title()} row missing")
        elif threshold is not None and row["wns"] < threshold:
            bad.append(f"Design {typ.title()} WNS {row['wns']:.6f} ns < {threshold:.6f} ns")
    if bad:
        soft.append(Issue("ERROR", "cts_qor_policy", 0, f"{stage}: " + "; ".join(bad) + f" in {rpt}"))
        return "FAIL", soft, metrics
    return "PASS", soft, metrics


def _icc2_routing_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    soft = _stage_common_pnr_issues(log_path, text, issues, stage, require_ems=True)
    _apply_post_route_physical_checks(log_path, stage, soft)
    hard = _hard_errors(soft)
    if hard:
        return "FAIL", soft, metrics

    var = _design().report_var("ICC2_ROUTING")
    report_name = f"{var}-report_qor-summary.rpt"
    rpt = _proc_report_qor_path(log_path, stage, var)
    if not rpt:
        status, issue = _policy_from_report_missing(report_name, stage)
        soft.append(issue)
        return status, soft, metrics

    rpt_text = read_text(rpt)
    design, _, ndrc = _add_qor_metrics(metrics, cycle_id, stage, tool, rpt, rpt_text)
    threshold = _design().wns_threshold("ICC2_ROUTING")   # e.g. 0.01 % of the clock period
    max_drc = _design().max_drc_nets("ICC2_ROUTING", default=1)
    bad = []
    for typ in ("setup", "hold"):
        row = design.get(typ)
        if row is None:
            bad.append(f"Design {typ.title()} row missing")
        elif threshold is not None and row["wns"] < threshold:
            bad.append(f"Design {typ.title()} WNS {row['wns']:.6f} ns < {threshold:.6f} ns")
    if ndrc is None:
        bad.append("Nets with DRC Violations missing")
    elif ndrc > max_drc:
        bad.append(f"Nets with DRC Violations {ndrc} > {max_drc}")
    if bad:
        soft.append(Issue("ERROR", "routing_qor_policy", 0, f"{stage}: " + "; ".join(bad) + f" in {rpt}"))
        return "FAIL", soft, metrics
    return "PASS", soft, metrics




def _require_clean_design_qor(log_path: Path, cycle_id: str, stage: str, tool: str,
                              issues: List[Issue], metrics: List[Metric], var: str) -> Tuple[bool, Optional[Path]]:
    """Require final Design Setup/Hold NVE=0 and logical DRC=0.

    Used by ICC2_APPLY_PT_ECO and ICC2_FILLER.  Keeping this in one helper
    prevents the two late-stage signoff-style checks from drifting apart.
    """
    rpt = _proc_report_qor_path(log_path, stage, var)
    if not rpt:
        status, issue = _policy_from_report_missing(f"{var}-report_qor-summary.rpt", stage)
        issues.append(issue)
        return False, None

    rpt_text = read_text(rpt)
    design, _, ndrc = _add_qor_metrics(metrics, cycle_id, stage, tool, rpt, rpt_text)
    bad = []
    for typ in ("setup", "hold"):
        row = design.get(typ)
        if row is None:
            bad.append(f"Design {typ.title()} row missing")
        elif row["nve"] != 0:
            bad.append(f"Design {typ.title()} NVE {row['nve']} != 0")
    if ndrc is None:
        bad.append("Nets with DRC Violations missing")
    elif ndrc != 0:
        bad.append(f"Nets with DRC Violations {ndrc} != 0")

    if bad:
        issues.append(Issue("ERROR", "clean_qor_policy", 0, f"{stage}: " + "; ".join(bad) + f" in {rpt}"))
        return False, rpt
    return True, rpt

def _icc2_apply_pt_eco_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    """Post-PT-ECO ICC2 policy.

    This stage is judged as a signoff-like ICC2 checkpoint: final QoR must be
    clean (Setup/Hold NVE=0, logical DRC=0) and the full set of route/PG/LVS/
    legality/MV reports must be clean.  The same report helpers are also used
    by ICC2_FILLER.
    """
    soft = _demote_violated_errors(issues)
    _apply_post_route_physical_checks(log_path, stage, soft)
    _require_clean_design_qor(log_path, cycle_id, stage, tool, soft, metrics, _design().report_var("ICC2_APPLY_PT_ECO"))
    return ("FAIL" if _hard_errors(soft) else "PASS"), soft, metrics


def _pt_route_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    """PT_ROUTE_MAX/MIN are pre-ECO STA stages.

    Timing/DRC violations reported here are expected inputs to PT_ECO_DMSA.
    These stages fail only on real Tcl/tool execution errors, not on
    report_timing/report_constraint violations.
    """
    soft = _demote_violated_errors(issues)
    hard = _hard_errors(soft)
    if hard:
        return "FAIL", soft, metrics
    return "PASS", soft, metrics


def _pt_dmsa_report_path(log_path: Path) -> Path:
    base = Path(log_path).parent if not Path(log_path).is_dir() else Path(log_path)
    return base / "DMSA" / "post_ECO-report_constraint-all_violators-pba_mode+exhaustive.rpt"


def _real_pt_eco_violated_lines(report_text: str) -> List[str]:
    bad = []
    sentinel = re.compile(r"-1000000000(?:\.0+)?\s*\(VIOLATED\)")
    for raw in report_text.splitlines():
        if _is_blank_or_comment(raw):
            continue
        if "VIOLATED" not in raw.upper():
            continue
        if sentinel.search(raw):
            continue
        bad.append(raw.strip()[:700])
    return bad


def _pt_eco_dmsa_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    """Judge PT_ECO_DMSA by the post-ECO all-violators report."""
    soft = _demote_violated_errors(issues)
    hard = _hard_errors(soft)
    if hard:
        return "FAIL", soft, metrics

    rpt = _pt_dmsa_report_path(log_path)
    if not rpt.exists():
        soft.append(Issue("ERROR", "pt_eco_report_missing", 0, f"{stage}: required post-ECO all-violators report not found: {rpt}"))
        return "FAIL", soft, metrics

    rpt_text = read_text(rpt)
    bad = _real_pt_eco_violated_lines(rpt_text)
    _add(metrics, cycle_id, stage, tool, "post_eco_real_violations", len(bad), "", str(rpt))
    if bad:
        for i, line in enumerate(bad[:20], 1):
            soft.append(Issue("ERROR", "pt_eco_post_report_violation", i, f"{stage}: {line}"))
        if len(bad) > 20:
            soft.append(Issue("ERROR", "pt_eco_post_report_violation", 0, f"{stage}: {len(bad)-20} more VIOLATED line(s) in {rpt}"))
        return "FAIL", soft, metrics
    return "PASS", soft, metrics



def _pt_eco_max_min_report_path(log_path: Path, stage: str) -> Path:
    """Return PT post-ECO single-scenario all-violators report path.

    PT_ECO_MAX:
      pt/${MCMM}/${TOPO}/7.PT_ECO/max/report_constraint-all_violators-pba_mode+exhaustive.rpt
    PT_ECO_MIN:
      pt/${MCMM}/${TOPO}/7.PT_ECO/min/report_constraint-all_violators-pba_mode+exhaustive.rpt
    """
    base = Path(log_path).parent if not Path(log_path).is_dir() else Path(log_path)
    subdir = "max" if stage.upper() == "PT_ECO_MAX" else "min"
    return base / subdir / "report_constraint-all_violators-pba_mode+exhaustive.rpt"


def _pt_eco_max_min_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    """Judge PT_ECO_MAX/MIN by their final all-violators report."""
    soft = _demote_violated_errors(issues)
    hard = _hard_errors(soft)
    if hard:
        return "FAIL", soft, metrics

    rpt = _pt_eco_max_min_report_path(log_path, stage)
    if not rpt.exists():
        soft.append(Issue("ERROR", "pt_eco_report_missing", 0, f"{stage}: required all-violators report not found: {rpt}"))
        return "FAIL", soft, metrics

    rpt_text = read_text(rpt)
    bad = _real_pt_eco_violated_lines(rpt_text)
    _add(metrics, cycle_id, stage, tool, "post_eco_real_violations", len(bad), "", str(rpt))
    if bad:
        for i, line in enumerate(bad[:20], 1):
            soft.append(Issue("ERROR", "pt_eco_report_violation", i, f"{stage}: {line}"))
        if len(bad) > 20:
            soft.append(Issue("ERROR", "pt_eco_report_violation", 0, f"{stage}: {len(bad)-20} more VIOLATED line(s) in {rpt}"))
        return "FAIL", soft, metrics
    return "PASS", soft, metrics


def _icc2_filler_policy(log_path: Path, cycle_id: str, stage: str, tool: str, issues: List[Issue], metrics: List[Metric], text: str):
    """Final filler-insertion ICC2 policy.

    The filler stage reuses the same physical-clean checks as Routing and
    Apply-PT-ECO, and additionally requires the final post-filler QoR summary
    to have Design Setup/Hold NVE=0 and Nets with DRC Violations=0.
    """
    soft = _demote_violated_errors(issues)
    _apply_post_route_physical_checks(log_path, stage, soft)
    _require_clean_design_qor(log_path, cycle_id, stage, tool, soft, metrics, _design().report_var("ICC2_FILLER"))
    return ("FAIL" if _hard_errors(soft) else "PASS"), soft, metrics


# Stage-specific PASS/FAIL policies.  A stage picks one either explicitly
# (`"policy": "pt_route"` in the flow config) or by its name, so designs with
# extra STA corners such as PT_ROUTE_func_ss_125c can reuse the same policy.
POLICIES = {
    "icc2_design_library": _icc2_design_library_policy,
    "icc2_floorplan": _icc2_floorplan_policy,
    "icc2_placement": _icc2_placement_policy,
    "icc2_cts": _icc2_cts_policy,
    "icc2_routing": _icc2_routing_policy,
    "icc2_apply_pt_eco": _icc2_apply_pt_eco_policy,
    "pt_route": _pt_route_policy,
    "pt_eco_dmsa": _pt_eco_dmsa_policy,
    "pt_eco_max_min": _pt_eco_max_min_policy,
    "icc2_filler": _icc2_filler_policy,
}

_POLICY_BY_STAGE_NAME = {
    "ICC2_DESIGN_LIBRARY": "icc2_design_library",
    "ICC2_FLOORPLAN": "icc2_floorplan",
    "ICC2_PLACEMENT": "icc2_placement",
    "ICC2_CTS": "icc2_cts",
    "ICC2_ROUTING": "icc2_routing",
    "ICC2_APPLY_PT_ECO": "icc2_apply_pt_eco",
    "PT_ROUTE_MAX": "pt_route",
    "PT_ROUTE_MIN": "pt_route",
    "PT_ECO_DMSA": "pt_eco_dmsa",
    "PT_ECO_MAX": "pt_eco_max_min",
    "PT_ECO_MIN": "pt_eco_max_min",
    "ICC2_FILLER": "icc2_filler",
}


def resolve_policy(stage: str, policy: Optional[str] = None) -> Optional[str]:
    if policy:
        if policy not in POLICIES:
            raise ValueError(f"unknown stage policy '{policy}' for {stage}; choose from {sorted(POLICIES)}")
        return policy
    return _POLICY_BY_STAGE_NAME.get(stage.upper())


def parse_log_file(path: Path, cycle_id: str, stage: str, tool: str, fail_on_violation=True, policy: Optional[str] = None):
    text = read_text(path)
    status, issues = classify_log(text, tool, fail_on_violation)
    metrics = parse_metrics(text, cycle_id, stage, tool, str(path))
    su = stage.upper()
    if tool.lower().startswith("formality") or su.startswith("FM_"):
        status, issues = _formality_policy(stage, issues, text)
    name = resolve_policy(stage, policy)
    if name:
        status, issues, metrics = POLICIES[name](path, cycle_id, stage, tool, issues, metrics, text)
    return status, _errors_first(issues), metrics
