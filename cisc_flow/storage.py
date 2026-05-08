from __future__ import annotations
import sqlite3, json, csv, threading, time, re
from pathlib import Path
from typing import Dict
from .models import CycleResult
from .ppa_table import PPA_COLUMNS, PPA_ROWS

class Store:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # Tkinter UI thread and EDA runner worker thread both access the DB.
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30.0)
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.execute('PRAGMA busy_timeout=30000')
        self.conn.executescript('''
        CREATE TABLE IF NOT EXISTS cycles(cycle_id TEXT PRIMARY KEY, ts REAL, status TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS metrics(cycle_id TEXT, stage TEXT, tool TEXT, name TEXT, value REAL, unit TEXT, corner TEXT, source TEXT);
        CREATE TABLE IF NOT EXISTS stage_results(cycle_id TEXT, stage TEXT, tool TEXT, status TEXT, rc INTEGER, elapsed_s REAL, log_path TEXT, issues_json TEXT);
        CREATE TABLE IF NOT EXISTS ppa_table(cycle_id TEXT, metric TEXT, stage TEXT, value_text TEXT, value_real REAL, PRIMARY KEY(cycle_id, metric, stage));
        ''')
        # Older v2.x databases may have metrics.text. Keep export compatible by checking schema dynamically.
        self.conn.commit()

    def _has_metric_text_col(self) -> bool:
        try:
            cols = [r[1] for r in self.conn.execute('PRAGMA table_info(metrics)').fetchall()]
            return 'text' in cols
        except Exception:
            return False

    def save(self, c: CycleResult):
        with self._lock:
            with self.conn:
                self.conn.execute('REPLACE INTO cycles VALUES(?,?,?,?)', (c.cycle_id, c.started_at, c.status, json.dumps(c.to_dict(), ensure_ascii=False)))
                self.conn.execute('DELETE FROM metrics WHERE cycle_id=?', (c.cycle_id,))
                self.conn.execute('DELETE FROM stage_results WHERE cycle_id=?', (c.cycle_id,))
                if self._has_metric_text_col():
                    self.conn.executemany('INSERT INTO metrics VALUES(?,?,?,?,?,?,?,?,?)', [(x.cycle_id,x.stage,x.tool,x.name,x.value,x.unit,x.corner,x.source,x.text) for x in c.metrics])
                else:
                    self.conn.executemany('INSERT INTO metrics VALUES(?,?,?,?,?,?,?,?)', [(x.cycle_id,x.stage,x.tool,x.name,x.value,x.unit,x.corner,x.source) for x in c.metrics])
                self.conn.executemany('INSERT INTO stage_results VALUES(?,?,?,?,?,?,?,?)', [(c.cycle_id,s.name,s.tool,s.status,s.rc,s.elapsed_s,s.log_path,json.dumps([i.__dict__ for i in s.issues], ensure_ascii=False)) for s in c.stages])

    def save_ppa_table(self, cycle_id: str, table: Dict[str, Dict[str, str]], status: str = 'PPA'):
        """Persist the GUI PPA table snapshot for later cycle-to-cycle comparison.

        table shape: {metric_label: {stage_name: value_text}}.  A row in the
        cycles table is also ensured, so report-only snapshots appear in the
        Cycle DB tab and can be selected for graphing.
        """
        rows = []
        for metric, col_map in table.items():
            for stage, value_text in col_map.items():
                value_real = None
                try:
                    if str(value_text).strip() != '':
                        value_real = float(str(value_text).replace(',', ''))
                except Exception:
                    value_real = None
                rows.append((cycle_id, metric, stage, str(value_text), value_real))
        with self._lock:
            with self.conn:
                exists = self.conn.execute('SELECT 1 FROM cycles WHERE cycle_id=?', (cycle_id,)).fetchone()
                if not exists:
                    self.conn.execute('INSERT INTO cycles VALUES(?,?,?,?)', (cycle_id, time.time(), status, '{}'))
                self.conn.execute('DELETE FROM ppa_table WHERE cycle_id=?', (cycle_id,))
                self.conn.executemany('INSERT OR REPLACE INTO ppa_table VALUES(?,?,?,?,?)', rows)

    def rename_cycle(self, old_id: str, new_id: str):
        new_id = new_id.strip()
        if not new_id:
            raise ValueError('new cycle name is empty')
        with self._lock:
            with self.conn:
                if self.conn.execute('SELECT 1 FROM cycles WHERE cycle_id=?', (new_id,)).fetchone():
                    raise ValueError(f'cycle already exists: {new_id}')
                if not self.conn.execute('SELECT 1 FROM cycles WHERE cycle_id=?', (old_id,)).fetchone():
                    raise ValueError(f'cycle not found: {old_id}')
                self.conn.execute('UPDATE cycles SET cycle_id=? WHERE cycle_id=?', (new_id, old_id))
                self.conn.execute('UPDATE metrics SET cycle_id=? WHERE cycle_id=?', (new_id, old_id))
                self.conn.execute('UPDATE stage_results SET cycle_id=? WHERE cycle_id=?', (new_id, old_id))
                self.conn.execute('UPDATE ppa_table SET cycle_id=? WHERE cycle_id=?', (new_id, old_id))

    def list_cycles(self):
        with self._lock:
            return self.conn.execute('SELECT cycle_id, ts, status FROM cycles ORDER BY ts DESC').fetchall()

    def list_ppa_cycles(self):
        with self._lock:
            return self.conn.execute('''
                SELECT DISTINCT p.cycle_id, COALESCE(c.ts, 0), COALESCE(c.status, '')
                FROM ppa_table p LEFT JOIN cycles c ON p.cycle_id = c.cycle_id
                ORDER BY COALESCE(c.ts, 0) DESC, p.cycle_id DESC
            ''').fetchall()

    def load_ppa_table(self, cycle_id: str) -> Dict[str, Dict[str, str]]:
        with self._lock:
            rows = self.conn.execute('SELECT metric, stage, value_text FROM ppa_table WHERE cycle_id=?', (cycle_id,)).fetchall()
        table: Dict[str, Dict[str, str]] = {}
        for metric, stage, value_text in rows:
            table.setdefault(metric, {})[stage] = value_text
        return table

    def metrics_rows(self):
        with self._lock:
            if self._has_metric_text_col():
                return self.conn.execute('SELECT cycle_id,stage,tool,name,value,unit,corner,source,text FROM metrics ORDER BY cycle_id,stage,name').fetchall()
            rows = self.conn.execute('SELECT cycle_id,stage,tool,name,value,unit,corner,source FROM metrics ORDER BY cycle_id,stage,name').fetchall()
            return [tuple(list(r)+['']) for r in rows]

    def ppa_rows(self):
        with self._lock:
            return self.conn.execute('SELECT cycle_id,metric,stage,value_text,value_real FROM ppa_table ORDER BY cycle_id,metric,stage').fetchall()

    @staticmethod
    def _safe_filename(name: str) -> str:
        """Return a filesystem-safe CSV base name for a user-renamed cycle."""
        safe = re.sub(r'[^A-Za-z0-9._-]+', '_', str(name).strip())
        safe = safe.strip('._')
        return safe or 'cycle'

    def export_ppa_cycle_csv(self, cycle_id: str, out_dir: Path) -> Path:
        """Export one saved PPA table snapshot as a table-shaped CSV.

        Output layout intentionally mirrors `PPA Graphs -> Table`:
          - rows: metric labels from `PPA_ROWS`
          - columns: stage names from `PPA_COLUMNS`

        This is different from the legacy `export_csv()` raw database dump,
        which mixed generic metrics and PPA table rows in long format.
        """
        out_dir.mkdir(parents=True, exist_ok=True)
        table = self.load_ppa_table(cycle_id)
        if not table:
            raise ValueError(f'No PPA table snapshot found for cycle: {cycle_id}')
        path = out_dir / f'{self._safe_filename(cycle_id)}.csv'
        with path.open('w', newline='', encoding='utf-8-sig') as f:
            w = csv.writer(f)
            w.writerow(['metric'] + PPA_COLUMNS)
            for metric in PPA_ROWS:
                row_map = table.get(metric, {})
                w.writerow([metric] + [row_map.get(stage, '') for stage in PPA_COLUMNS])
        return path

    def export_csv(self, path: Path):
        """Legacy raw DB export retained for compatibility.

        The GUI no longer uses this function. Use `export_ppa_cycle_csv()` for
        the user-facing Cycle DB export.
        """
        rows = self.metrics_rows()
        ppa = self.ppa_rows()
        with path.open('w', newline='', encoding='utf-8') as f:
            w=csv.writer(f)
            w.writerow(['section','cycle_id','stage','tool/name_or_metric','name/stage','value','unit_or_text','corner','source','text'])
            for r in rows:
                cycle_id,stage,tool,name,value,unit,corner,source,text = r
                w.writerow(['metric',cycle_id,stage,tool,name,value,unit,corner,source,text])
            for r in ppa:
                cycle_id,metric,stage,value_text,value_real = r
                w.writerow(['ppa_table',cycle_id,stage,metric,'',value_real,value_text,'','',''])
