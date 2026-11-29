from __future__ import annotations
import os, signal, subprocess, threading, time, shutil, json
from pathlib import Path
from typing import Callable, Dict, List, Optional
from .models import Stage, StageResult, CycleResult, load_config, save_json
from .parsers import parse_log_file
from .sdf_patch import patch_sdf_after_stage
from . import design
from .storage import Store

LineCB = Callable[[str], None]
StageCB = Callable[[StageResult], None]

class FlowOrchestrator:
    def __init__(self, config_path: Path, work_db: Path):
        self.config_path = config_path
        self.config = load_config(config_path)
        self.design = design.configure(self.config)
        if 'project_root' not in self.config:
            raise ValueError(f"{config_path}: 'project_root' is required (the tools_<design> directory)")
        self.root = Path(self.config['project_root']).expanduser()
        self.store = Store(work_db)
        self.proc: Optional[subprocess.Popen] = None
        self.stop_requested = False
        self.running = False


    def _runtime_cache_path(self) -> Path:
        """Per-project cache for stage rc/elapsed values.

        Tool logs themselves usually do not contain orchestrator metadata.  This
        small JSON cache lets `Import Existing Logs` recover the elapsed time
        and return code from the last GUI/orchestrator run without guessing from
        log timestamps.
        """
        return self.root / '_orchestrator' / 'stage_runtime_cache.json'

    def _load_runtime_cache(self) -> Dict[str, Dict[str, object]]:
        path = self._runtime_cache_path()
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_stage_runtime(self, cycle_id: str, result: StageResult) -> None:
        """Persist lightweight runtime metadata for later log imports."""
        path = self._runtime_cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = self._load_runtime_cache()
        data[result.name] = {
            'cycle_id': cycle_id,
            'stage': result.name,
            'tool': result.tool,
            'status': result.status,
            'rc': result.rc,
            'elapsed_s': result.elapsed_s,
            'log_path': result.log_path,
            'updated_at': time.time(),
        }
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
        tmp.replace(path)

    def stages(self) -> List[Stage]:
        stages = [Stage(**s) for s in self.config.get('stages', [])]
        names = {s.name for s in stages}
        for s in stages:
            unknown = [d for d in s.depends_on if d not in names]
            if unknown:
                raise ValueError(f"stage {s.name} depends on unknown stage(s): {unknown}")
        return stages

    def set_root(self, root: str):
        self.root = Path(root).expanduser()
        self.config['project_root'] = str(self.root)
        save_json(self.config_path, self.config)

    def _expand(self, s: str, cycle_id: str) -> str:
        vals = dict(self.config.get('vars', {}))
        vals.update({'ROOT': str(self.root), 'CYCLE': cycle_id})
        out = s
        for k,v in vals.items():
            out = out.replace('${'+k+'}', str(v))
        return out

    def _vcs_capture_path(self, stage: Stage) -> Path:
        vals = dict(self.config.get('vars', {}))
        mcmm = vals.get('MCMM', 'MCMM_on')
        topo = vals.get('TOPO', 'topo')
        return self.root / 'vcs' / str(mcmm) / str(topo) / '_orchestrator' / f'VCS_{stage.name}.stdout.log'

    def _stage_parse_path(self, stage: Stage, cycle_id: str) -> Path:
        # For VCS, parse the case logs directory if available because it contains
        # simv.log/vcs_compile.log. Fall back to the captured stdout log.
        p = self.root / self._expand(stage.log, cycle_id)
        if stage.tool.upper() == 'VCS' and not p.exists():
            return self._vcs_capture_path(stage)
        return p

    def _stage_display_log_path(self, stage: Stage, cycle_id: str) -> Path:
        # User-facing VCS log column should point to the orchestrator stdout log.
        if stage.tool.upper() == 'VCS':
            return self._vcs_capture_path(stage)
        return self.root / self._expand(stage.log, cycle_id)

    def _extract_footer(self, text: str, stage_name: str):
        import re
        pat = re.compile(rf"=====\s+END\s+{re.escape(stage_name)}:\s+(\S+)\s+rc=([-+]?\d+)\s+elapsed=([0-9.]+)s", re.I)
        matches = list(pat.finditer(text or ''))
        if not matches:
            return None, None, None
        m = matches[-1]
        return m.group(1), int(m.group(2)), float(m.group(3))

    def run_stage(self, stage: Stage, cycle: CycleResult, on_line: LineCB=lambda x: None) -> StageResult:
        cwd = self.root / self._expand(stage.cwd, cycle.cycle_id)
        parse_path = self._stage_parse_path(stage, cycle.cycle_id)
        capture_path = self._vcs_capture_path(stage) if stage.tool.upper() == 'VCS' else parse_path
        capture_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = self._expand(stage.command, cycle.cycle_id)
        start = time.time()
        on_line(f"\n===== START {stage.name} ({stage.tool}) =====\n$ cd {cwd}\n$ {cmd}\n")
        rc = 127
        with capture_path.open('w', encoding='utf-8', errors='ignore') as lf:
            try:
                env = os.environ.copy(); env.update(self.config.get('env', {}))
                self.proc = subprocess.Popen(cmd, cwd=str(cwd), shell=True, executable='/bin/bash', stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, env=env, preexec_fn=os.setsid)
                assert self.proc.stdout is not None
                for line in self.proc.stdout:
                    lf.write(line); lf.flush(); on_line(line)
                    if self.stop_requested:
                        os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
                        break
                rc = self.proc.wait(timeout=stage.timeout_s) if stage.timeout_s else self.proc.wait()
            except subprocess.TimeoutExpired:
                rc = 124
                on_line(f"[TIMEOUT] {stage.name}\n")
                if self.proc: os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            except Exception as e:
                rc = 127; on_line(f"[ORCH_ERROR] {e}\n"); lf.write(f"\n[ORCH_ERROR] {e}\n")
        log_for_parse = parse_path if parse_path.exists() else capture_path
        status, issues, metrics = parse_log_file(log_for_parse, cycle.cycle_id, stage.name, stage.tool, stage.fail_on_violation, stage.policy)
        if rc != 0:
            status = 'FAIL'

        # Optional SDF fix-up for post-synthesis GLS (design.sdf_patch).
        # Runs only after its stage completed successfully; backs up each SDF
        # as *.org and zeroes the configured min/typ/max slot of one IOPATH.
        sdf_cfg = self.design.sdf_patch
        if sdf_cfg.enabled and stage.name.upper() == sdf_cfg.after_stage.upper() and status != 'FAIL':
            vals = dict(self.config.get('vars', {}))
            mcmm = str(vals.get('MCMM', 'MCMM_on'))
            topo = str(vals.get('TOPO', 'topo'))
            for patch_result in patch_sdf_after_stage(self.root, sdf_cfg, mcmm, topo):
                tag = 'SDF_PATCH' if patch_result.patched else 'SDF_PATCH_WARN'
                on_line(f"[{tag}] {patch_result.message}\n")

        display_log = str(self._stage_display_log_path(stage, cycle.cycle_id))
        res = StageResult(stage.name, stage.tool, status, rc, time.time()-start, display_log, issues, metrics)
        # Save elapsed/rc outside the tool logs so Import Existing Logs can
        # reconstruct the stage table even when logs do not include the
        # orchestrator END footer.
        self._save_stage_runtime(cycle.cycle_id, res)
        on_line(f"===== END {stage.name}: {status} rc={rc} elapsed={res.elapsed_s:.1f}s issues={len([i for i in issues if i.severity=='ERROR'])} =====\n")
        return res

    def run_cycle(self, cycle_id: Optional[str]=None, selected: Optional[List[str]]=None, on_line: LineCB=lambda x: None, on_stage: StageCB=lambda s: None) -> CycleResult:
        self.running = True; self.stop_requested = False
        cid = cycle_id or time.strftime('cycle_%Y%m%d_%H%M%S')
        cycle = CycleResult(cid, str(self.root))
        completed = set()
        try:
            for stage in self.stages():
                if not stage.enabled or (selected and stage.name not in selected):
                    continue
                # Full-cycle mode enforces dependencies. Selected-run mode executes exactly
                # the selected stages, so dependency checks are intentionally bypassed.
                missing = [] if selected else [d for d in stage.depends_on if d not in completed]
                if missing:
                    res = StageResult(stage.name, stage.tool, 'SKIP', None, 0, '', [], [])
                    cycle.stages.append(res); on_stage(res); continue
                res = self.run_stage(stage, cycle, on_line)
                cycle.stages.append(res); cycle.metrics.extend(res.metrics); on_stage(res); self.store.save(cycle)
                if res.status == 'FAIL' and stage.stop_on_fail:
                    cycle.status = 'FAIL'; cycle.stopped_at = stage.name
                    on_line(f"\n[HARD_STOP] {stage.name} failed. Downstream stages are not executed.\n")
                    break
                completed.add(stage.name)
            else:
                cycle.status = 'PASS' if all(s.status in ('PASS','WARN') for s in cycle.stages) else 'FAIL'
        finally:
            cycle.finished_at = time.time(); self.store.save(cycle); self.running = False
        return cycle

    def stop(self):
        self.stop_requested = True
        if self.proc and self.running:
            try: os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            except Exception: pass

    def scan_existing_logs_as_cycle(self, cycle_id: str, log_root: Path | None = None) -> CycleResult:
        # Reconstruct stage status/issues from deterministic log/report paths under
        # the configured Project Root. This is intentionally parallel to
        # Read Existing Reports, but log-oriented rather than PPA-table-oriented.
        if log_root is not None:
            self.root = Path(log_root).expanduser()
        cycle = CycleResult(cycle_id, str(self.root), status='PASS')
        runtime_cache = self._load_runtime_cache()
        for stage in self.stages():
            parse_p = self._stage_parse_path(stage, cycle_id)
            display_p = self._stage_display_log_path(stage, cycle_id)
            if not parse_p.exists() and display_p.exists():
                parse_p = display_p
            if not parse_p.exists():
                continue
            status, issues, metrics = parse_log_file(parse_p, cycle_id, stage.name, stage.tool, stage.fail_on_violation, stage.policy)
            text = ''
            try:
                text = display_p.read_text(encoding='utf-8', errors='ignore') if display_p.exists() and display_p.is_file() else ''
            except Exception:
                text = ''
            footer_status, footer_rc, footer_elapsed = self._extract_footer(text, stage.name)
            cached = runtime_cache.get(stage.name, {}) if isinstance(runtime_cache, dict) else {}
            if footer_status:
                status = footer_status if status != 'FAIL' else status
            rc = footer_rc if footer_rc is not None else cached.get('rc')
            if rc is None and status in ('PASS', 'WARN'):
                rc = 0
            elapsed = footer_elapsed if footer_elapsed is not None else cached.get('elapsed_s', 0)
            try:
                elapsed = float(elapsed)
            except Exception:
                elapsed = 0.0
            res = StageResult(stage.name, stage.tool, status, rc, elapsed, str(display_p), issues, metrics)
            cycle.stages.append(res); cycle.metrics.extend(metrics)
            if status == 'FAIL':
                cycle.status='FAIL'; cycle.stopped_at = cycle.stopped_at or stage.name
        cycle.finished_at=time.time(); self.store.save(cycle); return cycle
