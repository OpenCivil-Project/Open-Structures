"""Dark-mode Ground-Motion Elastic Response Spectrum Calculator dialog."""

import glob
import json
import math
import os

import numpy as np
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.dialogs.response_spectrum_dialog import flat_scroll
from app.ui.fit_to_screen import fit_to_screen
from app.ui.function_plot import FunctionPlot
from app.ui.theme import (
    COLORS,
    SIZES,
    apply_dialog_style,
    off_theme_changed,
    on_theme_changed,
)
from core.spectrum.ground_motion_spectrum import (
    compute_elastic_response_spectrum,
    evaluate_modal_spectrum_lookup,
    read_ground_motion_file,
    write_modal_lookup_csv,
    write_spectrum_csv,
)


def _form(group):
    """Consistent form layout matching ResponseSpectrumDialog / TimeHistoryFunctionDialog."""
    f = QFormLayout(group)
    f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    return f


class _ModeLookupTable(QTableWidget):
    """Summary table that supports removing selected mode rows with Delete / Backspace."""

    deleteRequested = pyqtSignal()

    def keyPressEvent(self, event):
        if (
            self.state() != QAbstractItemView.State.EditingState
            and event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
        ):
            self.deleteRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


def discover_modal_periods(model):
    """Discover active modal periods [(label, T_s), ...] and a human-readable source name.

    Checks in order:
      1. `model.results` if it is a Modal Analysis result with `tables.periods`.
      2. `model.active_modal_results_path` on disk.
      3. `model.valid_result_paths` or sibling `{base}_*_results.json` files on disk.
    """
    if model is None:
        return [], ""

    def _extract_from_dict(res, fallback_name="MODAL"):
        if not isinstance(res, dict):
            return None
        info = res.get("info") or {}
        if info.get("type") != "Modal Analysis":
            return None
        if res.get("status") not in (None, "SUCCESS"):
            return None
        periods_tbl = (res.get("tables") or {}).get("periods") or []
        extracted = []
        for row in periods_tbl:
            try:
                t_val = float(row["T"])
                m_idx = int(row["mode"])
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(t_val) and t_val >= 0.0:
                extracted.append((f"Mode {m_idx}", t_val))
        if not extracted:
            return None
        case_name = info.get("case_name") or fallback_name
        return extracted, case_name

    cur_hit = _extract_from_dict(getattr(model, "results", None))
    if cur_hit is not None:
        return cur_hit

    candidates = []
    active_path = getattr(model, "active_modal_results_path", None)
    if active_path and os.path.exists(active_path):
        candidates.append(active_path)
    for p in getattr(model, "valid_result_paths", []) or []:
        if p and os.path.exists(p) and p not in candidates:
            candidates.append(p)
    file_path = getattr(model, "file_path", None)
    if file_path:
        base = os.path.splitext(file_path)[0]
        for p in sorted(glob.glob(f"{base}_*_results.json")):
            if p not in candidates:
                candidates.append(p)

    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as stream:
                data = json.load(stream)
            stem = os.path.basename(path).replace("_results.json", "")
            hit = _extract_from_dict(data, fallback_name=stem)
            if hit is not None:
                return hit
        except Exception:
            continue

    return [], ""


def parse_manual_periods(text):
    """Parse comma/semicolon/whitespace-separated period values (in seconds)."""
    if not text or not str(text).strip():
        return []
    cleaned = str(text).replace(";", ",").replace("\n", ",")
    periods = []
    for chunk in cleaned.split(","):
        for token in chunk.split():
            val = float(token)
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"Period '{token}' must be a finite non-negative number.")
            periods.append(val)
    return periods


class GroundMotionSpectrumDialog(QDialog):
    """Compute elastic SDOF response spectra from ground motion records with modal period lookup."""

    QUANTITY_SA = "Pseudo-Acceleration Sa (g)"
    QUANTITY_SV = "Pseudo-Velocity Sv (m/s)"
    QUANTITY_SD = "Spectral Displacement Sd (m)"

    UNIT_MS2 = "m/s\u00b2 (SI)"
    UNIT_G = "g (9.80665 m/s\u00b2)"

    NO_MODAL_HINT = (
        "No modal results found — run Modal Analysis once, unlock the model, "
        "and come back (or switch to Manual Periods)."
    )

    def __init__(self, model=None, parent=None, *, initial_function=None, th_functions=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.model = model
        self._th_functions = dict(
            th_functions if th_functions is not None else getattr(model, "th_functions", {}) or {}
        )
        self._custom_record = None  # {"name": str, "values": ndarray, "dt": float}
        self._pulled_modal_pool = []  # full [(label, T_s), ...] from modal results
        self._deleted_mode_labels = set()  # orig labels removed via Del / Remove until next Pull
        self._custom_mode_labels = {}  # {orig_label: custom_label} edited by user in table
        self._modal_source_name = ""
        self._last_spectrum = None
        self._last_lookup = []
        self._marker_artists = []

        self.setWindowTitle("Ground Motion Elastic Response Spectrum Calculator")
        fit_to_screen(self, 1180, 720, 900, 540)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.timeout.connect(self.compute_and_update)

        self._build_ui()
        self._populate_th_functions(initial_function=initial_function)
        self.pull_modal_periods(recompute=False, user_initiated=False)
        self.compute_and_update()

        on_theme_changed(self._on_theme_changed)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(12)

        body = QHBoxLayout()
        body.setSpacing(18)
        root.addLayout(body, stretch=1)

        # ---- Left scrollable settings column (matches ResponseSpectrumDialog) ----
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(360)
        scroll.setMaximumWidth(425)
        settings = QWidget()
        left = QVBoxLayout(settings)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(10)
        scroll.setWidget(settings)
        flat_scroll(scroll, settings)
        body.addWidget(scroll)

        # Group 1: Ground Motion Input
        grp_gm = QGroupBox("Ground Motion Input")
        f_gm = _form(grp_gm)

        h_src = QHBoxLayout()
        self.combo_th_func = QComboBox()
        self.combo_th_func.currentIndexChanged.connect(self._schedule_recompute)
        h_src.addWidget(self.combo_th_func, 1)

        self.btn_import_file = QPushButton("Import File...")
        self.btn_import_file.setObjectName("secondary")
        self.btn_import_file.setToolTip("Load a 1-col or 2-col accelerogram (.inp, .txt, .dat, .csv).")
        self.btn_import_file.clicked.connect(self._on_import_file)
        h_src.addWidget(self.btn_import_file)
        f_gm.addRow("Record:", h_src)

        self.combo_input_unit = QComboBox()
        self.combo_input_unit.addItems([self.UNIT_MS2, self.UNIT_G])
        self.combo_input_unit.currentIndexChanged.connect(self._schedule_recompute)
        f_gm.addRow("Input Units:", self.combo_input_unit)

        self.spin_scale = QDoubleSpinBox()
        self.spin_scale.setDecimals(6)
        self.spin_scale.setRange(0.000001, 1e6)
        self.spin_scale.setValue(1.0)
        self.spin_scale.setKeyboardTracking(False)
        self.spin_scale.valueChanged.connect(self._schedule_recompute)
        f_gm.addRow("Scale Factor:", self.spin_scale)

        self.lbl_gm_info = QLabel("No ground motion selected.")
        self.lbl_gm_info.setObjectName("hint")
        self.lbl_gm_info.setWordWrap(True)
        f_gm.addRow("", self.lbl_gm_info)
        left.addWidget(grp_gm)

        # Group 2: Spectrum Parameters
        grp_params = QGroupBox("Spectrum Parameters")
        f_par = _form(grp_params)

        self.spin_damping_pct = QDoubleSpinBox()
        self.spin_damping_pct.setDecimals(2)
        self.spin_damping_pct.setRange(0.0, 99.0)
        self.spin_damping_pct.setSingleStep(0.5)
        self.spin_damping_pct.setSuffix(" %")
        self.spin_damping_pct.setValue(5.0)
        self.spin_damping_pct.setKeyboardTracking(False)
        self.spin_damping_pct.valueChanged.connect(self._schedule_recompute)
        f_par.addRow("Damping Ratio (\u03be):", self.spin_damping_pct)

        self.spin_t_min = QDoubleSpinBox()
        self.spin_t_min.setDecimals(4)
        self.spin_t_min.setRange(0.001, 20.0)
        self.spin_t_min.setSingleStep(0.01)
        self.spin_t_min.setSuffix(" s")
        self.spin_t_min.setValue(0.01)
        self.spin_t_min.setKeyboardTracking(False)
        self.spin_t_min.valueChanged.connect(self._schedule_recompute)
        f_par.addRow("T_min:", self.spin_t_min)

        self.spin_t_max = QDoubleSpinBox()
        self.spin_t_max.setDecimals(3)
        self.spin_t_max.setRange(0.05, 30.0)
        self.spin_t_max.setSingleStep(0.5)
        self.spin_t_max.setSuffix(" s")
        self.spin_t_max.setValue(4.0)
        self.spin_t_max.setKeyboardTracking(False)
        self.spin_t_max.valueChanged.connect(self._schedule_recompute)
        f_par.addRow("T_max:", self.spin_t_max)

        self.spin_dt_step = QDoubleSpinBox()
        self.spin_dt_step.setDecimals(4)
        self.spin_dt_step.setRange(0.001, 2.0)
        self.spin_dt_step.setSingleStep(0.005)
        self.spin_dt_step.setSuffix(" s")
        self.spin_dt_step.setValue(0.01)
        self.spin_dt_step.setKeyboardTracking(False)
        self.spin_dt_step.valueChanged.connect(self._schedule_recompute)
        f_par.addRow("Period Step (dT):", self.spin_dt_step)

        self.combo_quantity = QComboBox()
        self.combo_quantity.addItems([self.QUANTITY_SA, self.QUANTITY_SV, self.QUANTITY_SD])
        self.combo_quantity.currentIndexChanged.connect(self._redraw_from_cached)
        f_par.addRow("Output Quantity:", self.combo_quantity)

        lbl_zero_note = QLabel("T = 0.0 s (PGA) is included automatically.")
        lbl_zero_note.setObjectName("hint")
        f_par.addRow("", lbl_zero_note)

        self.btn_compute = QPushButton("Compute Spectrum")
        self.btn_compute.setObjectName("primary")
        self.btn_compute.clicked.connect(self.compute_and_update)
        f_par.addRow("", self.btn_compute)
        left.addWidget(grp_params)

        # Group 3: Modal Period Lookup
        grp_modal = QGroupBox("Modal Period Lookup")
        v_mod = QVBoxLayout(grp_modal)
        v_mod.setSpacing(6)

        h_mode_src = QHBoxLayout()
        self.rb_modal_auto = QRadioButton("Active Modal Analysis")
        self.rb_modal_manual = QRadioButton("Manual Periods")
        self.rb_modal_auto.setChecked(True)
        bg = QButtonGroup(self)
        bg.addButton(self.rb_modal_auto)
        bg.addButton(self.rb_modal_manual)
        self.rb_modal_auto.toggled.connect(self._on_lookup_mode_toggled)
        h_mode_src.addWidget(self.rb_modal_auto)
        h_mode_src.addWidget(self.rb_modal_manual)
        v_mod.addLayout(h_mode_src)

        h_disp = QHBoxLayout()
        h_disp.addWidget(QLabel("Max Modes:"))
        self.spin_max_modes = QSpinBox()
        self.spin_max_modes.setRange(1, 50)
        self.spin_max_modes.setValue(4)
        self.spin_max_modes.setFixedWidth(64)
        self.spin_max_modes.setToolTip("Number of modal periods to display from the active modal run.")
        self.spin_max_modes.valueChanged.connect(self._on_mode_display_changed)
        h_disp.addWidget(self.spin_max_modes)

        self.chk_plot_modes = QCheckBox("Plot on curve")
        self.chk_plot_modes.setChecked(True)
        self.chk_plot_modes.setToolTip("Show subtle markers on the spectrum curve at the listed periods.")
        self.chk_plot_modes.toggled.connect(self._on_plot_modes_toggled)
        h_disp.addWidget(self.chk_plot_modes)

        self.chk_show_labels = QCheckBox("Show labels")
        self.chk_show_labels.setChecked(True)
        self.chk_show_labels.setToolTip("Show or hide mode labels (Mode 1, Mode 2, ...) next to plotted points.")
        self.chk_show_labels.toggled.connect(self._redraw_from_cached)
        h_disp.addWidget(self.chk_show_labels)
        h_disp.addStretch(1)
        v_mod.addLayout(h_disp)

        h_pull = QHBoxLayout()
        self.btn_refresh_modal = QPushButton("Pull Modal Periods")
        self.btn_refresh_modal.setObjectName("secondary")
        self.btn_refresh_modal.setToolTip("Reload all modal periods from the latest Modal Analysis results.")
        self.btn_refresh_modal.clicked.connect(
            lambda: self.pull_modal_periods(recompute=True, user_initiated=True)
        )
        h_pull.addWidget(self.btn_refresh_modal)

        self.btn_remove_mode = QPushButton("Remove Selected")
        self.btn_remove_mode.setObjectName("secondary")
        self.btn_remove_mode.setToolTip("Delete selected mode row(s) from the table and plot (Del key).")
        self.btn_remove_mode.clicked.connect(self.remove_selected_modes)
        h_pull.addWidget(self.btn_remove_mode)
        v_mod.addLayout(h_pull)

        self.lbl_modal_source = QLabel("")
        self.lbl_modal_source.setObjectName("hint")
        self.lbl_modal_source.setWordWrap(True)
        v_mod.addWidget(self.lbl_modal_source)

        self.edit_manual_periods = QLineEdit()
        self.edit_manual_periods.setPlaceholderText("Comma-separated T (s), e.g. 0.85, 0.28, 0.16, 0.11")
        self.edit_manual_periods.setEnabled(False)
        self.edit_manual_periods.textChanged.connect(self._on_manual_text_changed)
        v_mod.addWidget(self.edit_manual_periods)

        self.table_lookup = _ModeLookupTable(0, 4)
        self.table_lookup.setHorizontalHeaderLabels(["Mode", "T (s)", "f (Hz)", "Sa (g)"])
        self.table_lookup.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_lookup.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table_lookup.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        self.table_lookup.setAlternatingRowColors(True)
        self.table_lookup.verticalHeader().setVisible(False)
        self.table_lookup.setToolTip(
            "Double-click the Mode column to rename any label (blank hides that label), "
            "or press Delete to remove selected row(s)."
        )
        hdr = self.table_lookup.horizontalHeader()
        for col in range(4):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        self.table_lookup.setMinimumHeight(145)
        self.table_lookup.deleteRequested.connect(self.remove_selected_modes)
        self.table_lookup.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.table_lookup.itemChanged.connect(self._on_lookup_item_changed)
        v_mod.addWidget(self.table_lookup, 1)

        left.addWidget(grp_modal, 1)

        # ---- Right plot column (consistent with ResponseSpectrumDialog / SpectrumDialogBase) ----
        self.plot = FunctionPlot(self)
        self.plot.set_cursor_labels("T", "s", "Sa", "g")
        body.addWidget(self.plot, stretch=1)

        # ---- Bottom action bar ----
        h_exp = QHBoxLayout()
        self.btn_export_png = QPushButton("Export Plot (PNG)")
        self.btn_export_png.setObjectName("secondary")
        self.btn_export_png.clicked.connect(lambda: self.export_plot_png())
        h_exp.addWidget(self.btn_export_png)

        self.btn_export_spec_csv = QPushButton("Export Spectrum CSV")
        self.btn_export_spec_csv.setObjectName("secondary")
        self.btn_export_spec_csv.clicked.connect(lambda: self.export_spectrum_csv())
        h_exp.addWidget(self.btn_export_spec_csv)

        self.btn_export_modal_csv = QPushButton("Export Modal Lookup CSV")
        self.btn_export_modal_csv.setObjectName("secondary")
        self.btn_export_modal_csv.clicked.connect(lambda: self.export_modal_lookup_csv())
        h_exp.addWidget(self.btn_export_modal_csv)

        h_exp.addStretch(1)
        self.btn_close = QPushButton("Close")
        self.btn_close.setObjectName("secondary")
        self.btn_close.clicked.connect(self.accept)
        h_exp.addWidget(self.btn_close)
        root.addLayout(h_exp)

    # ------------------------------------------------------------------
    # Ground motion source helpers
    # ------------------------------------------------------------------
    def _populate_th_functions(self, initial_function=None):
        self.combo_th_func.blockSignals(True)
        self.combo_th_func.clear()
        for name in self._th_functions.keys():
            self.combo_th_func.addItem(name, ("model", name))
        if self._custom_record is not None:
            self.combo_th_func.addItem(self._custom_record["name"], ("custom", self._custom_record["name"]))
        if initial_function:
            idx = self.combo_th_func.findText(initial_function)
            if idx >= 0:
                self.combo_th_func.setCurrentIndex(idx)
        self.combo_th_func.blockSignals(False)

    def set_custom_record(self, accel, dt, name="Custom Record", input_unit=None):
        """Programmatically supply an acceleration array + dt (useful for tests & imports)."""
        arr = np.asarray(accel, dtype=float).reshape(-1)
        self._custom_record = {"name": str(name), "values": arr, "dt": float(dt)}
        if input_unit is not None:
            key = str(input_unit).strip().lower()
            self.combo_input_unit.blockSignals(True)
            self.combo_input_unit.setCurrentText(
                self.UNIT_G if key in ("g", "gravity", self.UNIT_G.lower()) else self.UNIT_MS2
            )
            self.combo_input_unit.blockSignals(False)
        self._populate_th_functions(initial_function=str(name))
        idx = self.combo_th_func.findData(("custom", str(name)))
        if idx >= 0:
            self.combo_th_func.blockSignals(True)
            self.combo_th_func.setCurrentIndex(idx)
            self.combo_th_func.blockSignals(False)
        self.compute_and_update()

    def _on_import_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Ground Motion File",
            "",
            "Accelerogram Files (*.inp *.txt *.dat *.csv);;All Files (*)",
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as stream:
                sample_lines = [line.strip() for line in stream.readlines()[:30] if line.strip()]
            is_two_col = False
            for line in sample_lines:
                toks = line.replace(",", " ").replace("\t", " ").split()
                if len(toks) >= 2:
                    try:
                        float(toks[0]); float(toks[1])
                        is_two_col = True
                        break
                    except ValueError:
                        continue
            values, dt = read_ground_motion_file(
                path, header_skip=0, accel_col=(1 if is_two_col else 0),
                time_col_mode=is_two_col, dt_fallback=0.005,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", f"Could not load ground motion file:\n{exc}")
            return
        self.set_custom_record(values, dt, name=os.path.basename(path))

    def _active_record(self):
        """Return (name, values_array, dt) or None if unavailable."""
        data = self.combo_th_func.currentData()
        if not data:
            return None
        kind, key = data
        if kind == "custom" and self._custom_record is not None:
            return self._custom_record["name"], self._custom_record["values"], self._custom_record["dt"]
        if kind == "model" and key in self._th_functions:
            rec = self._th_functions[key]
            dt = float(rec.get("dt", 0.005))
            vals = rec.get("values") or []
            if not vals and rec.get("file_path") and os.path.exists(rec["file_path"]):
                vals, dt_file = read_ground_motion_file(
                    rec["file_path"],
                    header_skip=int(rec.get("header_skip", 0)),
                    accel_col=int(rec.get("accel_col", 0)),
                    time_col_mode=bool(rec.get("time_col_mode", False)),
                    dt_fallback=dt,
                )
                if rec.get("time_col_mode"):
                    dt = dt_file
            return key, np.asarray(vals, dtype=float), dt
        return None

    # ------------------------------------------------------------------
    # Modal period lookup & interactive removal / restore
    # ------------------------------------------------------------------
    def _on_plot_modes_toggled(self, checked):
        self.chk_show_labels.setEnabled(checked)
        self._redraw_from_cached()

    def _on_lookup_mode_toggled(self, auto_checked):
        self.edit_manual_periods.setEnabled(not auto_checked)
        self.btn_refresh_modal.setEnabled(auto_checked)
        self.spin_max_modes.setEnabled(auto_checked)
        self._deleted_mode_labels.clear()
        self._custom_mode_labels.clear()
        self._refresh_lookup_only()

    def _on_mode_display_changed(self, _value=None):
        """Instant update when Max Modes changes (no full spectrum recompute)."""
        self._refresh_lookup_only()

    def _on_manual_text_changed(self, _text=None):
        self._deleted_mode_labels.clear()
        self._custom_mode_labels.clear()
        self._refresh_lookup_only()

    def pull_modal_periods(self, recompute=True, user_initiated=False):
        """Load all modal periods from active/saved modal results and reset deleted/edited labels."""
        pairs, src_name = discover_modal_periods(self.model)
        self._pulled_modal_pool = pairs
        self._modal_source_name = src_name
        self._deleted_mode_labels.clear()
        self._custom_mode_labels.clear()

        if pairs:
            self.spin_max_modes.blockSignals(True)
            self.spin_max_modes.setMaximum(max(len(pairs), 1))
            if self.spin_max_modes.value() > len(pairs):
                self.spin_max_modes.setValue(len(pairs))
            self.spin_max_modes.blockSignals(False)
        else:
            self.lbl_modal_source.setText(self.NO_MODAL_HINT)
            if user_initiated:
                QMessageBox.information(
                    self,
                    "Modal Results Not Available",
                    "No modal analysis results were found for this model.\n\n"
                    "Please run a Modal Analysis once, unlock the model, and come back "
                    "to pull modal periods (or switch to Manual Periods).",
                )

        if recompute:
            self._refresh_lookup_only()
        else:
            self._update_modal_status_label()

    def _update_modal_status_label(self):
        if self.rb_modal_auto.isChecked():
            if not self._pulled_modal_pool:
                self.lbl_modal_source.setText(self.NO_MODAL_HINT)
            else:
                shown = len(self._last_lookup)
                total = len(self._pulled_modal_pool)
                removed_note = (
                    f" ({len(self._deleted_mode_labels)} removed — click Pull to restore)"
                    if self._deleted_mode_labels else " (Del to remove)"
                )
                self.lbl_modal_source.setText(
                    f"Showing {shown} of {total} mode(s) from {self._modal_source_name}{removed_note}."
                )
        else:
            if self._last_lookup:
                self.lbl_modal_source.setText(f"Showing {len(self._last_lookup)} manual period(s) (Del to remove).")
            else:
                self.lbl_modal_source.setText("Enter comma-separated periods in seconds above.")

    def _active_lookup_periods(self):
        """Return (labels, periods_list) respecting Max Modes and user-deleted rows."""
        if self.rb_modal_auto.isChecked():
            limit = int(self.spin_max_modes.value())
            sliced = self._pulled_modal_pool[:limit]
            filtered = [(lbl, t) for lbl, t in sliced if lbl not in self._deleted_mode_labels]
            return [lbl for lbl, _ in filtered], [t for _, t in filtered]
        periods = parse_manual_periods(self.edit_manual_periods.text())
        pairs = [(f"Mode {i + 1}", t) for i, t in enumerate(periods)]
        filtered = [(lbl, t) for lbl, t in pairs if lbl not in self._deleted_mode_labels]
        return [lbl for lbl, _ in filtered], [t for _, t in filtered]

    def remove_selected_modes(self):
        """Remove selected rows from the lookup table and plot immediately (Del key or button)."""
        selected_rows = sorted(
            {idx.row() for idx in self.table_lookup.selectionModel().selectedRows()},
            reverse=True,
        )
        if not selected_rows:
            cur = self.table_lookup.currentRow()
            if cur >= 0:
                selected_rows = [cur]
        if not selected_rows:
            return

        for r in selected_rows:
            if 0 <= r < len(self._last_lookup):
                removed = self._last_lookup.pop(r)
                self._deleted_mode_labels.add(removed.get("orig_label", removed["label"]))

        self._populate_lookup_table()
        self._update_modal_status_label()
        self._redraw_from_cached()
        self._set_export_enabled(self._last_spectrum is not None)

    def _on_lookup_item_changed(self, item):
        """Apply custom user-edited labels in column 0 live onto the plot and CSV export."""
        if item is None or item.column() != 0:
            return
        r = item.row()
        if 0 <= r < len(self._last_lookup):
            new_lbl = item.text().strip()
            orig_lbl = self._last_lookup[r].get("orig_label", self._last_lookup[r]["label"])
            self._last_lookup[r]["label"] = new_lbl
            self._custom_mode_labels[orig_lbl] = new_lbl
            self._redraw_from_cached()

    def _on_table_selection_changed(self):
        """Highlight selected mode row(s) cleanly on the curve without recomputing."""
        if self._last_spectrum is not None and self.chk_plot_modes.isChecked():
            self._redraw_from_cached()

    def _refresh_lookup_only(self):
        """Re-evaluate ONLY the active modal/manual lookup periods against the cached record."""
        rec = self._active_record()
        if rec is None or rec[1].size < 2 or self._last_spectrum is None:
            self._last_lookup = []
            self._populate_lookup_table()
            self._update_modal_status_label()
            self._set_export_enabled(self._last_spectrum is not None)
            if self._last_spectrum is not None:
                self._redraw_from_cached()
            return

        _name, raw_vals, dt = rec
        input_unit = "g" if self.combo_input_unit.currentText() == self.UNIT_G else "m/s2"
        scale = float(self.spin_scale.value())
        zeta = float(self.spin_damping_pct.value()) / 100.0

        try:
            labels, lookup_periods = self._active_lookup_periods()
            if lookup_periods:
                rows = evaluate_modal_spectrum_lookup(
                    raw_vals, dt, lookup_periods,
                    zeta=zeta, input_unit=input_unit, scale=scale,
                    mode_labels=labels, method="exact",
                )
                for row in rows:
                    orig_lbl = row["label"]
                    row["orig_label"] = orig_lbl
                    if orig_lbl in self._custom_mode_labels:
                        row["label"] = self._custom_mode_labels[orig_lbl]
                self._last_lookup = rows
            else:
                self._last_lookup = []
            self._populate_lookup_table()
            self._update_modal_status_label()
        except ValueError as exc:
            self._last_lookup = []
            self._populate_lookup_table()
            self.lbl_modal_source.setText(f"Invalid manual periods: {exc}")

        self._redraw_from_cached()
        self._set_export_enabled(True)

    # ------------------------------------------------------------------
    # Spectrum computation & plotting
    # ------------------------------------------------------------------
    def _schedule_recompute(self, *_args):
        self._debounce.start(120)

    def _quantity_spec(self):
        q = self.combo_quantity.currentText()
        if q == self.QUANTITY_SV:
            return "Sv_ms", "Pseudo-velocity (m/s)", "Sv", "m/s"
        if q == self.QUANTITY_SD:
            return "Sd_m", "Spectral displacement (m)", "Sd", "m"
        return "Sa_g", "Spectral acceleration (g)", "Sa", "g"

    def compute_and_update(self):
        self._debounce.stop()
        rec = self._active_record()
        if rec is None:
            self._last_spectrum = None
            self._last_lookup = []
            self.lbl_gm_info.setText("No ground motion loaded. Select a Time History function or Import File.")
            self.table_lookup.setRowCount(0)
            self._update_modal_status_label()
            self.plot.empty("Period (s)", "Spectral acceleration (g)", "No ground motion loaded")
            self._set_export_enabled(False)
            return

        name, raw_vals, dt = rec
        if raw_vals.size < 2:
            self._last_spectrum = None
            self._last_lookup = []
            self.lbl_gm_info.setText(f"Record '{name}' has fewer than 2 samples.")
            self.table_lookup.setRowCount(0)
            self._update_modal_status_label()
            self.plot.empty("Period (s)", "Spectral acceleration (g)", "Insufficient samples")
            self._set_export_enabled(False)
            return

        input_unit = "g" if self.combo_input_unit.currentText() == self.UNIT_G else "m/s2"
        scale = float(self.spin_scale.value())
        zeta = float(self.spin_damping_pct.value()) / 100.0
        t_min = float(self.spin_t_min.value())
        t_max = float(self.spin_t_max.value())
        dt_step = float(self.spin_dt_step.value())

        if t_max < t_min:
            self.lbl_gm_info.setText("T_max must be greater than or equal to T_min.")
            return

        try:
            spec = compute_elastic_response_spectrum(
                raw_vals, dt,
                T_min=t_min, T_max=t_max, dT=dt_step,
                zeta=zeta, input_unit=input_unit, scale=scale,
                include_zero_period=True, method="exact",
            )
        except Exception as exc:
            self._last_spectrum = None
            self._last_lookup = []
            self.lbl_gm_info.setText(f"Spectrum error: {exc}")
            self.plot.empty("Period (s)", "Spectral acceleration (g)", str(exc))
            self._set_export_enabled(False)
            return

        self._last_spectrum = spec
        dur = (len(raw_vals) - 1) * dt
        self.lbl_gm_info.setText(
            f"{len(raw_vals)} pts · dt = {dt:g} s · Duration = {dur:.2f} s · PGA = {spec['pga_g']:.4f} g"
        )

        self._refresh_lookup_only()

    def _populate_lookup_table(self):
        self.table_lookup.blockSignals(True)
        self.table_lookup.setRowCount(0)
        for row in self._last_lookup:
            r = self.table_lookup.rowCount()
            self.table_lookup.insertRow(r)
            f_str = f"{row['f']:.4f}" if math.isfinite(row["f"]) else "inf"
            vals = [row["label"], f"{row['T']:.4f}", f_str, f"{row['Sa_g']:.4f}"]
            for c, txt in enumerate(vals):
                item = QTableWidgetItem(txt)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c != 0:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table_lookup.setItem(r, c, item)
        self.table_lookup.blockSignals(False)

    def _redraw_from_cached(self):
        if self._last_spectrum is None:
            return
        spec = self._last_spectrum
        key, ylabel, cur_name, cur_unit = self._quantity_spec()
        rec = self._active_record()
        rec_name = rec[0] if rec else "Ground Motion"

        x = spec["periods"]
        y = spec[key]
        zeta_pct = spec["zeta"] * 100.0
        peak_idx = int(np.argmax(y)) if y.size else 0
        peak_val = float(y[peak_idx]) if y.size else 0.0
        peak_t = float(x[peak_idx]) if x.size else 0.0

        self.plot.set_cursor_labels("T", "s", cur_name, cur_unit)
        self.plot.prepare("Period (s)", ylabel)
        self._marker_artists = []

        self.plot.finish(
            x, y,
            title=f"{rec_name} \u2014 Elastic Response Spectrum (\u03be = {zeta_pct:.1f}%)",
            subtitle=f"Piecewise-exact SDOF · T = 0 to {x[-1]:g} s",
            stats=f"PGA = {spec['pga_g']:.4g} g    Peak {cur_name} = {peak_val:.4g} {cur_unit} at T = {peak_t:.3g} s",
            color=lambda: COLORS["accent"],
            linewidth=2.0,
            zero_line=False,
        )
        self._draw_modal_markers(key)
        self.plot.canvas.draw_idle()

    def _draw_modal_markers(self, qty_key):
        """Plot clean hollow ring markers + subtle drop lines (no cluttered text callouts)."""
        if not self.chk_plot_modes.isChecked() or not self._last_lookup:
            return
        ax = self.plot.ax
        t_pts = [row["T"] for row in self._last_lookup]
        y_pts = [row[qty_key] for row in self._last_lookup]

        vlines = ax.vlines(
            t_pts, 0.0, y_pts,
            colors=COLORS["text_secondary"], linestyles=":", linewidth=0.9, alpha=0.38, zorder=3,
        )
        dots, = ax.plot(
            t_pts, y_pts,
            linestyle="none", marker="o", markersize=5.5,
            markerfacecolor=COLORS["bg_panel"],
            markeredgecolor=COLORS["accent"],
            markeredgewidth=1.8,
            zorder=5,
        )
        self._marker_artists.extend([vlines, dots])

        selected_rows = {idx.row() for idx in self.table_lookup.selectionModel().selectedRows()}
        if selected_rows:
            sel_t = [self._last_lookup[r]["T"] for r in sorted(selected_rows) if 0 <= r < len(self._last_lookup)]
            sel_y = [self._last_lookup[r][qty_key] for r in sorted(selected_rows) if 0 <= r < len(self._last_lookup)]
            if sel_t:
                hi_dots, = ax.plot(
                    sel_t, sel_y,
                    linestyle="none", marker="o", markersize=7.2,
                    markerfacecolor=COLORS["danger_fill"],
                    markeredgecolor=COLORS["bg_panel"],
                    markeredgewidth=1.4,
                    zorder=6,
                )
                self._marker_artists.append(hi_dots)

        if self.chk_show_labels.isChecked():
            for row in self._last_lookup:
                lbl = str(row.get("label", "")).strip()
                if not lbl:
                    continue
                ann = ax.annotate(
                    lbl,
                    xy=(row["T"], row[qty_key]),
                    xytext=(5, 8),
                    textcoords="offset points",
                    fontsize=8.5,
                    fontweight="600",
                    fontfamily=SIZES["font_family"],
                    color=COLORS["text_primary"],
                    bbox=dict(
                        boxstyle="round,pad=0.22",
                        facecolor=COLORS["bg_panel"],
                        edgecolor=COLORS["border"],
                        alpha=0.92,
                        linewidth=0.75,
                    ),
                    zorder=8,
                )
                self._marker_artists.append(ann)

        cur_lo, cur_hi = ax.get_xlim()
        max_t = max(t_pts)
        if max_t > cur_hi:
            ax.set_xlim(cur_lo, max_t * 1.05)

    def _set_export_enabled(self, enabled):
        self.btn_export_png.setEnabled(enabled)
        self.btn_export_spec_csv.setEnabled(enabled)
        self.btn_export_modal_csv.setEnabled(enabled and bool(self._last_lookup))
        self.btn_remove_mode.setEnabled(bool(self._last_lookup))

    # ------------------------------------------------------------------
    # Exports
    # ------------------------------------------------------------------
    def export_plot_png(self, out_path=None):
        """Export the response spectrum plot (including active mode markers) as high-res PNG."""
        if self._last_spectrum is None:
            QMessageBox.warning(self, "No Spectrum", "Compute a response spectrum before exporting.")
            return None
        if out_path is None:
            out_path, _ = QFileDialog.getSaveFileName(
                self, "Export Response Spectrum Plot", "response_spectrum.png", "PNG Image (*.png)"
            )
            if not out_path:
                return None
        if not str(out_path).lower().endswith(".png"):
            out_path = f"{out_path}.png"

        old_title = self.plot.ax.get_title(loc="left")
        self.plot._relayout()
        try:
            self.plot.ax.set_title(
                self.plot.header_title.text(),
                fontsize=11, loc="left", pad=12,
                color=COLORS["text_primary"], fontfamily=SIZES["font_family"],
            )
            self.plot.figure.savefig(str(out_path), dpi=300, facecolor=self.plot.figure.get_facecolor())
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", f"Could not export PNG:\n{exc}")
            return None
        finally:
            self.plot.ax.set_title(old_title, loc="left")
            self.plot._relayout()
            self.plot.canvas.draw_idle()
        return str(out_path)

    def export_spectrum_csv(self, out_path=None):
        """Export the full response spectrum curve (T, Sa, Sv, Sd) as CSV."""
        if self._last_spectrum is None:
            QMessageBox.warning(self, "No Spectrum", "Compute a response spectrum before exporting.")
            return None
        if out_path is None:
            out_path, _ = QFileDialog.getSaveFileName(
                self, "Export Response Spectrum Curve", "response_spectrum.csv", "CSV Files (*.csv)"
            )
            if not out_path:
                return None
        if not str(out_path).lower().endswith(".csv"):
            out_path = f"{out_path}.csv"
        write_spectrum_csv(str(out_path), self._last_spectrum)
        return str(out_path)

    def export_modal_lookup_csv(self, out_path=None):
        """Export the modal period spectrum lookup summary table as CSV."""
        if not self._last_lookup:
            QMessageBox.warning(self, "No Lookup Data", "No modal or manual periods are available to export.")
            return None
        if out_path is None:
            out_path, _ = QFileDialog.getSaveFileName(
                self, "Export Modal Period Lookup", "modal_spectrum_lookup.csv", "CSV Files (*.csv)"
            )
            if not out_path:
                return None
        if not str(out_path).lower().endswith(".csv"):
            out_path = f"{out_path}.csv"
        write_modal_lookup_csv(str(out_path), self._last_lookup)
        return str(out_path)

    # ------------------------------------------------------------------
    # Theme & lifecycle
    # ------------------------------------------------------------------
    def _on_theme_changed(self, _name):
        apply_dialog_style(self)
        self._redraw_from_cached()

    def done(self, result):
        self._debounce.stop()
        off_theme_changed(self._on_theme_changed)
        self.plot.dispose()
        super().done(result)
