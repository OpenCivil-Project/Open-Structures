"""Unified Time History direct-integration controls in the load case editor."""
from PyQt6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QGridLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from app.ui.theme import apply_dialog_style
from core.model import (
    normalize_th_initial_conditions,
    normalize_th_loads,
    normalize_th_pattern_loads,
)
from core.opensees_port.os_capabilities import is_opensees
from core.units import unit_registry


def _configure_compact_table(table: QTableWidget, min_height: int = 165):
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(40)
    table.verticalHeader().setMinimumSectionSize(38)
    table.setMinimumHeight(min_height)
    table.setAlternatingRowColors(True)


class InitialConditionsDialog(QDialog):
    """Compact editor for direct initial joint displacement u0 and velocity v0."""

    def __init__(self, model, rows, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.model = model
        self.setWindowTitle("Initial Joint Conditions (u\u2080, v\u2080)")
        self.resize(580, 340)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        hint = QLabel(
            "Prescribe initial joint displacements u\u2080 (applied statically at t = 0\u207b and released at t = 0\u207a) "
            "and/or initial joint velocities v\u2080 (impulse at t = 0\u207a)."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        u_l = unit_registry.length_unit_name
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([
            "Joint ID",
            "DOF",
            f"Initial Disp u\u2080 ({u_l} / rad)",
            f"Initial Vel v\u2080 ({u_l}/s / rad/s)",
        ])
        _configure_compact_table(self.table, min_height=170)
        layout.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        btn_add = QPushButton("Add Joint IC")
        btn_del = QPushButton("Remove")
        btn_del.setObjectName("danger")
        btn_row.addStretch()
        btn_row.addWidget(btn_add)
        btn_row.addWidget(btn_del)
        layout.addLayout(btn_row)

        btn_add.clicked.connect(lambda: self.add_row())
        btn_del.clicked.connect(self._remove_selected)

        for nid, dof, u0, v0 in normalize_th_initial_conditions(rows):
            self.add_row(nid, dof, u0, v0)

        footer = QHBoxLayout()
        footer.addStretch()
        btn_ok = QPushButton("OK")
        btn_ok.setObjectName("primary")
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setObjectName("secondary")
        btn_ok.clicked.connect(self._on_ok)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_ok)
        footer.addWidget(btn_cancel)
        layout.addLayout(footer)
        self.result_rows = list(rows)

    def _remove_selected(self):
        r = self.table.currentRow()
        if r >= 0:
            self.table.removeRow(r)

    def add_row(self, nid=None, dof="U1", u0=0.0, v0=0.0):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setRowHeight(r, 40)
        node_ids = [str(k) for k in sorted(getattr(self.model, "nodes", {}).keys())]
        cmb_node = QComboBox()
        cmb_node.setEditable(True)
        cmb_node.setMinimumHeight(28)
        cmb_node.addItems(node_ids)
        if nid is not None:
            cmb_node.setCurrentText(str(nid))
        cmb_dof = QComboBox()
        cmb_dof.setMinimumHeight(28)
        cmb_dof.addItems(["U1", "U2", "U3", "R1", "R2", "R3"])
        cmb_dof.setCurrentText(str(dof))
        is_rot = str(dof).startswith("R")
        u0_disp = float(u0) if is_rot else unit_registry.to_display_length(float(u0))
        v0_disp = float(v0) if is_rot else unit_registry.to_display_length(float(v0))
        self.table.setCellWidget(r, 0, cmb_node)
        self.table.setCellWidget(r, 1, cmb_dof)
        self.table.setItem(r, 2, QTableWidgetItem(f"{u0_disp:g}"))
        self.table.setItem(r, 3, QTableWidgetItem(f"{v0_disp:g}"))

    def get_rows(self):
        rows = []
        for r in range(self.table.rowCount()):
            nid_txt = self.table.cellWidget(r, 0).currentText().strip()
            dof = self.table.cellWidget(r, 1).currentText().strip()
            u0_val = float(self.table.item(r, 2).text() or 0.0)
            v0_val = float(self.table.item(r, 3).text() or 0.0)
            is_rot = dof.startswith("R")
            u0_si = u0_val if is_rot else unit_registry.from_display_length(u0_val)
            v0_si = v0_val if is_rot else unit_registry.from_display_length(v0_val)
            rows.append((int(nid_txt), dof, u0_si, v0_si))
        return normalize_th_initial_conditions(rows)

    def _on_ok(self):
        try:
            self.result_rows = self.get_rows()
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Initial Condition", str(exc))
            return
        self.accept()


class TimeHistoryDampingDialog(QDialog):
    """Focused popup dialog for Time History structural damping parameters."""

    def __init__(self, parent, widgets: dict):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Time History Damping Parameters")
        self.setMinimumWidth(440)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        self.form = QFormLayout()
        self.form.setVerticalSpacing(10)
        self.form.setHorizontalSpacing(14)
        self.form.addRow("Damping model", widgets["damping"])
        self.form.addRow("Damping ratio (\u03b6)", widgets["zeta"])
        self.form.addRow("Rayleigh stiffness", widgets["stiffness"])
        self.form.addRow("First period T\u2081 (s)", widgets["t1"])
        self.form.addRow("Second period T\u2082 (s)", widgets["t2"])
        self.form.addRow(widgets["raw"])
        self.form.addRow("Mass coefficient \u03b1M (1/s)", widgets["am"])
        self.form.addRow("Stiffness coefficient \u03b2K (s)", widgets["bk"])
        self.form.addRow("Modal damping modes", widgets["modes"])
        root.addLayout(self.form)

        note = QLabel(
            "Discrete viscous damping defined on Link elements and Joint Springs "
            "is always included automatically, even when structural damping is set to None (Undamped)."
        )
        note.setWordWrap(True)
        root.addWidget(note)

        footer = QHBoxLayout()
        footer.addStretch()
        btn_ok = QPushButton("OK")
        btn_ok.setObjectName("primary")
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setObjectName("secondary")
        btn_ok.clicked.connect(self.accept)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_ok)
        footer.addWidget(btn_cancel)
        root.addLayout(footer)


class TimeHistoryIntegrationDialog(QDialog):
    """Focused popup dialog for Time Integration, stepping tail, output stride, and monitoring."""

    def __init__(self, parent, widgets: dict, opensees: bool):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Time Integration & Output Options")
        self.setMinimumWidth(460)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        grp_int = QGroupBox("Numerical Time Integration")
        self.int_form = QFormLayout(grp_int)
        self.int_form.setVerticalSpacing(10)
        self.int_form.setHorizontalSpacing(14)
        self.int_form.addRow("Integrator", widgets["integrator"])
        self.int_form.addRow("Newmark \u03b3", widgets["gamma"])
        self.int_form.addRow("Newmark \u03b2", widgets["beta"])
        self.int_form.addRow("HHT \u03b1", widgets["alpha"])
        root.addWidget(grp_int)

        grp_out = QGroupBox("Stepping & Recorded Output")
        self.out_form = QFormLayout(grp_out)
        self.out_form.setVerticalSpacing(10)
        self.out_form.setHorizontalSpacing(14)
        self.out_form.addRow("Free vibration tail (s)", widgets["tail"])
        self.out_form.addRow("Pre-shaking settle buffer (s)", widgets["settle"])
        self.out_form.addRow("Record time series every N steps", widgets["stride"])
        root.addWidget(grp_out)

        self.grp_mon = QGroupBox("Response & Drift Monitoring (OpenSees)")
        self.mon_form = QFormLayout(self.grp_mon)
        self.mon_form.setVerticalSpacing(10)
        self.mon_form.setHorizontalSpacing(14)
        self.mon_form.addRow("Monitored joint", widgets["node"])
        self.mon_form.addRow("Monitored DOF", widgets["dof"])
        self.mon_form.addRow(widgets["collapse"])
        self.mon_form.addRow("Drift ratio (0.10 = 10%)", widgets["limit"])
        self.grp_mon.setVisible(bool(opensees))
        root.addWidget(self.grp_mon)

        footer = QHBoxLayout()
        footer.addStretch()
        btn_ok = QPushButton("OK")
        btn_ok.setObjectName("primary")
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setObjectName("secondary")
        btn_ok.clicked.connect(self.accept)
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_ok)
        footer.addWidget(btn_cancel)
        root.addLayout(footer)


class TimeHistoryPanel(QGroupBox):
    def __init__(self, model, case):
        self.opensees = bool(is_opensees(model))
        super().__init__("Time History Direct Integration")
        self.model = model
        self._init_conditions = list(getattr(case, "th_initial_conditions", []) or [])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)

        def make_combo(options, selected):
            w = QComboBox()
            w.addItems(options)
            w.setCurrentText(str(selected))
            return w

        def make_number(value, maximum=1e7, auto=False, minimum=0.0):
            w = QDoubleSpinBox()
            w.setDecimals(8)
            w.setRange(minimum, maximum)
            w.setStepType(QAbstractSpinBox.StepType.AdaptiveDecimalStepType)
            w.setValue(float(value or 0))
            if auto:
                w.setSpecialValueText("Auto")
            return w

        # Core setup & time stepping in a clean 2-column grid
        init_subtype = case.th_subtype if self.opensees else "Linear"
        self.subtype = make_combo(["Nonlinear", "Linear"], init_subtype)
        if not self.opensees:
            self.subtype.setCurrentText("Linear")
            self.subtype.model().item(0).setEnabled(False)
            self.subtype.setToolTip("Nonlinear Time History requires the OpenSees analysis engine.")
        self.mass = make_combo(list(getattr(model, "mass_sources", {})) or ["Default"], case.mass_source)
        self.dt = make_number(case.th_dt, auto=True)
        self.duration = make_number(case.th_duration, auto=True)

        core_grid = QGridLayout()
        core_grid.setHorizontalSpacing(14)
        core_grid.setVerticalSpacing(10)
        core_grid.addWidget(QLabel("Analysis subtype"), 0, 0)
        core_grid.addWidget(self.subtype, 0, 1)
        core_grid.addWidget(QLabel("Mass source"), 0, 2)
        core_grid.addWidget(self.mass, 0, 3)
        core_grid.addWidget(QLabel("Time step \u0394t (s)"), 1, 0)
        core_grid.addWidget(self.dt, 1, 1)
        core_grid.addWidget(QLabel("Duration (s)"), 1, 2)
        core_grid.addWidget(self.duration, 1, 3)
        core_grid.setColumnStretch(1, 1)
        core_grid.setColumnStretch(3, 1)
        layout.addLayout(core_grid)

        # Initial state controls
        init_form = QFormLayout()
        init_form.setVerticalSpacing(8)
        init_form.setHorizontalSpacing(14)
        self.init_mode = make_combo(
            ["Hold (Keep Preload)", "Release at t = 0 (Free Vibration / Pluck)"],
            "Release at t = 0 (Free Vibration / Pluck)"
            if getattr(case, "th_initial_load_mode", "Hold") == "Release"
            else "Hold (Keep Preload)",
        )
        self.init_mode.setToolTip(
            "When continuing from a static load case: Hold freezes preload forces (e.g. gravity); "
            "Release removes the static loads at t = 0\u207a so the structure vibrates freely from its deformed shape."
        )
        init_form.addRow("Initial static load action", self.init_mode)

        ic_row = QHBoxLayout()
        ic_row.setSpacing(10)
        self.btn_init_conds = QPushButton("Initial Joint Conditions (u\u2080, v\u2080)...")
        self.btn_init_conds.clicked.connect(self._edit_initial_conditions)
        self.lbl_init_conds = QLabel("")
        ic_row.addWidget(self.btn_init_conds)
        ic_row.addWidget(self.lbl_init_conds)
        ic_row.addStretch()
        init_form.addRow("Direct initial state", ic_row)
        self._refresh_ic_label()
        layout.addLayout(init_form)

        # Excitations tabbed view (spacious unclipped tables)
        self.excitation_tabs = QTabWidget()

        pat_tab = QWidget()
        pat_lay = QVBoxLayout(pat_tab)
        pat_lay.setContentsMargins(10, 10, 10, 10)
        pat_lay.setSpacing(8)
        self.pattern_table = QTableWidget(0, 4)
        self.pattern_table.setHorizontalHeaderLabels([
            "Load Pattern",
            "Time Function",
            "Scale Factor",
            "Arrival Time (s)",
        ])
        _configure_compact_table(self.pattern_table, min_height=165)
        pat_lay.addWidget(self.pattern_table)
        prow = QHBoxLayout()
        prow.setSpacing(8)
        add_pat = QPushButton("Add load pattern")
        del_pat = QPushButton("Remove load pattern")
        del_pat.setObjectName("danger")
        prow.addStretch()
        prow.addWidget(add_pat)
        prow.addWidget(del_pat)
        pat_lay.addLayout(prow)
        add_pat.clicked.connect(lambda: self.add_pattern_load())
        del_pat.clicked.connect(self._remove_pattern_load)

        gm_tab = QWidget()
        gm_lay = QVBoxLayout(gm_tab)
        gm_lay.setContentsMargins(10, 10, 10, 10)
        gm_lay.setSpacing(8)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([
            "Direction",
            "Acceleration function",
            f"Scale factor ({unit_registry.acceleration_unit})",
        ])
        _configure_compact_table(self.table, min_height=165)
        gm_lay.addWidget(self.table)
        row = QHBoxLayout()
        row.setSpacing(8)
        add = QPushButton("Add motion")
        delete = QPushButton("Remove motion")
        delete.setObjectName("danger")
        row.addStretch()
        row.addWidget(add)
        row.addWidget(delete)
        gm_lay.addLayout(row)
        add.clicked.connect(lambda: self.add())
        delete.clicked.connect(self._remove_motion)

        self.excitation_tabs.addTab(pat_tab, "Dynamic Load Patterns (0)")
        self.excitation_tabs.addTab(gm_tab, "Ground Acceleration (0)")
        layout.addWidget(self.excitation_tabs)

        for pat, fn, sc, arr in normalize_th_pattern_loads(getattr(case, "th_pattern_loads", [])):
            self.add_pattern_load(pat, fn, sc, arr)
        for d, f, s in normalize_th_loads(case.th_loads):
            self.add(d, f, s)
        self._refresh_excitation_tab_titles()
        if self.table.rowCount() > 0 and self.pattern_table.rowCount() == 0:
            self.excitation_tabs.setCurrentIndex(1)
        else:
            self.excitation_tabs.setCurrentIndex(0)

        # Build popup-hosted widgets (kept directly as attributes on self for full API/test parity)
        self.tail = make_number(case.th_free_vib_tail)
        self.settle = make_number(getattr(case, "th_settle_buffer_s", 0.0))
        self.settle.setToolTip(
            "Optional zero-acceleration interval integrated before this record when continuing from another Time History case."
        )
        self.integrator = make_combo(["Newmark", "HHT"], case.th_integrator)
        self.gamma = make_number(case.th_gamma, 2.0, minimum=0.000001)
        self.beta = make_number(case.th_beta, 2.0, minimum=0.000001)
        self.alpha = make_number(case.th_alpha, 1.0, minimum=2 / 3)

        init_damp_choice = case.th_damping_mode
        if (
            init_damp_choice == "Rayleigh"
            and not case.th_rayleigh_override
            and float(case.th_zeta or 0.0) == 0.0
        ):
            init_damp_choice = "None (Undamped)"
        self.damping = make_combo(["Rayleigh", "Modal", "None (Undamped)"], init_damp_choice)
        self.zeta = make_number(case.th_zeta, 1.0)
        self.stiffness = make_combo(["Subtype default", "Committed", "Initial"], case._th_stiffness)
        self.t1 = make_number(case.th_t1, auto=True)
        self.t2 = make_number(case.th_t2, auto=True)
        self.raw = QCheckBox("Use Rayleigh coefficients directly")
        self.raw.setChecked(case.th_rayleigh_override)
        self.am = make_number(case.th_alpha_m)
        self.bk = make_number(case.th_beta_k)
        self.modes = QSpinBox()
        self.modes.setRange(1, 999)
        self.modes.setValue(case.num_modes)

        self.node = make_combo(["None", *map(str, getattr(model, "nodes", {}))], case.disp_control_node_id)
        self.dof = make_combo(["U1", "U2", "U3", "R1", "R2", "R3"], case.disp_control_dof)
        self.collapse = QCheckBox("Stop at monitored or interstory drift limit")
        self.collapse.setChecked(case.th_collapse_drift_limit is not None)
        self.limit = make_number(case.th_collapse_drift_limit or 0.1, 10.0, minimum=1e-8)
        self.stride = QSpinBox()
        self.stride.setRange(1, 1000000)
        self.stride.setValue(case.th_output_stride)

        self._damping_dlg = TimeHistoryDampingDialog(
            self,
            {
                "damping": self.damping,
                "zeta": self.zeta,
                "stiffness": self.stiffness,
                "t1": self.t1,
                "t2": self.t2,
                "raw": self.raw,
                "am": self.am,
                "bk": self.bk,
                "modes": self.modes,
            },
        )
        self._integration_dlg = TimeHistoryIntegrationDialog(
            self,
            {
                "integrator": self.integrator,
                "gamma": self.gamma,
                "beta": self.beta,
                "alpha": self.alpha,
                "tail": self.tail,
                "settle": self.settle,
                "stride": self.stride,
                "node": self.node,
                "dof": self.dof,
                "collapse": self.collapse,
                "limit": self.limit,
            },
            opensees=self.opensees,
        )

        # Compact parameter summary rows with Modify/Show... buttons
        opts_form = QFormLayout()
        opts_form.setVerticalSpacing(8)
        opts_form.setHorizontalSpacing(14)

        damp_row = QHBoxLayout()
        damp_row.setSpacing(10)
        self.lbl_damping_summary = QLabel("")
        self.lbl_damping_summary.setWordWrap(True)
        self.btn_damping = QPushButton("Modify/Show...")
        self.btn_damping.clicked.connect(self._open_damping_dialog)
        damp_row.addWidget(self.lbl_damping_summary, 1)
        damp_row.addWidget(self.btn_damping)
        opts_form.addRow("Damping", damp_row)

        int_row = QHBoxLayout()
        int_row.setSpacing(10)
        self.lbl_integration_summary = QLabel("")
        self.lbl_integration_summary.setWordWrap(True)
        self.btn_integration = QPushButton("Modify/Show...")
        self.btn_integration.clicked.connect(self._open_integration_dialog)
        int_row.addWidget(self.lbl_integration_summary, 1)
        int_row.addWidget(self.btn_integration)
        opts_form.addRow("Integration & Output", int_row)

        layout.addLayout(opts_form)

        for w in (self.subtype, self.damping, self.integrator, self.stiffness, self.node, self.dof):
            w.currentTextChanged.connect(self.sync)
        self.raw.toggled.connect(self.sync)
        self.collapse.toggled.connect(self.sync)
        for spin in (self.zeta, self.t1, self.t2, self.am, self.bk, self.modes,
                     self.gamma, self.beta, self.alpha, self.tail, self.settle, self.stride, self.limit):
            spin.valueChanged.connect(self._refresh_summaries)
        self.sync()

    def _refresh_excitation_tab_titles(self):
        if hasattr(self, "excitation_tabs"):
            self.excitation_tabs.setTabText(0, f"Dynamic Load Patterns ({self.pattern_table.rowCount()})")
            self.excitation_tabs.setTabText(1, f"Ground Acceleration ({self.table.rowCount()})")

    def _remove_motion(self):
        r = self.table.currentRow()
        if r >= 0:
            self.table.removeRow(r)
            self._refresh_excitation_tab_titles()

    def _remove_pattern_load(self):
        r = self.pattern_table.currentRow()
        if r >= 0:
            self.pattern_table.removeRow(r)
            self._refresh_excitation_tab_titles()

    def _open_damping_dialog(self):
        snap = (
            self.damping.currentText(),
            self.zeta.value(),
            self.stiffness.currentText(),
            self.t1.value(),
            self.t2.value(),
            self.raw.isChecked(),
            self.am.value(),
            self.bk.value(),
            self.modes.value(),
        )
        self.sync()
        if not self._damping_dlg.exec():
            self.damping.setCurrentText(snap[0])
            self.zeta.setValue(snap[1])
            self.stiffness.setCurrentText(snap[2])
            self.t1.setValue(snap[3])
            self.t2.setValue(snap[4])
            self.raw.setChecked(snap[5])
            self.am.setValue(snap[6])
            self.bk.setValue(snap[7])
            self.modes.setValue(snap[8])
        self.sync()

    def _open_integration_dialog(self):
        snap = (
            self.integrator.currentText(),
            self.gamma.value(),
            self.beta.value(),
            self.alpha.value(),
            self.tail.value(),
            self.settle.value(),
            self.stride.value(),
            self.node.currentText(),
            self.dof.currentText(),
            self.collapse.isChecked(),
            self.limit.value(),
        )
        self.sync()
        if not self._integration_dlg.exec():
            self.integrator.setCurrentText(snap[0])
            self.gamma.setValue(snap[1])
            self.beta.setValue(snap[2])
            self.alpha.setValue(snap[3])
            self.tail.setValue(snap[4])
            self.settle.setValue(snap[5])
            self.stride.setValue(snap[6])
            self.node.setCurrentText(snap[7])
            self.dof.setCurrentText(snap[8])
            self.collapse.setChecked(snap[9])
            self.limit.setValue(snap[10])
        self.sync()

    def _refresh_summaries(self, *_):
        damp_choice = self.damping.currentText()
        if damp_choice == "None (Undamped)":
            d_txt = "None (Undamped)"
        elif damp_choice == "Modal":
            d_txt = f"Modal (\u03b6 = {self.zeta.value():g}, {self.modes.value()} modes)"
        elif self.raw.isChecked():
            d_txt = f"Rayleigh (\u03b1M = {self.am.value():g}, \u03b2K = {self.bk.value():g})"
        else:
            t1_s = "Auto" if self.t1.value() == 0.0 else f"{self.t1.value():g} s"
            t2_s = "Auto" if self.t2.value() == 0.0 else f"{self.t2.value():g} s"
            d_txt = f"Rayleigh (\u03b6 = {self.zeta.value():g}, T\u2081={t1_s}, T\u2082={t2_s})"
        self.lbl_damping_summary.setText(d_txt)

        if self.integrator.currentText() == "Newmark":
            i_parts = [f"Newmark (\u03b3={self.gamma.value():g}, \u03b2={self.beta.value():g})"]
        else:
            i_parts = [f"HHT (\u03b1={self.alpha.value():g})"]
        if self.tail.value() > 0.0:
            i_parts.append(f"Tail {self.tail.value():g} s")
        if self.stride.value() > 1:
            i_parts.append(f"Every {self.stride.value()} steps")
        if self.opensees and self.collapse.isChecked():
            i_parts.append(f"Drift limit {self.limit.value():g}")
        self.lbl_integration_summary.setText(" \u00b7 ".join(i_parts))

    def _refresh_ic_label(self):
        n = len(self._init_conditions)
        self.lbl_init_conds.setText(f"{n} joint DOF{'s' if n != 1 else ''} set" if n else "None")

    def _edit_initial_conditions(self):
        dlg = InitialConditionsDialog(self.model, self._init_conditions, self)
        if dlg.exec():
            self._init_conditions = dlg.result_rows
            self._refresh_ic_label()

    def add(self, d=None, f=None, s=1.0):
        t = self.table
        r = t.rowCount()
        if r >= 3:
            return
        dirs = ["U1", "U2", "U3"]
        used = {t.cellWidget(i, 0).currentText() for i in range(r)}
        direction = QComboBox()
        direction.setMinimumHeight(28)
        direction.addItems(dirs)
        direction.setCurrentText(d or next(i for i in dirs if i not in used))
        function = QComboBox()
        function.setMinimumHeight(28)
        function.addItems(list(getattr(self.model, "th_functions", {})))
        if f:
            function.setCurrentText(f)
        t.insertRow(r)
        t.setRowHeight(r, 40)
        t.setCellWidget(r, 0, direction)
        t.setCellWidget(r, 1, function)
        t.setItem(r, 2, QTableWidgetItem(str(unit_registry.to_display_acceleration(s))))
        self._refresh_excitation_tab_titles()

    def add_pattern_load(self, pat=None, func=None, scale=1.0, arrival=0.0):
        t = self.pattern_table
        r = t.rowCount()
        cmb_pat = QComboBox()
        cmb_pat.setMinimumHeight(28)
        pats = list(getattr(self.model, "load_patterns", {}).keys())
        cmb_pat.addItems(pats)
        if pat:
            cmb_pat.setCurrentText(pat)
        cmb_func = QComboBox()
        cmb_func.setMinimumHeight(28)
        cmb_func.addItems(list(getattr(self.model, "th_functions", {}).keys()))
        if func:
            cmb_func.setCurrentText(func)
        t.insertRow(r)
        t.setRowHeight(r, 40)
        t.setCellWidget(r, 0, cmb_pat)
        t.setCellWidget(r, 1, cmb_func)
        t.setItem(r, 2, QTableWidgetItem(f"{float(scale):g}"))
        t.setItem(r, 3, QTableWidgetItem(f"{float(arrival):g}"))
        self._refresh_excitation_tab_titles()

    def sync(self, *_):
        linear = (not self.opensees) or self.subtype.currentText() == "Linear"
        if not linear and self.damping.currentText() == "Modal":
            self.damping.setCurrentText("Rayleigh")
        self.damping.model().item(1).setEnabled(linear)
        damp_choice = self.damping.currentText()
        ray = damp_choice == "Rayleigh"
        modal = damp_choice == "Modal"
        undamped = damp_choice == "None (Undamped)"
        self.modes.setEnabled(modal)
        self.stiffness.setEnabled(ray and self.opensees)
        self.raw.setEnabled(ray)
        for w in (self.t1, self.t2):
            w.setEnabled(ray and not self.raw.isChecked())
        for w in (self.am, self.bk):
            w.setEnabled(ray and self.raw.isChecked())
        self.zeta.setEnabled((not undamped) and (not ray or not self.raw.isChecked()))

        # Keep popup forms clean by showing only relevant rows
        df = self._damping_dlg.form
        df.setRowVisible(self.zeta, (not undamped) and (not ray or not self.raw.isChecked()))
        df.setRowVisible(self.stiffness, ray and self.opensees)
        df.setRowVisible(self.t1, ray and not self.raw.isChecked())
        df.setRowVisible(self.t2, ray and not self.raw.isChecked())
        df.setRowVisible(self.raw, ray)
        df.setRowVisible(self.am, ray and self.raw.isChecked())
        df.setRowVisible(self.bk, ray and self.raw.isChecked())
        df.setRowVisible(self.modes, modal)

        newmark = self.integrator.currentText() == "Newmark"
        self.gamma.setEnabled(newmark)
        self.beta.setEnabled(newmark)
        self.alpha.setEnabled(not newmark)
        inf = self._integration_dlg.int_form
        inf.setRowVisible(self.gamma, newmark)
        inf.setRowVisible(self.beta, newmark)
        inf.setRowVisible(self.alpha, not newmark)

        self.settle.setEnabled(self.opensees and not linear)
        self._integration_dlg.out_form.setRowVisible(self.settle, self.opensees and not linear)
        self.collapse.setEnabled(self.opensees)
        self.limit.setEnabled(self.opensees and self.collapse.isChecked())
        self.node.setEnabled(self.opensees)
        self.dof.setEnabled(self.opensees)
        self._integration_dlg.grp_mon.setVisible(self.opensees)
        self._refresh_summaries()

    def save(self, case):
        rows = []
        for i in range(self.table.rowCount()):
            rows.append((
                self.table.cellWidget(i, 0).currentText(),
                self.table.cellWidget(i, 1).currentText(),
                unit_registry.from_display_acceleration(float(self.table.item(i, 2).text())),
            ))
        pat_rows = []
        for i in range(self.pattern_table.rowCount()):
            pat_rows.append((
                self.pattern_table.cellWidget(i, 0).currentText(),
                self.pattern_table.cellWidget(i, 1).currentText(),
                float(self.pattern_table.item(i, 2).text() or 1.0),
                float(self.pattern_table.item(i, 3).text() or 0.0),
            ))
        init_mode = "Release" if self.init_mode.currentIndex() == 1 else "Hold"
        has_released = bool(getattr(case, "continue_from_case", None) and init_mode == "Release")
        if not rows and not pat_rows and not self._init_conditions and not has_released:
            raise ValueError(
                "Add at least one ground motion, dynamic load pattern, initial joint condition, "
                "or released static preload."
            )
        case.th_loads = normalize_th_loads(rows)
        case.th_pattern_loads = normalize_th_pattern_loads(pat_rows)
        case.th_initial_load_mode = init_mode
        case.th_initial_conditions = normalize_th_initial_conditions(self._init_conditions)
        case.th_subtype = self.subtype.currentText() if self.opensees else "Linear"
        case.mass_source = self.mass.currentText()
        if case.th_subtype == "Linear" and case.continue_from_case:
            pred = getattr(self.model, "load_cases", {}).get(case.continue_from_case)
            if pred is None or getattr(pred, "case_type", None) != "Linear Static":
                case.continue_from_case = None
        case.th_integrator = self.integrator.currentText()
        damp_choice = self.damping.currentText()
        if damp_choice == "None (Undamped)":
            case.th_damping_mode = "Rayleigh"
            case.th_rayleigh_override = False
            case.th_zeta = 0.0
            case.th_alpha_m = 0.0
            case.th_beta_k = 0.0
        else:
            case.th_damping_mode = damp_choice
            case.th_rayleigh_override = self.raw.isChecked()
            case.th_zeta = self.zeta.value()
            case.th_alpha_m = self.am.value()
            case.th_beta_k = self.bk.value()
        case.th_rayleigh_stiffness = self.stiffness.currentText() if self.stiffness.currentIndex() else None
        for key, w in (
            ("dt", self.dt), ("duration", self.duration), ("free_vib_tail", self.tail),
            ("settle_buffer_s", self.settle), ("gamma", self.gamma),
            ("beta", self.beta), ("alpha", self.alpha), ("t1", self.t1), ("t2", self.t2),
            ("output_stride", self.stride),
        ):
            setattr(case, "th_" + key, w.value())
        case.th_collapse_drift_limit = (
            self.limit.value() if (self.opensees and self.collapse.isChecked()) else None
        )
        case.num_modes = self.modes.value()
        case.disp_control_node_id = (
            int(self.node.currentText()) if (self.opensees and self.node.currentIndex() > 0) else None
        )
        case.disp_control_dof = self.dof.currentText()
