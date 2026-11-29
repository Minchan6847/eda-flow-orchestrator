"""Optional post-synthesis SDF fix-up, configured by `design.sdf_patch`.

Background (CISC flow): the clock inverter that creates N_CLK from CLK gets a
DC SDF 2.1 delay that dominates the half-cycle path in post-DC gate-level
simulation, before CTS has had a chance to balance P_CLK/N_CLK.  The flow
therefore keeps the original SDF as *.org and zeroes one min/typ/max slot of
that single IOPATH -- which slot depends on the scenario (max SDF -> max slot,
typ -> typ, min -> min).

Everything design-specific (instance, pins, file names, scenario -> slot) comes
from the config, e.g.:

    "sdf_patch": {
      "enabled": true,
      "after_stage": "DC_SYNTH",
      "sdf_dir": "dc/{MCMM}/write/sdf",
      "file_pattern": "cisc-{TOPO}-{SCENARIO}-2.1.sdf",
      "instance": "clk_gen1/U1",
      "from_pin": "A", "to_pin": "Y",
      "zero_slot": {"func_0p78v": "max", "func_0p85v": "typ", "func_1p05v": "min"}
    }
"""
from __future__ import annotations
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

from .design import SdfPatch


@dataclass(frozen=True)
class SdfPatchResult:
    sdf_path: Path
    backup_path: Path
    patched: bool
    message: str


def _zero_triplet_slot(triplet: str, index: int) -> str:
    parts = [p.strip() for p in triplet.split(":")]
    if len(parts) != 3:
        raise ValueError(f"Expected min:typ:max triplet, got '{triplet}'")
    parts[index] = "0.0"
    return ":".join(parts)


def patch_iopath(text: str, instance: str, from_pin: str, to_pin: str, slot_index: int) -> Tuple[str, int]:
    """Zero `slot_index` of the rise/fall triplets of one IOPATH in one INSTANCE.

    Only the first matching line after `(INSTANCE <instance>)` is patched:
      (IOPATH A Y (min:typ:max) (min:typ:max))
    Returns the new text and the number of patched lines (expected: 1).
    """
    lines = text.splitlines(keepends=True)
    out: List[str] = []
    in_target_instance = False
    patched_count = 0
    instance_re = re.compile(r"\(\s*INSTANCE\s+" + re.escape(instance) + r"\s*\)")
    iopath_re = re.compile(
        r"(?P<prefix>\(\s*IOPATH\s+" + re.escape(from_pin) + r"\s+" + re.escape(to_pin) + r"\s+)"
        r"\((?P<rise>[^()]*)\)\s+\((?P<fall>[^()]*)\)"
        r"(?P<suffix>.*)",
        re.IGNORECASE,
    )

    for line in lines:
        if instance_re.search(line):
            in_target_instance = True

        if in_target_instance and "IOPATH" in line.upper():
            m = iopath_re.search(line)
            if m:
                new_rise = _zero_triplet_slot(m.group("rise"), slot_index)
                new_fall = _zero_triplet_slot(m.group("fall"), slot_index)
                newline = "\n" if line.endswith("\n") else ""
                indent = line[: len(line) - len(line.lstrip())]
                line = f"{indent}{m.group('prefix')}({new_rise}) ({new_fall}){m.group('suffix')}{newline}"
                patched_count += 1
                in_target_instance = False

        out.append(line)
    return "".join(out), patched_count


def backup_and_patch_sdf(sdf_path: Path, cfg: SdfPatch, scenario: str) -> SdfPatchResult:
    sdf_path = Path(sdf_path)
    backup_path = sdf_path.with_name(sdf_path.name + ".org")
    if not sdf_path.exists():
        return SdfPatchResult(sdf_path, backup_path, False, f"missing SDF: {sdf_path}")

    # Each synthesis run generates a fresh SDF, so an existing *.org belongs to
    # a previous cycle and must not be reused as the restore source.
    if backup_path.exists():
        backup_path.unlink()
    shutil.copy2(sdf_path, backup_path)

    original = sdf_path.read_text(encoding="utf-8", errors="ignore")
    patched, count = patch_iopath(original, cfg.instance, cfg.from_pin, cfg.to_pin, cfg.slot_index(scenario))
    if count != 1:
        return SdfPatchResult(
            sdf_path,
            backup_path,
            False,
            f"expected 1 {cfg.instance} IOPATH {cfg.from_pin}->{cfg.to_pin} patch in {sdf_path}, patched {count}",
        )
    sdf_path.write_text(patched, encoding="utf-8")
    return SdfPatchResult(sdf_path, backup_path, True, f"patched {sdf_path.name}; refreshed backup={backup_path.name}")


def patch_sdf_after_stage(project_root: Path, cfg: SdfPatch, mcmm: str, topo: str) -> List[SdfPatchResult]:
    sdf_dir = Path(project_root) / cfg.sdf_dir.format(MCMM=mcmm, TOPO=topo)
    results = []
    for scenario in cfg.zero_slot:
        name = cfg.file_pattern.format(MCMM=mcmm, TOPO=topo, SCENARIO=scenario)
        results.append(backup_and_patch_sdf(sdf_dir / name, cfg, scenario))
    return results
