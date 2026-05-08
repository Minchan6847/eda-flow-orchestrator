from __future__ import annotations
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple


@dataclass(frozen=True)
class SdfPatchResult:
    sdf_path: Path
    backup_path: Path
    patched: bool
    message: str


# For the post-DC GLS in this training flow, clk_gen1/U1 is the inverter that
# creates N_CLK from CLK. DC SDF 2.1 can make this clock-inverter delay dominate
# the half-cycle in GLS, before CTS has a chance to balance P_CLK/N_CLK.  The
# flow therefore preserves the original SDF as *.org and zeroes only the selected
# min/typ/max slot for this one IOPATH.
SCENARIO_PATCH_INDEX: Dict[str, int] = {
    "func_0p78v": 2,  # max SDF: replace the max slot in min:typ:max
    "func_0p85v": 1,  # typ SDF: replace the typ slot
    "func_1p05v": 0,  # min SDF: replace the min slot
}


def _zero_triplet_slot(triplet: str, index: int) -> str:
    parts = [p.strip() for p in triplet.split(":")]
    if len(parts) != 3:
        raise ValueError(f"Expected min:typ:max triplet, got '{triplet}'")
    parts[index] = "0.0"
    return ":".join(parts)


def _patch_clk_gen_iopath(text: str, scenario: str, instance: str = "clk_gen1/U1") -> Tuple[str, int]:
    """Patch the IOPATH A Y line inside the target SDF INSTANCE block.

    Only one line is expected:
      (IOPATH A Y (min:typ:max) (min:typ:max))

    The slot to zero is selected by scenario:
      func_0p78v -> max slot
      func_0p85v -> typ slot
      func_1p05v -> min slot
    """
    if scenario not in SCENARIO_PATCH_INDEX:
        raise KeyError(f"Unsupported scenario '{scenario}'")
    target_idx = SCENARIO_PATCH_INDEX[scenario]

    lines = text.splitlines(keepends=True)
    out: List[str] = []
    in_target_instance = False
    patched_count = 0
    iopath_re = re.compile(
        r"(?P<prefix>\(\s*IOPATH\s+A\s+Y\s+)"
        r"\((?P<rise>[^()]*)\)\s+\((?P<fall>[^()]*)\)"
        r"(?P<suffix>.*)",
        re.IGNORECASE,
    )

    for line in lines:
        if re.search(r"\(\s*INSTANCE\s+" + re.escape(instance) + r"\s*\)", line):
            in_target_instance = True

        if in_target_instance and "IOPATH" in line and " A " in f" {line} " and " Y " in f" {line} ":
            m = iopath_re.search(line)
            if m:
                new_rise = _zero_triplet_slot(m.group("rise"), target_idx)
                new_fall = _zero_triplet_slot(m.group("fall"), target_idx)
                newline = "\n" if line.endswith("\n") else ""
                indent = line[: len(line) - len(line.lstrip())]
                line = f"{indent}{m.group('prefix')}({new_rise}) ({new_fall}){m.group('suffix')}{newline}"
                patched_count += 1
                in_target_instance = False

        out.append(line)
    return "".join(out), patched_count


def backup_and_patch_sdf(sdf_path: Path, scenario: str) -> SdfPatchResult:
    sdf_path = Path(sdf_path)
    backup_path = sdf_path.with_name(sdf_path.name + ".org")
    if not sdf_path.exists():
        return SdfPatchResult(sdf_path, backup_path, False, f"missing SDF: {sdf_path}")

    # Each DC_SYNTH run generates a fresh SDF for the current cycle.
    # Therefore an existing *.org file belongs to a previous cycle and must not
    # be reused as the restore source.  Refresh the backup from the newly
    # generated SDF every time before patching.
    if backup_path.exists():
        backup_path.unlink()
    shutil.copy2(sdf_path, backup_path)

    original = sdf_path.read_text(encoding="utf-8", errors="ignore")
    patched, count = _patch_clk_gen_iopath(original, scenario)
    if count != 1:
        return SdfPatchResult(
            sdf_path,
            backup_path,
            False,
            f"expected 1 clk_gen1/U1 IOPATH patch in {sdf_path}, patched {count}",
        )
    sdf_path.write_text(patched, encoding="utf-8")
    return SdfPatchResult(sdf_path, backup_path, True, f"patched {sdf_path.name}; refreshed backup={backup_path.name}")


def patch_dc_sdf_after_synth(project_root: Path, mcmm: str, topo: str) -> List[SdfPatchResult]:
    sdf_dir = Path(project_root) / "dc" / mcmm / "write" / "sdf"
    targets = [
        ("func_0p78v", sdf_dir / f"cisc-{topo}-func_0p78v-2.1.sdf"),
        ("func_0p85v", sdf_dir / f"cisc-{topo}-func_0p85v-2.1.sdf"),
        ("func_1p05v", sdf_dir / f"cisc-{topo}-func_1p05v-2.1.sdf"),
    ]
    return [backup_and_patch_sdf(path, scenario) for scenario, path in targets]
