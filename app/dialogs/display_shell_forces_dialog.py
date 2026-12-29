"""
Display Shell Forces / Stresses dialog.

Purely post-processing and visualization controls (never alters FEM DOFs).
Styled exclusively via app/ui/theme.py apply_dialog_style (zero inline CSS)
and fully unit-aware via core/units.py.
"""
import glob
import os
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.result_file_loader import ResultFileLoader
from app.ui.theme import apply_dialog_style
from core.opensees_port.os_th_results import is_opensees_th
from core.result_file_cache import get_cached_json
from core.shell_postprocess import (
    SHELL_FORCE_COMPONENTS,
    SHELL_STRESS_COMPONENTS,
    shell_component_unit_info,
)
from core.units import unit_registry

STEP_SLIDER_MAX_STEPS = 50000

_FORCE_LABELS = {
    "F11": "F11 (Membrane 1-1)",
    "F22": "F22 (Membrane 2-2)",
    "F12": "F12 (Membrane Shear)",
    "Fmax": "Fmax (Principal Max)",
    "Fmin": "Fmin (Principal Min)",
    "M11": "M11 (Moment 1-1)",
    "M22": "M22 (Moment 2-2)",
    "M12": "M12 (Twisting M12)",
    "Mmax": "Mmax (Principal Max)",
    "Mmin": "Mmin (Principal Min)",
    "V13": "V13 (Shear 1-3)",
    "V23": "V23 (Shear 2-3)",
    "Vmax": "Vmax (Resultant Shear)",
}

_STRESS_LABELS = {
    "S11": "S11 (Normal 1-1)",
    "S22": "S22 (Normal 2-2)",
    "S12": "S12 (In-Plane Shear)",
    "Smax": "Smax (Principal Max)",
    "Smin": "Smin (Principal Min)",
    "SVM": "SVM (Von Mises)",
}

_FACE_ITEMS = (
    ("Top Face (+Local 3)", "Top"),
    ("Bottom Face (-Local 3)", "Bottom"),
    ("Middle Surface", "Middle"),
)


class DisplayShellForcesDialog(QDialog):
    last_settings = {}
    apply_shell_forces_signal = pyqtSignal(dict)
    clear_shell_forces_signal = pyqtSignal()

    def __init__(self, model, parent=None, available_cases=None, base_path=""):
        super().__init__(parent)
        apply_dialog_style(self)
        self.model = model
        self.available_cases = list(available_cases or [])
        self.base_path = base_path or ""
        self._result_loader = None
        self._pending_result_case = None
        self._result_request_token = 0
        self._loading_result = False
        self._initializing_result = True
        self._selected_case_results = {}
        self._saved_states = []
        self._case_types = {}
        self._last_unit_scale = 1.0
        self._syncing_external_step = False
        self._play_step_acc = 0.0
        self._play_last_tick = 0.0
        self._play_timer = QTimer(self)
        self._play_timer.setInterval(33)
        self._play_timer.timeout.connect(self._on_play_timer_tick)

        self.setWindowTitle("Display Shell Forces / Stresses")
        self.setMinimumWidth(460)
        self.setMinimumHeight(360)
        self.resize(500, 720)

        self._init_ui()
        self._last_unit_scale, _ = shell_component_unit_info(self.current_component(), unit_registry)
        self._load_last_settings()
        self._initializing_result = False
        self._set_result_loading(self._loading_result)
        self.refresh_units()

    def _init_ui(self):
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        scroll.setWidget(content)
        outer_layout.addWidget(scroll, 1)

        main_layout = QVBoxLayout(content)
        main_layout.setSpacing(6)
        main_layout.setContentsMargins(10, 10, 10, 10)

        # --- Group 1: Load Case / Combination ---
        gb_case = QGroupBox("Load Case / Combination")
        lay_case = QVBoxLayout(gb_case)
        self.cb_case = QComboBox()
        self._populate_cases()
        lay_case.addWidget(self.cb_case)
        self.lbl_source = QLabel()
        self.lbl_source.setWordWrap(True)
        lay_case.addWidget(self.lbl_source)
        main_layout.addWidget(gb_case)

        # --- Group 1b: Multivalued Step / Envelope ---
        self.gb_multi = QGroupBox("Multivalued Options (Step / Envelope)")
        grid_multi = QGridLayout(self.gb_multi)

        self.rb_envelope = QRadioButton("Envelope")
        self.cb_envelope = QComboBox()
        for label, key in (
            ("Absolute Maximum", "abs"),
            ("Maximum", "max"),
            ("Minimum", "min"),
        ):
            self.cb_envelope.addItem(label, key)

        self.rb_step = QRadioButton("Step / Time")
        self.rb_step.setChecked(True)
        self.sb_step = QSpinBox()
        self.sb_step.setMinimum(1)
        self.sb_step.setMaximum(1)

        self.sl_step = QSlider(Qt.Orientation.Horizontal)
        self.sl_step.setRange(1, 1)
        self.sl_step.setPageStep(1)
        self.sl_step.setVisible(False)
        self.sl_step.valueChanged.connect(self.sb_step.setValue)

        self.lbl_step_info = QLabel()
        self.lbl_step_info.setWordWrap(True)

        self.w_step_player = QWidget()
        lay_player = QVBoxLayout(self.w_step_player)
        lay_player.setContentsMargins(0, 4, 0, 0)
        lay_player.setSpacing(4)

        row_play = QHBoxLayout()
        row_play.setContentsMargins(0, 0, 0, 0)
        row_play.setSpacing(4)
        self.btn_step_prev = QPushButton("|\u25c0")
        self.btn_step_prev.setObjectName("secondary")
        self.btn_step_prev.setToolTip("Previous Step")
        self.btn_step_play = QPushButton("\u25b6 Play")
        self.btn_step_play.setObjectName("secondary")
        self.btn_step_play.setCheckable(True)
        self.btn_step_play.setToolTip("Play / Pause step-wise shell force & stress contour animation")
        self.btn_step_next = QPushButton("\u25b6|")
        self.btn_step_next.setObjectName("secondary")
        self.btn_step_next.setToolTip("Next Step")
        self.cb_step_speed = QComboBox()
        for spd_lbl, spd_val in (("0.25x", 0.25), ("0.5x", 0.5), ("1x", 1.0), ("2x", 2.0), ("4x", 4.0)):
            self.cb_step_speed.addItem(spd_lbl, spd_val)
        self.cb_step_speed.setCurrentIndex(2)
        row_play.addWidget(self.btn_step_prev)
        row_play.addWidget(self.btn_step_play, 1)
        row_play.addWidget(self.btn_step_next)
        row_play.addWidget(QLabel("Speed:"))
        row_play.addWidget(self.cb_step_speed)
        lay_player.addLayout(row_play)

        self.chk_live_step = QCheckBox("Live-update contour while scrubbing / playing")
        self.chk_live_step.setChecked(True)
        lay_player.addWidget(self.chk_live_step)
        self.w_step_player.setVisible(False)

        grid_multi.addWidget(self.rb_envelope, 0, 0)
        grid_multi.addWidget(self.cb_envelope, 0, 1)
        grid_multi.addWidget(self.rb_step, 1, 0)
        grid_multi.addWidget(self.sb_step, 1, 1)
        grid_multi.addWidget(self.sl_step, 2, 0, 1, 2)
        grid_multi.addWidget(self.lbl_step_info, 3, 0, 1, 2)
        grid_multi.addWidget(self.w_step_player, 4, 0, 1, 2)
        main_layout.addWidget(self.gb_multi)

        self.rb_envelope.toggled.connect(self._on_multi_mode_toggled)
        self.rb_step.toggled.connect(self._on_multi_mode_toggled)
        self.sb_step.valueChanged.connect(self._on_step_changed)
        self.cb_case.currentTextChanged.connect(self._on_case_changed)
        self.btn_step_prev.clicked.connect(lambda: self._step_by(-1))
        self.btn_step_next.clicked.connect(lambda: self._step_by(1))
        self.btn_step_play.toggled.connect(self.toggle_step_playback)

        # --- Group 2: Display Type & Component ---
        gb_comp = QGroupBox("Component Type & Quantity")
        lay_comp = QVBoxLayout(gb_comp)

        row_mode = QHBoxLayout()
        self.rb_forces = QRadioButton("Resultant Forces")
        self.rb_stresses = QRadioButton("Shell Stresses")
        self.rb_forces.setChecked(True)
        self._mode_group = QButtonGroup(self)
        self._mode_group.addButton(self.rb_forces)
        self._mode_group.addButton(self.rb_stresses)
        row_mode.addWidget(self.rb_forces)
        row_mode.addWidget(self.rb_stresses)
        row_mode.addStretch()
        lay_comp.addLayout(row_mode)

        self.stack_comp = QStackedWidget()

        # Page 0: Resultant Forces
        page_forces = QWidget()
        grid_f = QGridLayout(page_forces)
        grid_f.setContentsMargins(2, 4, 2, 2)
        self._force_group = QButtonGroup(self)
        self.force_radios = {}
        force_layout_rows = [
            ("F11", "M11", "V13"),
            ("F22", "M22", "V23"),
            ("F12", "M12", "Vmax"),
            ("Fmax", "Mmax", None),
            ("Fmin", "Mmin", None),
        ]
        for r_idx, triple in enumerate(force_layout_rows):
            for c_idx, key in enumerate(triple):
                if key is None:
                    continue
                rb = QRadioButton(key)
                rb.setToolTip(_FORCE_LABELS.get(key, key))
                self._force_group.addButton(rb)
                self.force_radios[key] = rb
                grid_f.addWidget(rb, r_idx, c_idx)
        self.force_radios["M11"].setChecked(True)
        for rb in self.force_radios.values():
            rb.toggled.connect(self._on_component_changed)
        self.stack_comp.addWidget(page_forces)

        # Page 1: Shell Stresses + Face
        page_stresses = QWidget()
        lay_s = QVBoxLayout(page_stresses)
        lay_s.setContentsMargins(2, 4, 2, 2)
        grid_s = QGridLayout()
        self._stress_group = QButtonGroup(self)
        self.stress_radios = {}
        for idx, key in enumerate(SHELL_STRESS_COMPONENTS):
            rb = QRadioButton(_STRESS_LABELS.get(key, key))
            self._stress_group.addButton(rb)
            self.stress_radios[key] = rb
            grid_s.addWidget(rb, idx // 2, idx % 2)
        self.stress_radios["SVM"].setChecked(True)
        for rb in self.stress_radios.values():
            rb.toggled.connect(self._on_component_changed)
        lay_s.addLayout(grid_s)

        row_face = QHBoxLayout()
        row_face.addWidget(QLabel("Stress Face:"))
        self.cb_face = QComboBox()
        for label, key in _FACE_ITEMS:
            self.cb_face.addItem(label, key)
        row_face.addWidget(self.cb_face, 1)
        lay_s.addLayout(row_face)
        self.stack_comp.addWidget(page_stresses)

        lay_comp.addWidget(self.stack_comp)

        self.lbl_units = QLabel()
        lay_comp.addWidget(self.lbl_units)
        main_layout.addWidget(gb_comp)

        self.rb_forces.toggled.connect(self._on_mode_changed)
        self.rb_stresses.toggled.connect(self._on_mode_changed)

        # --- Group 3: Post-Processing Contour Options ---
        gb_contour = QGroupBox("Contour & Post-Processing Options")
        grid_cnt = QGridLayout(gb_contour)

        grid_cnt.addWidget(QLabel("Contour Averaging:"), 0, 0)
        self.cb_averaging = QComboBox()
        self.cb_averaging.addItem("Averaged at Shared Joints", True)
        self.cb_averaging.addItem("Unaveraged (Element Gauss Extrapolation)", False)
        grid_cnt.addWidget(self.cb_averaging, 0, 1)

        grid_cnt.addWidget(QLabel("Visual Contour Refinement:"), 1, 0)
        self.cb_refinement = QComboBox()
        self.cb_refinement.addItem("1\u00d71 (Element Bilinear)", 1)
        self.cb_refinement.addItem("2\u00d72 Sub-Grid", 2)
        self.cb_refinement.addItem("4\u00d74 Sub-Grid", 4)
        self.cb_refinement.setCurrentIndex(1)
        grid_cnt.addWidget(self.cb_refinement, 1, 1)

        self.chk_auto_range = QCheckBox("Automatic Contour Range (Min / Max)")
        self.chk_auto_range.setChecked(True)
        grid_cnt.addWidget(self.chk_auto_range, 2, 0, 1, 2)

        row_range = QHBoxLayout()
        row_range.addWidget(QLabel("Min:"))
        self.sb_min = QDoubleSpinBox()
        self.sb_min.setRange(-1e15, 1e15)
        self.sb_min.setDecimals(4)
        self.sb_min.setValue(0.0)
        self.sb_min.setEnabled(False)
        row_range.addWidget(self.sb_min, 1)
        row_range.addWidget(QLabel("Max:"))
        self.sb_max = QDoubleSpinBox()
        self.sb_max.setRange(-1e15, 1e15)
        self.sb_max.setDecimals(4)
        self.sb_max.setValue(100.0)
        self.sb_max.setEnabled(False)
        row_range.addWidget(self.sb_max, 1)
        grid_cnt.addLayout(row_range, 3, 0, 1, 2)

        self.chk_auto_range.toggled.connect(self._on_auto_range_toggled)
        main_layout.addWidget(gb_contour)

        # --- Group 4: Geometry Overlay ---
        gb_overlay = QGroupBox("Overlay & Display")
        lay_ov = QVBoxLayout(gb_overlay)
        self.chk_deformed = QCheckBox("Show on Deformed Shape")
        self.chk_deformed.setChecked(False)
        self.chk_show_edges = QCheckBox("Show Shell Element Edges")
        self.chk_show_edges.setChecked(True)
        self.chk_wire_shadow = QCheckBox("Show Undeformed Wire Shadow")
        self.chk_wire_shadow.setChecked(True)
        self.chk_wire_shadow.setEnabled(False)
        self.chk_deformed.toggled.connect(self.chk_wire_shadow.setEnabled)
        self.chk_deformed.toggled.connect(self._on_live_option_changed)
        self.chk_show_edges.toggled.connect(self._on_live_option_changed)
        self.chk_wire_shadow.toggled.connect(self._on_live_option_changed)
        self.cb_face.currentIndexChanged.connect(self._on_live_option_changed)
        self.cb_averaging.currentIndexChanged.connect(self._on_live_option_changed)
        self.cb_refinement.currentIndexChanged.connect(self._on_live_option_changed)
        lay_ov.addWidget(self.chk_deformed)
        lay_ov.addWidget(self.chk_show_edges)
        lay_ov.addWidget(self.chk_wire_shadow)
        main_layout.addWidget(gb_overlay)

        main_layout.addStretch(1)

        # --- Footer ---
        footer = QWidget()
        lay_btns = QHBoxLayout(footer)
        lay_btns.setContentsMargins(10, 6, 10, 10)

        self.btn_clear = QPushButton("Clear Contour")
        self.btn_clear.setObjectName("secondary")
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setObjectName("primary")
        self.btn_close = QPushButton("Close")
        self.btn_close.setObjectName("secondary")
        self.btn_apply = QPushButton("Apply")
        self.btn_apply.setObjectName("secondary")

        lay_btns.addWidget(self.btn_clear)
        lay_btns.addStretch()
        lay_btns.addWidget(self.btn_ok)
        lay_btns.addWidget(self.btn_close)
        lay_btns.addWidget(self.btn_apply)
        outer_layout.addWidget(footer)

        self.btn_clear.clicked.connect(self._on_clear)
        self.btn_close.clicked.connect(self.reject)
        self.btn_apply.clicked.connect(self.apply_settings)
        self.btn_ok.clicked.connect(self.on_ok)

        self._load_case_metadata(self.cb_case.currentText())

    def _populate_cases(self):
        self.cb_case.clear()
        valid_cases = []
        self._case_types = {}

        if getattr(self.model, "file_path", None):
            base_path = os.path.splitext(self.model.file_path)[0]
            self._results_base_path = base_path
            search_pattern = f"{base_path}_*_results.json"
            candidates = sorted(glob.glob(search_pattern))
            prefix = os.path.basename(base_path) + "_"
            for fp in candidates:
                fname = os.path.basename(fp)
                cname = fname[len(prefix) :].replace("_results.json", "")
                self._consider_case(cname, valid_cases)
        else:
            self._results_base_path = self.base_path
            for cname in self.available_cases:
                self._consider_case(cname, valid_cases)

        valid_cases.sort()
        self.cb_case.addItems(valid_cases)

        cur_case = ""
        res = getattr(self.model, "results", None)
        if isinstance(res, dict):
            cur_case = (res.get("info") or {}).get("case_name", "")
        if cur_case in valid_cases:
            self.cb_case.setCurrentText(cur_case)
        if len(valid_cases) <= 1:
            self.cb_case.setEnabled(False)

    def _consider_case(self, case_name, valid_cases):
        if not case_name or case_name in valid_cases:
            return
        base_case = case_name.rsplit(" (Max)", 1)[0].rsplit(" (Min)", 1)[0]
        load_cases = getattr(self.model, "load_cases", None) or {}
        load_combos = getattr(self.model, "load_combos", None) or {}
        if base_case in load_cases:
            c_type = getattr(load_cases[base_case], "case_type", "Linear Static")
            if c_type in ("Modal", "Buckling"):
                return
            valid_cases.append(case_name)
            self._case_types[case_name] = c_type
        elif base_case in load_combos:
            valid_cases.append(case_name)
            self._case_types[case_name] = "Load Combination"
        elif case_name in self.available_cases:
            valid_cases.append(case_name)
            self._case_types[case_name] = "Linear Static"

    def _load_case_metadata(self, case_name):
        self._result_request_token += 1
        self._pending_result_case = None
        self._selected_case_results = {}
        self._saved_states = []

        if not case_name:
            self._apply_case_metadata(case_name, {})
            return

        active = getattr(self.model, "results", None) or {}
        if isinstance(active, dict) and (active.get("info") or {}).get("case_name") == case_name:
            self._apply_case_metadata(case_name, active)
            return

        if self._results_base_path:
            path = f"{self._results_base_path}_{case_name}_results.json"
            if os.path.exists(path):
                try:
                    cached = get_cached_json(path)
                except OSError:
                    cached = None
                if cached is not None:
                    self._apply_case_metadata(case_name, cached)
                    return
                self._pending_result_case = (self._result_request_token, case_name, path)
                self._set_result_loading(True)
                self._start_pending_loader()
                return

        self._apply_case_metadata(case_name, {})

    def _start_pending_loader(self):
        if self._result_loader is not None or self._pending_result_case is None:
            return
        token, case_name, path = self._pending_result_case
        self._pending_result_case = None
        loader = ResultFileLoader(path)
        loader.request_token = token
        loader.request_case = case_name
        loader.signals.finished.connect(self._on_result_loaded)
        self._result_loader = loader
        loader.start()

    def _on_result_loaded(self, loader, path, data, error):
        self._result_loader = None
        if loader.request_token == self._result_request_token:
            self._set_result_loading(False)
            if error is None and isinstance(data, dict):
                self._apply_case_metadata(loader.request_case, data)
            else:
                self._apply_case_metadata(loader.request_case, {})
        self._start_pending_loader()

    def _set_result_loading(self, loading):
        self._loading_result = bool(loading)
        for btn in (self.btn_ok, self.btn_apply):
            btn.setEnabled(not self._loading_result and self.cb_case.count() > 0)

    def _apply_case_metadata(self, case_name, data):
        self._selected_case_results = data if isinstance(data, dict) else {}
        info = self._selected_case_results.get("info") or {}
        self._saved_states = list(self._selected_case_results.get("saved_states") or [])

        has_sf = bool(
            self._selected_case_results.get("shell_forces")
            or self._selected_case_results.get("shell_forces_abs")
            or self._selected_case_results.get("shell_forces_max")
            or any(isinstance(st, dict) and st.get("shell_forces") for st in self._saved_states)
        )
        engine = info.get("engine", "native")
        ctype = info.get("type", self._case_types.get(case_name, "Linear Static"))
        if case_name:
            tag = "OpenSees" if engine == "opensees" else "Native"
            sf_note = "Shell resultants available" if has_sf else "Will recover shell resultants from nodal displacements"
            self.lbl_source.setText(f"Engine: {tag} \u00b7 Type: {ctype} \u00b7 {sf_note}")
        else:
            self.lbl_source.setText("No solved load cases found.")

        is_th = ctype in ("Linear Time History Analysis", "Time History") or is_opensees_th(info)
        is_rsa = ctype in ("Response Spectrum", "Response Spectrum Combined")
        is_nl_multi = bool(self._saved_states) and not is_th
        has_th_env = bool(
            self._selected_case_results.get("shell_forces_abs")
            or self._selected_case_results.get("shell_forces_max")
        )
        n_th_steps = int(info.get("n_steps", 0) or 0)

        if is_th:
            self.gb_multi.setVisible(True)
            self.rb_envelope.setVisible(True)
            self.cb_envelope.setVisible(True)
            self.rb_step.setVisible(n_th_steps > 0 or bool(self._saved_states))
            max_step = max(n_th_steps, len(self._saved_states), 1)
            self.sb_step.setRange(1, max_step)
            self.sl_step.setRange(1, min(max_step, STEP_SLIDER_MAX_STEPS))
            self.sl_step.setVisible(max_step > 1)
            if has_th_env:
                self.rb_envelope.setChecked(True)
            else:
                self.rb_step.setChecked(True)
        elif is_nl_multi:
            self.gb_multi.setVisible(True)
            self.rb_envelope.setVisible(False)
            self.cb_envelope.setVisible(False)
            self.rb_step.setVisible(True)
            self.rb_step.setChecked(True)
            n_st = len(self._saved_states)
            self.sb_step.setRange(1, max(1, n_st))
            self.sb_step.setValue(max(1, n_st))
            self.sl_step.setRange(1, min(max(1, n_st), STEP_SLIDER_MAX_STEPS))
            self.sl_step.setVisible(n_st > 1)
        elif is_rsa:
            self.gb_multi.setVisible(True)
            self.rb_envelope.setVisible(True)
            self.cb_envelope.setVisible(True)
            self.rb_envelope.setChecked(True)
            self.rb_step.setVisible(False)
            self.sl_step.setVisible(False)
        else:
            self.gb_multi.setVisible(False)

        self._on_multi_mode_toggled()
        self._update_step_label()

    def _on_case_changed(self, case_name):
        self.stop_step_playback()
        self._load_case_metadata(case_name)

    def _on_multi_mode_toggled(self):
        multi_shown = not self.gb_multi.isHidden()
        env_shown = multi_shown and not self.rb_envelope.isHidden()
        step_shown = multi_shown and not self.rb_step.isHidden()
        env_on = env_shown and self.rb_envelope.isChecked()
        step_on = step_shown and self.rb_step.isChecked()
        can_play = bool(step_shown and self.sb_step.maximum() > 1)
        if not step_on or not can_play:
            self.stop_step_playback()
        self.cb_envelope.setEnabled(env_on)
        self.sb_step.setEnabled(step_on)
        self.sl_step.setEnabled(step_on)
        self.w_step_player.setVisible(can_play)
        self.w_step_player.setEnabled(step_on and can_play)
        self._update_step_label()

    def _on_step_changed(self, value):
        if self.sl_step.maximum() == self.sb_step.maximum():
            self.sl_step.blockSignals(True)
            self.sl_step.setValue(min(value, self.sl_step.maximum()))
            self.sl_step.blockSignals(False)
        self._update_step_label()
        if (
            not self._initializing_result
            and not self._syncing_external_step
            and not self._loading_result
            and not self.gb_multi.isHidden()
            and not self.rb_step.isHidden()
            and self.rb_step.isChecked()
            and self.chk_live_step.isChecked()
            and self.cb_case.currentText()
        ):
            self._emit_step_update(fast_step=True)

    def _emit_step_update(self, fast_step: bool = True):
        settings = self.get_settings()
        if not settings["load_case"]:
            return
        self.__class__.last_settings = dict(settings)
        if fast_step:
            settings["_fast_step"] = True
        self.apply_shell_forces_signal.emit(settings)

    def toggle_step_playback(self, playing: bool):
        if playing:
            if not (not self.gb_multi.isHidden() and not self.rb_step.isHidden() and self.sb_step.maximum() > 1):
                self.stop_step_playback()
                return
            if not self.rb_step.isChecked():
                self.rb_step.setChecked(True)
            self.btn_step_play.setText("\u23f8 Pause")
            self._play_step_acc = 0.0
            self._play_last_tick = time.perf_counter()
            self._emit_step_update(fast_step=False)
            self._play_timer.start()
        else:
            self._play_timer.stop()
            self.btn_step_play.setText("\u25b6 Play")

    def stop_step_playback(self):
        if hasattr(self, "_play_timer") and self._play_timer.isActive():
            self._play_timer.stop()
        if hasattr(self, "btn_step_play"):
            self.btn_step_play.blockSignals(True)
            self.btn_step_play.setChecked(False)
            self.btn_step_play.setText("\u25b6 Play")
            self.btn_step_play.blockSignals(False)

    def _step_by(self, delta: int):
        max_step = max(1, int(self.sb_step.maximum()))
        if max_step <= 1:
            return
        if not self.rb_step.isChecked():
            self.rb_step.setChecked(True)
        cur = int(self.sb_step.value())
        next_val = ((cur - 1 + int(delta)) % max_step) + 1
        self.sb_step.setValue(next_val)

    def _on_play_timer_tick(self):
        if not (
            self.isVisible()
            and not self.gb_multi.isHidden()
            and not self.rb_step.isHidden()
            and self.rb_step.isChecked()
            and self.sb_step.maximum() > 1
        ):
            self.stop_step_playback()
            return
        now = time.perf_counter()
        dt_wall = max(0.0, min(0.25, now - self._play_last_tick))
        self._play_last_tick = now
        speed = float(self.cb_step_speed.currentData() or 1.0)
        info = self._selected_case_results.get("info") or {}
        ctype = info.get("type", "")
        is_th = ctype in ("Linear Time History Analysis", "Time History") or is_opensees_th(info)
        if is_th:
            dt_hist = float(info.get("history_dt") or info.get("dt") or 0.01)
            steps_per_sec = max(4.0 * speed, speed / max(dt_hist, 1e-6))
            self._play_step_acc += dt_wall * steps_per_sec
        else:
            self._play_step_acc += dt_wall * 4.0 * speed
        delta = int(self._play_step_acc)
        if delta >= 1:
            self._play_step_acc -= delta
            max_step = max(1, int(self.sb_step.maximum()))
            delta = min(delta, max(1, max_step // 8))
            self._step_by(delta)

    def sync_external_step(self, step_1based: int):
        """Sync step spinbox/slider from external LTHA canvas playback without feedback."""
        if (
            self._play_timer.isActive()
            or self.gb_multi.isHidden()
            or self.rb_step.isHidden()
        ):
            return
        clamped = max(1, min(int(step_1based), int(self.sb_step.maximum())))
        if self.sb_step.value() == clamped:
            return
        self._syncing_external_step = True
        try:
            self.sb_step.setValue(clamped)
            if self.sl_step.maximum() == self.sb_step.maximum():
                self.sl_step.blockSignals(True)
                self.sl_step.setValue(clamped)
                self.sl_step.blockSignals(False)
            self._update_step_label()
        finally:
            self._syncing_external_step = False

    def _on_live_option_changed(self, *args):
        if (
            not self._initializing_result
            and not self._loading_result
            and hasattr(self, "_play_timer")
            and self._play_timer.isActive()
        ):
            self._emit_step_update(fast_step=False)

    def _update_step_label(self):
        if self.gb_multi.isHidden():
            self.lbl_step_info.setText("")
            return
        if not self.rb_envelope.isHidden() and self.rb_envelope.isChecked():
            self.lbl_step_info.setText(f"Showing {self.cb_envelope.currentText()} across all steps.")
            return
        idx = max(0, self.sb_step.value() - 1)
        info = self._selected_case_results.get("info") or {}
        ctype = info.get("type", "")
        if ctype in ("Linear Time History Analysis", "Time History") or is_opensees_th(info):
            dt = float(info.get("history_dt") or info.get("dt") or 0.01)
            t_s = idx * dt
            if idx < len(self._saved_states) and "time_s" in self._saved_states[idx]:
                t_s = float(self._saved_states[idx]["time_s"])
            self.lbl_step_info.setText(f"Step {idx + 1} / {self.sb_step.maximum()}  (t \u2248 {t_s:.4f} s)")
        elif idx < len(self._saved_states):
            st = self._saved_states[idx]
            self.lbl_step_info.setText(
                f"Saved state {idx + 1} / {len(self._saved_states)}  (Step {st.get('step', idx + 1)}, "
                f"\u03bb = {float(st.get('step_frac', 0.0)):.4f})"
            )
        else:
            self.lbl_step_info.setText("")

    def _on_mode_changed(self):
        self.stack_comp.setCurrentIndex(1 if self.rb_stresses.isChecked() else 0)
        self.refresh_units()
        self._on_live_option_changed()

    def _on_component_changed(self, checked=True):
        if not checked:
            return
        self.refresh_units()
        self._on_live_option_changed()

    def _on_auto_range_toggled(self, checked):
        self.sb_min.setEnabled(not checked)
        self.sb_max.setEnabled(not checked)
        self._on_live_option_changed()

    def current_component(self) -> str:
        if self.rb_stresses.isChecked():
            for key, rb in self.stress_radios.items():
                if rb.isChecked():
                    return key
            return "SVM"
        for key, rb in self.force_radios.items():
            if rb.isChecked():
                return key
        return "M11"

    def refresh_units(self):
        if not (hasattr(self, "sb_min") and hasattr(self, "sb_max") and hasattr(self, "lbl_units")):
            return
        comp = self.current_component()
        new_scale, unit_label = shell_component_unit_info(comp, unit_registry)
        if self._last_unit_scale > 0.0 and new_scale > 0.0 and abs(new_scale - self._last_unit_scale) > 1e-15:
            ratio = new_scale / self._last_unit_scale
            self.sb_min.setValue(self.sb_min.value() * ratio)
            self.sb_max.setValue(self.sb_max.value() * ratio)
        self._last_unit_scale = new_scale
        self.lbl_units.setText(f"Display Units: {unit_label}  ({unit_registry.current_unit_label})")

    def get_settings(self) -> dict:
        is_env = bool(
            not self.gb_multi.isHidden()
            and not self.rb_envelope.isHidden()
            and self.rb_envelope.isChecked()
        )
        env_key = str(self.cb_envelope.currentData() or "abs") if is_env else "default"
        return {
            "load_case": self.cb_case.currentText(),
            "base_path": self._results_base_path or "",
            "mode": "stresses" if self.rb_stresses.isChecked() else "forces",
            "component": self.current_component(),
            "face": str(self.cb_face.currentData() or "Top"),
            "averaging": bool(self.cb_averaging.currentData()),
            "refinement": int(self.cb_refinement.currentData() or 2),
            "auto_range": self.chk_auto_range.isChecked(),
            "range_min": float(self.sb_min.value()),
            "range_max": float(self.sb_max.value()),
            "deformed": self.chk_deformed.isChecked(),
            "show_edges": self.chk_show_edges.isChecked(),
            "wire_shadow": self.chk_wire_shadow.isChecked(),
            "is_envelope": is_env,
            "envelope": env_key,
            "step_number": int(self.sb_step.value()),
        }

    def _load_last_settings(self):
        s = self.__class__.last_settings
        if not s:
            return
        if s.get("load_case") and self.cb_case.findText(s["load_case"]) >= 0:
            self.cb_case.setCurrentText(s["load_case"])
        if s.get("mode") == "stresses":
            self.rb_stresses.setChecked(True)
            comp = s.get("component", "SVM")
            if comp in self.stress_radios:
                self.stress_radios[comp].setChecked(True)
        else:
            self.rb_forces.setChecked(True)
            comp = s.get("component", "M11")
            if comp in self.force_radios:
                self.force_radios[comp].setChecked(True)
        face_idx = self.cb_face.findData(s.get("face", "Top"))
        if face_idx >= 0:
            self.cb_face.setCurrentIndex(face_idx)
        avg_idx = self.cb_averaging.findData(bool(s.get("averaging", True)))
        if avg_idx >= 0:
            self.cb_averaging.setCurrentIndex(avg_idx)
        ref_idx = self.cb_refinement.findData(int(s.get("refinement", 2)))
        if ref_idx >= 0:
            self.cb_refinement.setCurrentIndex(ref_idx)
        self.chk_auto_range.setChecked(bool(s.get("auto_range", True)))
        if "range_min" in s:
            self.sb_min.setValue(float(s["range_min"]))
        if "range_max" in s:
            self.sb_max.setValue(float(s["range_max"]))
        self.chk_deformed.setChecked(bool(s.get("deformed", False)))
        self.chk_show_edges.setChecked(bool(s.get("show_edges", True)))
        self.chk_wire_shadow.setChecked(bool(s.get("wire_shadow", True)))
        self.stack_comp.setCurrentIndex(1 if self.rb_stresses.isChecked() else 0)
        self._last_unit_scale, _ = shell_component_unit_info(self.current_component(), unit_registry)

    def apply_settings(self):
        settings = self.get_settings()
        if not settings["load_case"]:
            return
        self.__class__.last_settings = dict(settings)
        self.apply_shell_forces_signal.emit(settings)

    def on_ok(self):
        self.stop_step_playback()
        self.apply_settings()
        self.accept()

    def _on_clear(self):
        self.stop_step_playback()
        self.clear_shell_forces_signal.emit()

    def reject(self):
        self.stop_step_playback()
        super().reject()

    def hideEvent(self, event):
        self.stop_step_playback()
        super().hideEvent(event)

    def closeEvent(self, event):
        self.stop_step_playback()
        super().closeEvent(event)
