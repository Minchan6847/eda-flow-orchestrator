from __future__ import annotations
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any, Dict, List, Optional
import json, time

@dataclass
class Stage:
    name: str
    tool: str
    cwd: str
    command: str
    log: str
    enabled: bool = True
    stop_on_fail: bool = True
    fail_on_violation: bool = True
    timeout_s: Optional[int] = None
    depends_on: List[str] = field(default_factory=list)
    # PASS/FAIL policy name (see parsers.POLICIES). None = chosen by stage name.
    policy: Optional[str] = None

@dataclass
class Issue:
    severity: str
    kind: str
    line_no: int
    text: str

@dataclass
class Metric:
    cycle_id: str
    stage: str
    tool: str
    name: str
    value: Optional[float]
    unit: str = ""
    corner: str = ""
    source: str = ""
    text: str = ""

@dataclass
class StageResult:
    name: str
    tool: str
    status: str
    rc: Optional[int] = None
    elapsed_s: float = 0.0
    log_path: str = ""
    issues: List[Issue] = field(default_factory=list)
    metrics: List[Metric] = field(default_factory=list)

@dataclass
class CycleResult:
    cycle_id: str
    root: str
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    status: str = "RUNNING"
    stopped_at: str = ""
    stages: List[StageResult] = field(default_factory=list)
    metrics: List[Metric] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def load_config(path: Path) -> Dict[str, Any]:
    with path.open('r', encoding='utf-8') as f:
        return json.load(f)


def save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
