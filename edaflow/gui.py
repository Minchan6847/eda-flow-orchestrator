from __future__ import annotations
import threading, time
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
from .orchestrator import FlowOrchestrator
from .ppa_table import PPA_COLUMNS, PPA_ROWS, TOTAL_POWER_ROWS, blank_table, parse_stage_column, to_float_or_none

CURRENT_GRAPH_SOURCE = 'Current Table'

class App(tk.Tk):
    def __init__(self, config_path: Path):
        super().__init__()
        base = Path(__file__).resolve().parents[1]
        self.config_path = Path(config_path).resolve()
        # One cycle DB per design config, e.g. runs/cisc.sqlite
        self.orch = FlowOrchestrator(self.config_path, base / 'runs' / f'{self.config_path.stem}.sqlite')
        self.title(self.orch.design.window_title)
        self.geometry('1400x850')
        self.stage_order = [s.name for s in self.orch.stages()]
        self.stage_results = {}
        self.issue_sections = {}
        self.ppa_values = blank_table()
        self.current_cycle_id = ''
        self.run_active = False
        self.run_start_time = 0.0
        self.run_mode_label = 'idle'
        self.last_total_elapsed_s = 0.0
        self.dark_bg = '#2E3436'
        self.dark_fg = '#D3D7CF'
        self._build()
        self.refresh_stages()
        self.refresh_cycles()
        self._refresh_graph_cycle_options()

    def _build(self):
        style = ttk.Style(self)
        style.configure('Dark.Treeview', background=self.dark_bg, foreground=self.dark_fg, fieldbackground=self.dark_bg, rowheight=22)
        style.map('Dark.Treeview', background=[('selected', '#1f6feb')], foreground=[('selected', '#ffffff')])
        style.configure('Dark.Treeview.Heading', background='#161b22', foreground=self.dark_fg)

        top = ttk.Frame(self)
        top.pack(fill='x', padx=8, pady=6)
        ttk.Label(top, text='Project Root').pack(side='left')
        self.root_var = tk.StringVar(value=str(self.orch.root))
        ttk.Entry(top, textvariable=self.root_var, width=70).pack(side='left', padx=5)
        ttk.Button(top, text='Browse', command=self.browse_root).pack(side='left')
        ttk.Button(top, text='Save Root', command=self.save_root).pack(side='left', padx=4)
        ttk.Button(top, text='Run Full Cycle', command=self.run_full).pack(side='left', padx=8)
        ttk.Button(top, text='Run Selected', command=self.run_selected).pack(side='left')
        ttk.Button(top, text='Stop', command=self.orch.stop).pack(side='left', padx=4)
        ttk.Button(top, text='Import Existing Logs', command=self.import_logs).pack(side='left', padx=8)
        ttk.Button(top, text='Read Existing Reports', command=self.read_existing_reports).pack(side='left', padx=4)

        paned = ttk.PanedWindow(self, orient='horizontal')
        paned.pack(fill='both', expand=True)
        left = ttk.Frame(paned)
        right = ttk.Frame(paned)
        paned.add(left, weight=2)
        paned.add(right, weight=3)

        self.flow_status_var = tk.StringVar(value=self._flow_status_text('idle', 0.0))
        ttk.Label(left, textvariable=self.flow_status_var).pack(anchor='w')

        # Stage table and console are in a vertical PanedWindow so the user can
        # interactively resize the two regions.  Use tk.PanedWindow instead of
        # ttk.PanedWindow for this split: in some remote X11/Tk builds the ttk
        # widget can initialize the first pane at zero height until the user
        # drags the sash.  tk.PanedWindow gives us explicit minsize control.
        self.left_paned = tk.PanedWindow(
            left,
            orient='vertical',
            sashwidth=6,
            sashrelief='raised',
            showhandle=True,
            bg='#d0d0d0',
            bd=0,
        )
        self.left_paned.pack(fill='both', expand=True)
        stage_frame = ttk.Frame(self.left_paned)
        console_outer = ttk.Frame(self.left_paned)
        self.left_paned.add(stage_frame, minsize=300, stretch='always')
        self.left_paned.add(console_outer, minsize=140, stretch='always')

        cols = ('name','tool','status','rc','elapsed','errors','warnings','log')
        self.stage_tree = ttk.Treeview(stage_frame, columns=cols, show='headings', height=24, selectmode='extended')
        for c,w in [('name',190),('tool',90),('status',70),('rc',45),('elapsed',70),('errors',60),('warnings',70),('log',360)]:
            self.stage_tree.heading(c, text=c)
            self.stage_tree.column(c, width=w, stretch=(c=='log'))
        stage_vsb = ttk.Scrollbar(stage_frame, orient='vertical', command=self.stage_tree.yview)
        stage_hsb = ttk.Scrollbar(stage_frame, orient='horizontal', command=self.stage_tree.xview)
        self.stage_tree.configure(yscrollcommand=stage_vsb.set, xscrollcommand=stage_hsb.set)
        self.stage_tree.grid(row=0, column=0, sticky='nsew')
        stage_vsb.grid(row=0, column=1, sticky='ns')
        stage_hsb.grid(row=1, column=0, sticky='ew')
        stage_frame.rowconfigure(0, weight=1)
        stage_frame.columnconfigure(0, weight=1)

        ttk.Label(console_outer, text='Console').pack(anchor='w')
        console_frame = ttk.Frame(console_outer)
        console_frame.pack(fill='both', expand=True)
        self.console = tk.Text(
            console_frame,
            height=10,
            wrap='none',
            background=self.dark_bg,
            foreground=self.dark_fg,
            insertbackground=self.dark_fg,
            selectbackground='#1f6feb',
        )
        console_vsb = ttk.Scrollbar(console_frame, orient='vertical', command=self.console.yview)
        console_hsb = ttk.Scrollbar(console_frame, orient='horizontal', command=self.console.xview)
        self.console.configure(yscrollcommand=console_vsb.set, xscrollcommand=console_hsb.set)
        self.console.grid(row=0, column=0, sticky='nsew')
        console_vsb.grid(row=0, column=1, sticky='ns')
        console_hsb.grid(row=1, column=0, sticky='ew')
        console_frame.rowconfigure(0, weight=1)
        console_frame.columnconfigure(0, weight=1)
        self._left_sash_initialized = False
        self.left_paned.bind('<Configure>', self._set_default_left_sash_once)
        self.after_idle(self._set_default_left_sash)
        self.after(300, self._set_default_left_sash)

        tabs = ttk.Notebook(right)
        tabs.pack(fill='both', expand=True)
        self.metrics_tab = ttk.Frame(tabs)
        self.cycles_tab = ttk.Frame(tabs)
        self.issues_tab = ttk.Frame(tabs)
        tabs.add(self.metrics_tab, text='PPA Graphs')
        tabs.add(self.cycles_tab, text='Cycle DB')
        tabs.add(self.issues_tab, text='Issues')

        ppa_notebook = ttk.Notebook(self.metrics_tab)
        ppa_notebook.pack(fill='both', expand=True)
        self.ppa_table_tab = ttk.Frame(ppa_notebook)
        self.ppa_graph_tab = ttk.Frame(ppa_notebook)
        ppa_notebook.add(self.ppa_table_tab, text='Table')
        ppa_notebook.add(self.ppa_graph_tab, text='Graph')

        self._build_ppa_table(self.ppa_table_tab)
        self._build_ppa_graph(self.ppa_graph_tab)
        self._build_cycle_tab()
        self._build_issue_tab()


    def _set_default_left_sash_once(self, _event=None):
        """Initialize the stage/console split after the widget is mapped.

        v2.29 placed the sash before Tk had finalized the left pane geometry on
        some remote X11/VNC setups.  That could collapse the stage table until
        the user manually dragged the sash.  This waits for a usable height and
        then initializes the sash exactly once so user adjustments are kept.
        """
        if getattr(self, '_left_sash_initialized', False):
            return
        self._set_default_left_sash()

    def _set_default_left_sash(self):
        """Set an initial stage-table/console split; user may drag it later."""
        try:
            self.update_idletasks()
            h = int(self.left_paned.winfo_height())
            if h < 360:
                self.after(150, self._set_default_left_sash_once)
                return
            console_min = 150
            stage_min = 320
            target = int(h * 0.68)
            target = max(stage_min, min(target, h - console_min))
            # For a vertical tk.PanedWindow, sash_place(index, x, y) controls
            # the top-pane height.  x is ignored but must be provided.
            self.left_paned.sash_place(0, 0, target)
            self._left_sash_initialized = True
        except Exception:
            pass

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        seconds = max(0.0, float(seconds or 0.0))
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = seconds - h * 3600 - m * 60
        return f'{h:02d}h {m:02d}m {s:04.1f}s'

    def _flow_status_text(self, mode: str, elapsed_s: float) -> str:
        return f'Flow Stages: {mode} | hard stop on FAIL | Total Elapsed time: {self._format_elapsed(elapsed_s)}'

    def _sum_stage_elapsed(self) -> float:
        return sum(float(getattr(r, 'elapsed_s', 0.0) or 0.0) for r in self.stage_results.values())

    def _update_flow_status_elapsed(self):
        if self.run_active:
            self.flow_status_var.set(self._flow_status_text(f'running {self.run_mode_label}', time.time() - self.run_start_time))
            self.after(500, self._update_flow_status_elapsed)
        else:
            self.flow_status_var.set(self._flow_status_text('idle', self.last_total_elapsed_s))

    def _build_ppa_table(self, parent):
        toolbar = ttk.Frame(parent)
        toolbar.pack(fill='x', padx=6, pady=4)
        ttk.Label(toolbar, text='DB / Snapshot').pack(side='left')
        self.table_source_var = tk.StringVar(value=CURRENT_GRAPH_SOURCE)
        self.table_source_combo = ttk.Combobox(toolbar, textvariable=self.table_source_var, width=42, state='readonly')
        self.table_source_combo.pack(side='left', padx=(4, 8))
        self.table_source_combo.bind('<<ComboboxSelected>>', lambda _e: self._render_ppa_table())
        ttk.Button(toolbar, text='Refresh DB List', command=lambda: self._refresh_graph_cycle_options(keep_selection=True)).pack(side='left', padx=4)

        ppa_frame = ttk.Frame(parent)
        ppa_frame.pack(fill='both', expand=True)
        ppa_cols = ('metric',) + tuple(PPA_COLUMNS)
        self.ppa_tree = ttk.Treeview(ppa_frame, columns=ppa_cols, show='headings', height=22)
        self.ppa_tree.heading('metric', text='metric')
        self.ppa_tree.column('metric', width=300, anchor='e', stretch=False)
        for col in PPA_COLUMNS:
            self.ppa_tree.heading(col, text=col)
            self.ppa_tree.column(col, width=145, anchor='e', stretch=False)
        ppa_vsb = ttk.Scrollbar(ppa_frame, orient='vertical', command=self.ppa_tree.yview)
        ppa_hsb = ttk.Scrollbar(ppa_frame, orient='horizontal', command=self.ppa_tree.xview)
        self.ppa_tree.configure(yscrollcommand=ppa_vsb.set, xscrollcommand=ppa_hsb.set)
        self.ppa_tree.grid(row=0, column=0, sticky='nsew')
        ppa_vsb.grid(row=0, column=1, sticky='ns')
        ppa_hsb.grid(row=1, column=0, sticky='ew')
        ppa_frame.rowconfigure(0, weight=1)
        ppa_frame.columnconfigure(0, weight=1)

    def _build_ppa_graph(self, parent):
        ctrl = ttk.Frame(parent)
        ctrl.pack(fill='x', padx=6, pady=4)

        ttk.Label(ctrl, text='DB / Snapshot(s)').grid(row=0, column=0, sticky='nw')
        snapshot_frame = ttk.Frame(ctrl)
        snapshot_frame.grid(row=0, column=1, columnspan=3, sticky='nsew', padx=(4, 12))
        self.graph_snapshot_list = tk.Listbox(
            snapshot_frame,
            selectmode='extended',
            height=5,
            exportselection=False,
            background=self.dark_bg,
            foreground=self.dark_fg,
            selectbackground='#1f6feb',
            selectforeground='#ffffff',
        )
        snapshot_vsb = ttk.Scrollbar(snapshot_frame, orient='vertical', command=self.graph_snapshot_list.yview)
        self.graph_snapshot_list.configure(yscrollcommand=snapshot_vsb.set)
        self.graph_snapshot_list.grid(row=0, column=0, sticky='nsew')
        snapshot_vsb.grid(row=0, column=1, sticky='ns')
        snapshot_frame.rowconfigure(0, weight=1)
        snapshot_frame.columnconfigure(0, weight=1)
        self.graph_snapshot_list.bind('<<ListboxSelect>>', lambda _e: self._update_ppa_graph())
        ttk.Button(ctrl, text='Refresh DB List', command=lambda: self._refresh_graph_cycle_options(keep_selection=True)).grid(row=0, column=4, sticky='nw', padx=4)

        ttk.Label(ctrl, text='Left Y metrics').grid(row=1, column=0, sticky='nw', pady=(6,0))
        ttk.Label(ctrl, text='Right Y metrics').grid(row=1, column=2, sticky='nw', pady=(6,0))
        self.graph_left_list = self._metric_listbox(ctrl, row=1, column=1)
        self.graph_right_list = self._metric_listbox(ctrl, row=1, column=3)
        # Practical default: left = total powers, right = cell area.
        for i, row_name in enumerate(PPA_ROWS):
            if row_name in TOTAL_POWER_ROWS:
                self.graph_left_list.selection_set(i)
            if row_name == 'Cell_Area[um2]':
                self.graph_right_list.selection_set(i)
        self.graph_left_list.bind('<<ListboxSelect>>', lambda _e: self._update_ppa_graph())
        self.graph_right_list.bind('<<ListboxSelect>>', lambda _e: self._update_ppa_graph())

        button_frame = ttk.Frame(ctrl)
        button_frame.grid(row=2, column=1, columnspan=4, sticky='w', pady=(4,0))
        ttk.Button(button_frame, text='Refresh Graph', command=self._update_ppa_graph).pack(side='left', padx=4)
        ttk.Button(button_frame, text='Clear Snapshots', command=self._clear_graph_snapshot_selection).pack(side='left', padx=4)
        ttk.Button(button_frame, text='Clear Left', command=lambda: self._clear_graph_metric_selection('left')).pack(side='left', padx=4)
        ttk.Button(button_frame, text='Clear Right', command=lambda: self._clear_graph_metric_selection('right')).pack(side='left', padx=4)
        ctrl.columnconfigure(1, weight=1)
        ctrl.columnconfigure(3, weight=1)

        self.ppa_fig = Figure(figsize=(6, 4), dpi=100)
        self.ppa_ax = self.ppa_fig.add_subplot(111)
        self.ppa_canvas = FigureCanvasTkAgg(self.ppa_fig, master=parent)
        self.ppa_canvas.get_tk_widget().pack(fill='both', expand=True)

    def _metric_listbox(self, parent, row: int, column: int):
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=column, sticky='nsew', padx=(4, 12), pady=(6,0))
        lb = tk.Listbox(
            frame,
            selectmode='extended',
            height=8,
            exportselection=False,
            background=self.dark_bg,
            foreground=self.dark_fg,
            selectbackground='#1f6feb',
            selectforeground='#ffffff',
        )
        for r in PPA_ROWS:
            lb.insert('end', r)
        vsb = ttk.Scrollbar(frame, orient='vertical', command=lb.yview)
        lb.configure(yscrollcommand=vsb.set)
        lb.grid(row=0, column=0, sticky='nsew')
        vsb.grid(row=0, column=1, sticky='ns')
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return lb

    def _clear_graph_snapshot_selection(self):
        if hasattr(self, 'graph_snapshot_list'):
            self.graph_snapshot_list.selection_clear(0, 'end')
        self._update_ppa_graph()

    def _clear_graph_metric_selection(self, axis):
        lb = self.graph_left_list if axis == 'left' else self.graph_right_list
        lb.selection_clear(0, 'end')
        self._update_ppa_graph()

    def _selected_graph_metrics(self, axis):
        lb = self.graph_left_list if axis == 'left' else self.graph_right_list
        idxs = list(lb.curselection())
        return [lb.get(i) for i in idxs]

    def _selected_graph_sources(self):
        if not hasattr(self, 'graph_snapshot_list'):
            return [CURRENT_GRAPH_SOURCE]
        idxs = list(self.graph_snapshot_list.curselection())
        values = [self.graph_snapshot_list.get(i) for i in idxs]
        return values or [CURRENT_GRAPH_SOURCE]

    def _build_cycle_tab(self):
        outer = ttk.Frame(self.cycles_tab)
        outer.pack(fill='both', expand=True)
        toolbar = ttk.Frame(outer)
        toolbar.pack(fill='x', pady=(0,4))
        ttk.Button(toolbar, text='Rename Selected Cycle', command=self.rename_selected_cycle).pack(side='left', padx=4)
        ttk.Button(toolbar, text='Refresh', command=self.refresh_cycles).pack(side='left', padx=4)
        ttk.Button(toolbar, text='Export Metrics CSV Selected Cycle', command=self.export_selected_cycle_csv).pack(side='left', padx=4)
        cycle_frame = ttk.Frame(outer)
        cycle_frame.pack(fill='both', expand=True)
        self.cycle_tree = ttk.Treeview(
            cycle_frame,
            columns=('cycle','time','status'),
            show='headings',
            style='Dark.Treeview',
        )
        for c,w in [('cycle',320),('time',150),('status',80)]:
            self.cycle_tree.heading(c, text=c)
            self.cycle_tree.column(c, width=w)
        self.cycle_tree.bind('<Double-1>', lambda _e: self.rename_selected_cycle())
        cycle_vsb = ttk.Scrollbar(cycle_frame, orient='vertical', command=self.cycle_tree.yview)
        cycle_hsb = ttk.Scrollbar(cycle_frame, orient='horizontal', command=self.cycle_tree.xview)
        self.cycle_tree.configure(yscrollcommand=cycle_vsb.set, xscrollcommand=cycle_hsb.set)
        self.cycle_tree.grid(row=0, column=0, sticky='nsew')
        cycle_vsb.grid(row=0, column=1, sticky='ns')
        cycle_hsb.grid(row=1, column=0, sticky='ew')
        cycle_frame.rowconfigure(0, weight=1)
        cycle_frame.columnconfigure(0, weight=1)

    def _build_issue_tab(self):
        issue_frame = ttk.Frame(self.issues_tab)
        issue_frame.pack(fill='both', expand=True)
        self.issue_text = tk.Text(
            issue_frame,
            wrap='none',
            background=self.dark_bg,
            foreground=self.dark_fg,
            insertbackground=self.dark_fg,
            selectbackground='#1f6feb',
        )
        issue_vsb = ttk.Scrollbar(issue_frame, orient='vertical', command=self.issue_text.yview)
        issue_hsb = ttk.Scrollbar(issue_frame, orient='horizontal', command=self.issue_text.xview)
        self.issue_text.configure(yscrollcommand=issue_vsb.set, xscrollcommand=issue_hsb.set)
        self.issue_text.grid(row=0, column=0, sticky='nsew')
        issue_vsb.grid(row=0, column=1, sticky='ns')
        issue_hsb.grid(row=1, column=0, sticky='ew')
        issue_frame.rowconfigure(0, weight=1)
        issue_frame.columnconfigure(0, weight=1)

    def browse_root(self):
        d = filedialog.askdirectory(initialdir=self.root_var.get())
        if d:
            self.root_var.set(d)

    def save_root(self):
        self.orch.set_root(self.root_var.get())
        messagebox.showinfo('Saved', 'Project root saved')


    def _display_log_for_stage(self, stage):
        try:
            return str(self.orch._stage_display_log_path(stage, self.current_cycle_id or 'preview'))
        except Exception:
            return stage.log

    def refresh_stages(self):
        self.stage_tree.delete(*self.stage_tree.get_children())
        for s in self.orch.stages():
            self.stage_tree.insert('', 'end', iid=s.name, values=(s.name,s.tool,'READY','','','','',self._display_log_for_stage(s)))
        self.stage_results.clear()
        self.issue_sections.clear()
        self._render_issues()
        self.ppa_values = blank_table()
        self._render_ppa_table()
        self.last_total_elapsed_s = 0.0
        if hasattr(self, 'flow_status_var'):
            self.flow_status_var.set(self._flow_status_text('idle', 0.0))

    def _stage_index(self, name):
        try:
            return self.stage_order.index(name)
        except ValueError:
            return len(self.stage_order)

    def _clear_stages_from(self, start_stage=None):
        start_idx = 0 if start_stage is None else self._stage_index(start_stage)
        for st in self.orch.stages():
            idx = self._stage_index(st.name)
            if idx >= start_idx:
                if self.stage_tree.exists(st.name):
                    self.stage_tree.item(st.name, values=(st.name, st.tool, 'READY', '', '', '', '', self._display_log_for_stage(st)))
                self.stage_results.pop(st.name, None)
                self.issue_sections.pop(st.name, None)
        self._render_issues()

    def _clear_ppa_from(self, start_stage=None):
        start_idx = 0 if start_stage is None else self._stage_index(start_stage)
        for col in PPA_COLUMNS:
            if self._stage_index(col) >= start_idx:
                for row in PPA_ROWS:
                    self.ppa_values[row][col] = ''
        self._render_ppa_table()
        self._save_ppa_snapshot()

    def _table_for_source(self, source):
        if not source or source == CURRENT_GRAPH_SOURCE:
            return self.ppa_values
        loaded = blank_table()
        stored = self.orch.store.load_ppa_table(source)
        for row in PPA_ROWS:
            for col in PPA_COLUMNS:
                loaded[row][col] = stored.get(row, {}).get(col, '')
        return loaded

    def _render_ppa_table(self):
        if not hasattr(self, 'ppa_tree'):
            return
        source = self.table_source_var.get() if hasattr(self, 'table_source_var') else CURRENT_GRAPH_SOURCE
        table = self._table_for_source(source)
        self.ppa_tree.delete(*self.ppa_tree.get_children())
        for row in PPA_ROWS:
            values = (row,) + tuple(table[row].get(col, '') for col in PPA_COLUMNS)
            self.ppa_tree.insert('', 'end', iid=row, values=values)
        self._update_ppa_graph()

    def _graph_tables(self):
        sources = self._selected_graph_sources()
        return [(src, self._table_for_source(src)) for src in sources]

    def _update_ppa_graph(self):
        if not hasattr(self, 'ppa_canvas'):
            return
        tables = self._graph_tables()
        left_metrics = self._selected_graph_metrics('left') if hasattr(self, 'graph_left_list') else []
        right_metrics = self._selected_graph_metrics('right') if hasattr(self, 'graph_right_list') else []
        x = list(range(len(PPA_COLUMNS)))
        self.ppa_fig.clear()
        ax_left = self.ppa_fig.add_subplot(111)
        ax_right = ax_left.twinx() if right_metrics else None
        multi_source = len(tables) > 1

        for source, table in tables:
            for metric in left_metrics:
                y = [to_float_or_none(table.get(metric, {}).get(col, '')) for col in PPA_COLUMNS]
                label = f'{source} / {metric}' if multi_source else metric
                ax_left.plot(x, [v if v is not None else float('nan') for v in y], marker='o', label=label)

        if ax_right is not None:
            for source, table in tables:
                for metric in right_metrics:
                    y = [to_float_or_none(table.get(metric, {}).get(col, '')) for col in PPA_COLUMNS]
                    label = f'{source} / {metric}' if multi_source else metric
                    ax_right.plot(x, [v if v is not None else float('nan') for v in y], marker='s', linestyle='--', label=label)

        ax_left.set_xticks(x)
        ax_left.set_xticklabels(PPA_COLUMNS, rotation=25, ha='right')
        ax_left.set_xlabel('Stage')
        ax_left.set_ylabel('Left Y')
        ax_left.ticklabel_format(style='plain', axis='y', useOffset=False)
        if ax_right is not None:
            ax_right.set_ylabel('Right Y')
            ax_right.ticklabel_format(style='plain', axis='y', useOffset=False)
        ax_left.grid(True, alpha=0.3)

        handles, labels = ax_left.get_legend_handles_labels()
        if ax_right is not None:
            h2, l2 = ax_right.get_legend_handles_labels()
            handles += h2
            labels += l2
        if handles:
            ax_left.legend(handles, labels, loc='best', fontsize='x-small')
            ax_left.set_title('PPA Trend')
        else:
            ax_left.set_title('Select one or more snapshots and metrics for left/right Y axis')
        self.ppa_fig.tight_layout()
        self.ppa_canvas.draw_idle()

    def _save_ppa_snapshot(self):
        if self.current_cycle_id:
            try:
                self.orch.store.save_ppa_table(self.current_cycle_id, self.ppa_values)
                self._refresh_graph_cycle_options(keep_selection=True)
            except Exception as e:
                self._line(f'\n[PPA_DB_WARN] {e}\n')

    def _update_ppa_for_stage(self, stage_name):
        if stage_name not in PPA_COLUMNS:
            return
        vals = dict(self.orch.config.get('vars', {}))
        mcmm = str(vals.get('MCMM', 'MCMM_on'))
        topo = str(vals.get('TOPO', 'topo'))
        parsed = parse_stage_column(self.orch.root, mcmm, topo, stage_name)
        for row in PPA_ROWS:
            self.ppa_values[row][stage_name] = parsed.get(row, '')
        self._render_ppa_table()
        self._save_ppa_snapshot()

    def _render_issues(self):
        if not hasattr(self, 'issue_text'):
            return
        self.issue_text.delete('1.0', 'end')
        for name in self.stage_order:
            section = self.issue_sections.get(name)
            if section:
                self.issue_text.insert('end', section)

    def _line(self, s):
        self.console.insert('end', s)
        self.console.see('end')

    def _stage(self, r):
        self.stage_results[r.name] = r
        errs = sum(1 for i in r.issues if i.severity == 'ERROR')
        warns = sum(1 for i in r.issues if i.severity == 'WARN')
        rc_text = '' if r.rc is None else str(r.rc)
        vals = (r.name, r.tool, r.status, rc_text, f'{r.elapsed_s:.1f}', errs, warns, r.log_path)
        if self.stage_tree.exists(r.name):
            self.stage_tree.item(r.name, values=vals)
        else:
            self.stage_tree.insert('', 'end', iid=r.name, values=vals)
        section = f'\n## {r.name} {r.status}\n'
        for issue in r.issues[:80]:
            section += f'[{issue.severity}] L{issue.line_no} {issue.text}\n'
        self.issue_sections[r.name] = section
        self._render_issues()
        self._update_ppa_for_stage(r.name)
        if not self.run_active:
            self.last_total_elapsed_s = self._sum_stage_elapsed()
            self.flow_status_var.set(self._flow_status_text('idle', self.last_total_elapsed_s))
        self.refresh_cycles()

    def _new_cycle_id(self):
        return time.strftime('cycle_%Y%m%d_%H%M%S')

    def _run(self, selected=None, start_stage=None):
        self.save_root()
        self.current_cycle_id = self._new_cycle_id()
        if selected is None:
            self.stage_tree.delete(*self.stage_tree.get_children())
            for s in self.orch.stages():
                self.stage_tree.insert('', 'end', iid=s.name, values=(s.name,s.tool,'READY','','','','',self._display_log_for_stage(s)))
            self.stage_results.clear()
            self.issue_sections.clear()
            self.ppa_values = blank_table()
            self._render_ppa_table()
            self._render_issues()
            self.console.delete('1.0','end')
        else:
            self._clear_stages_from(start_stage)
            self._clear_ppa_from(start_stage)
        self._save_ppa_snapshot()
        mode = 'selected' if selected else 'full cycle'
        self.run_active = True
        self.run_start_time = time.time()
        self.run_mode_label = mode
        self.last_total_elapsed_s = 0.0
        self.flow_status_var.set(self._flow_status_text(f'running {mode}', 0.0))
        self.after(500, self._update_flow_status_elapsed)

        def work():
            try:
                self.orch.run_cycle(
                    cycle_id=self.current_cycle_id,
                    selected=selected,
                    on_line=lambda x: self.after(0, self._line, x),
                    on_stage=lambda r: self.after(0, self._stage, r),
                )
            except Exception as e:
                self.after(0, self._line, f'\n[GUI_ERROR] {e}\n')
            finally:
                def finish_ui():
                    self.run_active = False
                    self.last_total_elapsed_s = self._sum_stage_elapsed()
                    self._save_ppa_snapshot()
                    self.refresh_cycles()
                    self._refresh_graph_cycle_options(True)
                    self.flow_status_var.set(self._flow_status_text('idle', self.last_total_elapsed_s))
                self.after(0, finish_ui)
        threading.Thread(target=work, daemon=True).start()

    def run_full(self):
        self._run(None)

    def run_selected(self):
        selected_names = [self.stage_tree.item(i, 'values')[0] for i in self.stage_tree.selection()]
        if not selected_names:
            self._run(None)
            return
        start_stage = min(selected_names, key=self._stage_index)
        start_idx = self._stage_index(start_stage)
        run_names = [name for name in self.stage_order if self._stage_index(name) >= start_idx]
        self._run(run_names, start_stage=start_stage)

    def _load_existing_reports_to_table(self, cycle_id=None, save_snapshot=True, select_snapshot=False):
        """Read deterministic report paths under Project Root and populate PPA Table.

        This helper is shared by two GUI actions:
          * Read Existing Reports: report-only PPA refresh.
          * Import Existing Logs: log/status import plus report/PPA refresh.

        Sharing this code prevents the two buttons from diverging when report
        filenames, PPA rows, or formatting policies are changed.
        """
        self.orch.set_root(self.root_var.get())
        vals = dict(self.orch.config.get('vars', {}))
        mcmm = str(vals.get('MCMM', 'MCMM_on'))
        topo = str(vals.get('TOPO', 'topo'))
        self.ppa_values = blank_table()
        loaded_cols = []
        missing_cols = []
        for stage in PPA_COLUMNS:
            parsed = parse_stage_column(self.orch.root, mcmm, topo, stage)
            if any(str(v).strip() for v in parsed.values()):
                loaded_cols.append(stage)
            else:
                missing_cols.append(stage)
            for row in PPA_ROWS:
                self.ppa_values[row][stage] = parsed.get(row, '')

        if cycle_id is not None:
            self.current_cycle_id = cycle_id
        elif not self.current_cycle_id:
            self.current_cycle_id = 'reports_' + time.strftime('%Y%m%d_%H%M%S')

        self._render_ppa_table()
        if save_snapshot:
            self._save_ppa_snapshot()

        msg = 'Loaded PPA table columns: ' + (', '.join(loaded_cols) if loaded_cols else 'none')
        if missing_cols:
            msg += '\nNo values found for: ' + ', '.join(missing_cols)

        self.refresh_cycles()
        self._refresh_graph_cycle_options(keep_selection=True)
        if hasattr(self, 'table_source_var'):
            self.table_source_var.set(CURRENT_GRAPH_SOURCE)
        if select_snapshot and hasattr(self, 'graph_snapshot_list'):
            self.graph_snapshot_list.selection_clear(0, 'end')
            vals = list(self.graph_snapshot_list.get(0, 'end'))
            if self.current_cycle_id in vals:
                self.graph_snapshot_list.selection_set(vals.index(self.current_cycle_id))
        self._render_ppa_table()
        self._update_ppa_graph()
        return msg

    def import_logs(self):
        """Import an existing flow directory from Project Root.

        This button is intentionally a superset of Read Existing Reports:
          1) it reconstructs stage status / rc / elapsed / issues from logs; and
          2) it refreshes the PPA table from existing report files using the
             same helper used by Read Existing Reports.

        This keeps the debug/status view and the PPA view synchronized when a
        previously completed flow is loaded into the GUI.
        """
        self.orch.set_root(self.root_var.get())
        cid = 'import_' + time.strftime('%Y%m%d_%H%M%S')
        c = self.orch.scan_existing_logs_as_cycle(cid, self.orch.root)
        self.stage_results.clear()
        self.issue_sections.clear()
        for s in self.orch.stages():
            if self.stage_tree.exists(s.name):
                self.stage_tree.item(s.name, values=(s.name, s.tool, 'READY', '', '', '', '', self._display_log_for_stage(s)))
            else:
                self.stage_tree.insert('', 'end', iid=s.name, values=(s.name, s.tool, 'READY', '', '', '', '', self._display_log_for_stage(s)))
        for res in c.stages:
            self._stage(res)
        self.current_cycle_id = cid
        report_msg = self._load_existing_reports_to_table(cycle_id=cid, save_snapshot=True, select_snapshot=True)
        self.refresh_cycles()
        self._refresh_graph_cycle_options(keep_selection=True)
        self._line(f"\n[IMPORT_LOGS] Imported stage status/issues from Project Root: {self.orch.root}; cycle={cid}; status={c.status}; stages={len(c.stages)}\n")
        self._line(f"[IMPORT_LOGS] Also refreshed PPA table from reports. {report_msg.replace(chr(10), ' | ')}\n")
        messagebox.showinfo('Import Existing Logs', f'{cid}: {c.status}, stages={len(c.stages)}\n{report_msg}')

    def read_existing_reports(self):
        """Populate the PPA table from report files already present under Project Root.

        This does not parse logs and does not change stage PASS/FAIL status. It
        only reads deterministic report paths defined in edaflow.ppa_table.
        """
        self.orch.set_root(self.root_var.get())
        self.current_cycle_id = 'reports_' + time.strftime('%Y%m%d_%H%M%S')
        msg = self._load_existing_reports_to_table(cycle_id=self.current_cycle_id, save_snapshot=True, select_snapshot=True)
        self._line(f"\n[READ_REPORTS] {msg}\n")
        messagebox.showinfo('Read Existing Reports', msg)


    def refresh_cycles(self):
        self.cycle_tree.delete(*self.cycle_tree.get_children())
        for cid, ts, status in self.orch.store.list_cycles():
            self.cycle_tree.insert('', 'end', iid=cid, values=(cid, time.strftime('%m-%d %H:%M', time.localtime(ts)), status))

    def _refresh_graph_cycle_options(self, keep_selection=False):
        cycle_ids = [r[0] for r in self.orch.store.list_ppa_cycles()]
        values = [CURRENT_GRAPH_SOURCE] + cycle_ids

        # Table selector: single snapshot.
        if hasattr(self, 'table_source_combo'):
            old_table = self.table_source_var.get() if keep_selection else CURRENT_GRAPH_SOURCE
            self.table_source_combo['values'] = values
            if old_table in values:
                self.table_source_var.set(old_table)
            else:
                self.table_source_var.set(CURRENT_GRAPH_SOURCE)

        # Graph selector: multiple snapshots. Preserve selected snapshots when possible.
        if hasattr(self, 'graph_snapshot_list'):
            old_selected = []
            if keep_selection:
                old_selected = [self.graph_snapshot_list.get(i) for i in self.graph_snapshot_list.curselection()]
            self.graph_snapshot_list.delete(0, 'end')
            for v in values:
                self.graph_snapshot_list.insert('end', v)
            selected_any = False
            for i, v in enumerate(values):
                if v in old_selected:
                    self.graph_snapshot_list.selection_set(i)
                    selected_any = True
            if not selected_any and values:
                self.graph_snapshot_list.selection_set(0)

        self._render_ppa_table()
        self._update_ppa_graph()

    def _ask_string_no_grab(self, title, prompt, initialvalue=''):
        """Ask for a string without using Tk's modal grab.

        `tkinter.simpledialog.askstring()` calls `grab_set()`. On some remote
        X11/VNC sessions a double-click can leave the keyboard or pointer in a
        transient frozen-grab state, which raises:

            TclError: grab failed: keyboard or pointer frozen

        This lightweight dialog deliberately avoids `grab_set()`. It is still
        synchronous through `wait_window()`, but it does not compete with the
        window manager's current pointer/keyboard grab.
        """
        result = {'value': None}
        dlg = tk.Toplevel(self)
        dlg.title(title)
        dlg.transient(self)
        dlg.resizable(False, False)

        body = ttk.Frame(dlg, padding=10)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=prompt).pack(anchor='w')
        entry = ttk.Entry(body, width=52)
        entry.pack(fill='x', pady=(6, 10))
        entry.insert(0, initialvalue or '')
        entry.select_range(0, 'end')

        buttons = ttk.Frame(body)
        buttons.pack(fill='x')

        def ok():
            result['value'] = entry.get()
            dlg.destroy()

        def cancel():
            result['value'] = None
            dlg.destroy()

        ttk.Button(buttons, text='OK', command=ok).pack(side='right', padx=(4, 0))
        ttk.Button(buttons, text='Cancel', command=cancel).pack(side='right')
        dlg.bind('<Return>', lambda _e: ok())
        dlg.bind('<Escape>', lambda _e: cancel())
        dlg.protocol('WM_DELETE_WINDOW', cancel)
        dlg.update_idletasks()
        x = self.winfo_rootx() + max(40, (self.winfo_width() - dlg.winfo_width()) // 2)
        y = self.winfo_rooty() + max(40, (self.winfo_height() - dlg.winfo_height()) // 2)
        dlg.geometry(f'+{x}+{y}')
        dlg.after(50, entry.focus_set)
        self.wait_window(dlg)
        return result['value']

    def rename_selected_cycle(self):
        sel = self.cycle_tree.selection()
        if not sel:
            messagebox.showinfo('Rename Cycle', 'Select a cycle first.')
            return
        old_id = self.cycle_tree.item(sel[0], 'values')[0]
        new_id = self._ask_string_no_grab('Rename Cycle', 'New cycle name:', initialvalue=old_id)
        if new_id is None or new_id.strip() == old_id:
            return
        try:
            self.orch.store.rename_cycle(old_id, new_id.strip())
            if self.current_cycle_id == old_id:
                self.current_cycle_id = new_id.strip()
            if hasattr(self, 'table_source_var') and self.table_source_var.get() == old_id:
                self.table_source_var.set(new_id.strip())
            self.refresh_cycles()
            self._refresh_graph_cycle_options(keep_selection=True)
            self._line(f'\n[CYCLE_DB] Renamed cycle: {old_id} -> {new_id.strip()}\n')
        except Exception as e:
            messagebox.showerror('Rename failed', str(e))

    def export_selected_cycle_csv(self):
        """Export selected Cycle DB PPA table snapshot(s) as table-shaped CSV.

        The old exporter dumped the raw `metrics` and `ppa_table` DB tables in
        long format. This action is intentionally PPA-table oriented: one file
        per selected cycle, rows = metrics, columns = PPA stages.
        """
        sel = self.cycle_tree.selection()
        if not sel:
            messagebox.showinfo('Export Metrics CSV Selected Cycle', 'Select one or more cycles first.')
            return
        out_dir = filedialog.askdirectory(title='Select output folder for selected cycle CSV files')
        if not out_dir:
            return
        exported = []
        try:
            for item in sel:
                cycle_id = self.cycle_tree.item(item, 'values')[0]
                path = self.orch.store.export_ppa_cycle_csv(cycle_id, Path(out_dir))
                exported.append(path)
        except Exception as e:
            messagebox.showerror('Export failed', str(e))
            return
        self._line('\n[EXPORT_CSV] Exported selected PPA table snapshot(s):\n')
        for path in exported:
            self._line(f'  {path}\n')
        messagebox.showinfo('Exported', f'Exported {len(exported)} file(s) to:\n{out_dir}')

    # Backward-compatible alias for any older code path. The button now calls
    # `export_selected_cycle_csv()` from the Cycle DB toolbar.
    def export_csv(self):
        self.export_selected_cycle_csv()


def main(argv=None):
    import argparse
    base = Path(__file__).resolve().parents[1]
    ap = argparse.ArgumentParser(description='Tkinter GUI for a Synopsys RTL-to-GDSII flow.')
    ap.add_argument('-c', '--config', type=Path, default=base / 'configs' / 'cisc.json',
                    help='flow config JSON (default: configs/cisc.json)')
    args = ap.parse_args(argv)
    App(args.config).mainloop()
