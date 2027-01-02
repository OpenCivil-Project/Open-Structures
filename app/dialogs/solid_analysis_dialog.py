import os
import re
import math
from copy import deepcopy
from dataclasses import replace

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QLineEdit, QTextEdit, QMessageBox, QGroupBox,
    QFormLayout, QSpinBox, QCheckBox, QScrollArea, QWidget, QFrame,
)
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QIcon

from app.ui.theme import (apply_dialog_style, on_theme_changed, off_theme_changed,
                          SkeletonOverlay, attach_progress_button)
from core.solver.solid_elements.solid_main_engine import (
    run_mesh_only, run_solid_analysis, run_submodel_analysis,
)
from core.solver.solid_elements.solid_run_control import SolidRunControl
from core.solver.solid_elements.solid_run_settings import SolidRunSettings
from app.dialogs.solid_settings_panel import SolidSettingsPanel, suggest_fracture_energies
from app.dialogs.solid_preferences import SolidPreferences
from app.dialogs.solid_model_snapshot import snapshot_editable_model


class SolidAnalysisWorker(QThread):
    finished = pyqtSignal(bool, object, list, object)
    log_message = pyqtSignal(str)
    estimate_ready = pyqtSignal(dict)

    def __init__(self, mf_path, case_name, mesh_size, mode="full", selected_ids=None,
                 analysis_config=None, source_identity=None, snapshot=None):
        super().__init__()
        self.mf_path = mf_path
        self.source_identity = source_identity or mf_path
        self.snapshot = snapshot
        self.case_name = case_name
        self.mesh_size = mesh_size
        self.mode = mode
        self.selected_ids = selected_ids
        self.analysis_config = deepcopy(analysis_config or {})
        self.run_control = SolidRunControl(
            callback=lambda message, percent: self.log_message.emit(message))
        safe_case = re.sub(r'[<>:"/\\|?*]', '_', case_name)
        self.result_path = os.path.splitext(self.source_identity)[0] + f"_{safe_case}_solid_results.json"

    def run(self):
        try:
            requested_settings = self.analysis_config.get("settings")
            profile_requested = requested_settings.get("profile", False) if isinstance(requested_settings, dict) else getattr(requested_settings, "profile", False)
            if self.mode in ("full", "estimate") and profile_requested:
                self.run_control.start_profile()
            self.run_control.log(f"Starting solid {self.mode}: {self.case_name}")
            if self.mode == "mesh_only":
                success, dm = run_mesh_only(self.mf_path, self.case_name, self.mesh_size, settings=requested_settings)
                self.finished.emit(success, dm, [], None)
            elif self.mode == "submodel":
                success, dm, stresses, U = run_submodel_analysis(
                    self.mf_path, self.selected_ids, self.case_name, self.mesh_size, launch_viewer=False
                )
                self.finished.emit(success, dm, stresses, U)
            else:
                config = self.analysis_config
                existing_dm = None
                reinforcement = None
                phase_material = None
                if config.get("nonlinear"):
                    element_type=requested_settings.get('element_type','Tet10') if isinstance(requested_settings,dict) else getattr(requested_settings,'element_type','Tet10')
                    self.run_control.log(f"Generating {element_type} mesh from the current beam geometry and sections.")
                    success, existing_dm = run_mesh_only(self.mf_path, self.case_name, self.mesh_size,
                        run_control=self.run_control,settings=requested_settings)
                    if not success:
                        self._finalize_worker_observation(success=False)
                        self.finished.emit(False, existing_dm, [], None)
                        return
                    name = config["material_name"]
                    if name not in existing_dm.materials:
                        raise ValueError(f"Continuum material '{name}' is missing from the saved model")
                    material = dict(existing_dm.materials[name])
                    phase_definition = config.get("phase_field_material")
                    material["solid_material"] = {"model": "elastic"} if phase_definition else deepcopy(config["material"])
                    if phase_definition:
                        from core.solver.solid_elements.phase_field_material import PhaseFieldMaterial3D
                        phase_material = PhaseFieldMaterial3D(material["E"], material["nu"], **phase_definition)
                        self.run_control.log(
                            "AT1 spatial fracture: explicit surface energy and length scale; "
                            "corner mesh must resolve the length scale."
                        )
                    # This initial frame-to-volume bridge is a uniform domain.
                    # The choice is explicit in the dialog; section geometry,
                    # boundary conditions and current loads remain unchanged.
                    for element in existing_dm.elements:
                        element["material"] = material
                    self.run_control.log(f"Uniform 3D continuum material: {name} / {config['material']['model']}")
                    if config.get("section_reinforcement"):
                        from core.solver.solid_elements.frame_reinforcement import reinforcement_from_frame_model
                        reinforcement = reinforcement_from_frame_model(
                            existing_dm.raw, steel_hardening=config.get("embedded_rebar_hardening", 0.))
                        self.run_control.log(
                            f"Embedded longitudinal section bars: {len(reinforcement)} definitions; "
                            "ties and confinement are not generated."
                        )
                if self.mode == "estimate":
                    from core.solver.solid_elements.solid_main_engine import estimate_solid_run
                    estimate_settings = config.get("settings") or SolidRunSettings()
                    if config.get("load_factors") is not None:
                        estimate_settings = replace(
                            estimate_settings, steps=len(config["load_factors"]),
                            max_iterations=config.get("options", {}).get("max_iterations"),
                        )
                    estimate = estimate_solid_run(
                        self.mf_path, self.case_name, self.mesh_size,
                        existing_dm=existing_dm, reinforcement=reinforcement,
                        settings=estimate_settings, run_control=self.run_control,
                        use_case_controls=config.get("use_case_controls", True),
                        source_identity=self.source_identity,
                    )
                    if self.snapshot is not None:
                        estimate.update(source_identity=self.source_identity,
                            source_sha256=self.snapshot.source_sha256,
                            source_snapshot_sha256=self.snapshot.source_snapshot_sha256)
                    if config.get("phase_field_material"):
                        estimate["phase_field_reference_only"] = True
                        estimate["assumptions"] = estimate.get("assumptions", "") + " AT1 phase-field solves are excluded from this virgin continuum reference."
                    self._finalize_worker_observation(estimate=estimate, success=True)
                    self.estimate_ready.emit(estimate)
                    self.finished.emit(True, existing_dm, [], None)
                    return
                success, dm, stresses, U = run_solid_analysis(
                    self.mf_path, self.case_name, self.mesh_size, launch_viewer=False,
                    existing_dm=existing_dm, nonlinear=bool(config.get("nonlinear")),
                    nonlinear_options=config.get("options"), load_factors=config.get("load_factors"),
                    reinforcement=reinforcement, result_path=self.result_path,
                    use_case_controls=config.get("use_case_controls", True),
                    phase_field_material=phase_material, phase_options=config.get("phase_options"),
                    settings=config.get("settings"), run_control=self.run_control,
                    source_identity=self.source_identity,
                )
                if success and config.get("nonlinear") and os.path.exists(self.result_path):
                    self.run_control.log(f"Solid results: {self.result_path}")
                if not success and getattr(dm, "solid_error", None):
                    self.run_control.log(dm.solid_error)
                self._finalize_worker_observation(success=success)
                self.finished.emit(success, dm, stresses, U)
        except Exception as e:
            self.run_control.log(f"Worker Error: {e}")
            self._finalize_worker_observation(success=False)
            self.finished.emit(False, None, [], None)
        finally:
            self._finalize_worker_observation(success=False)
            if self.snapshot is not None:
                try:
                    self.snapshot.cleanup()
                except OSError as exc:
                    self.run_control.log(f"Snapshot cleanup failed: {exc}")

    def _finalize_worker_observation(self, estimate=None, success=False):
        # The solver finalizer owns accepted results. This finishes an
        # estimator or a profile left by a failure before engine entry.
        if getattr(self, "_worker_observation_finalized", False):
            return
        if estimate is None and not self.run_control.profiling:
            return
        self._worker_observation_finalized = True
        from pathlib import Path
        from core.solver.solid_elements.solid_run_metadata import source_hash, save_run_metadata
        requested = self.analysis_config.get("settings")
        requested = requested.metadata() if hasattr(requested, "metadata") else deepcopy(requested or {})
        destination = self.result_path
        if self.mode == "estimate":
            destination = str(Path(destination).with_name(Path(destination).stem.replace("_solid_results", "_solid_estimate") + ".json"))
        if self.run_control.termination_reason is None:
            self.run_control.termination_reason = "complete" if success else "worker_error"
        try:
            with self.run_control.measure("io"):
                self.run_control.finish_profile(destination)
            metadata = {"operation": self.mode, "completion": "complete" if success else "incomplete",
                "requested_settings": requested, "requested_material": deepcopy(self.analysis_config.get("material")),
                "source_identity": str(self.source_identity), "source_sha256": source_hash(self.source_identity),
                "source_snapshot_sha256": source_hash(self.mf_path), **self.run_control.metadata()}
            if estimate is not None:
                estimate["observer"] = self.run_control.metadata()
                metadata["estimate"] = estimate
            with self.run_control.measure("io"):
                save_run_metadata(str(Path(destination).with_suffix(".run.json")), metadata, destination)
        except (OSError, ValueError, RuntimeError) as exc:
            self.run_control.log(f"Worker observation export failed: {exc}")


class SolidAnalysisDialog(QDialog):
    def __init__(self, main_window, preferences_path=None, recommendation=None, snapshot_root=None):
        super().__init__(main_window)
        self.main_window = main_window
        self._solid_preferences = SolidPreferences(preferences_path)
        self._solid_recommendation = recommendation
        self._snapshot_root = snapshot_root
        self._material_assumptions = ()
        self.setWindowTitle("OpenCivil — Solid FEM Engine")
        self.resize(700, 680)
        self.setMinimumWidth(650)
        self.setMinimumHeight(580)

        apply_dialog_style(self)
        on_theme_changed(self._on_theme_changed)

        self._build_ui()

        # Worker signals own the dialog log. Never install a global stdout
        # wrapper pointing to a Qt widget that can be hidden or destroyed.
        self._on_case_changed()
        self._load_solid_preferences()
        for field in (*self.material_fields.values(), self.txt_rebar_hardening, self.txt_mesh_size):
            field.textChanged.connect(self.settings_panel._changed)

    def _on_theme_changed(self, _theme_name=None):
        apply_dialog_style(self)

    def _build_ui(self):
        layout = QVBoxLayout(self)

        # 1. Engine Configuration
        grp_config = QGroupBox("Engine Configuration")
        config_layout = QHBoxLayout(grp_config)
        config_layout.setSpacing(16)

        lbl_case = QLabel("Target Load Case:")
        self.cmb_cases = QComboBox()
        self._populate_cases()
        config_layout.addWidget(lbl_case)
        config_layout.addWidget(self.cmb_cases, stretch=1)

        lbl_mesh = QLabel("Tetra Mesh Size (m):")
        self.txt_mesh_size = QLineEdit("0.15")
        self.txt_mesh_size.setFixedWidth(110)
        self.txt_mesh_size.setAlignment(Qt.AlignmentFlag.AlignCenter)
        config_layout.addWidget(lbl_mesh)
        config_layout.addWidget(self.txt_mesh_size)

        layout.addWidget(grp_config, stretch=0)

        # 2. Solid Material Analysis (Scrollable)
        grp_nonlinear = QGroupBox("Solid Material Analysis")
        grp_nonlinear_layout = QVBoxLayout(grp_nonlinear)
        grp_nonlinear_layout.setContentsMargins(6, 6, 6, 6)

        scroll_content = QWidget()
        nonlinear_layout = QFormLayout(scroll_content)
        nonlinear_layout.setContentsMargins(4, 4, 8, 4)

        self.cmb_analysis = QComboBox()
        self.cmb_analysis.addItems(["Elastic solid", "Nonlinear continuum solid"])
        nonlinear_layout.addRow("Analysis:", self.cmb_analysis)

        self.cmb_material = QComboBox()
        self.cmb_material.addItems(list(getattr(self.main_window.model, "materials", {})))
        first_member = next(iter(getattr(self.main_window.model, "elements", {}).values()), None)
        member_material = getattr(getattr(first_member, "section", None), "material", None)
        if member_material is not None:
            self.cmb_material.setCurrentText(member_material.name)
        nonlinear_layout.addRow("Uniform continuum material:", self.cmb_material)

        self.cmb_constitutive = QComboBox()
        self.cmb_constitutive.addItem("Elastic 3D", "elastic")
        self.cmb_constitutive.addItem("Concrete damage 3D", "concrete_damage")
        self.cmb_constitutive.addItem("J2 steel 3D", "j2_steel")
        self.cmb_constitutive.addItem("AT1 spatial fracture (spectral elasticity)", "at1_phase_field")
        nonlinear_layout.addRow("3D material model:", self.cmb_constitutive)

        self.material_fields = {}
        self.material_labels = {}
        material_specs = (
            ("ft", "Tensile strength ft (Pa):", "3e6"),
            ("fc", "Compressive strength fc (Pa):", "30e6"),
            ("Gf", "Tensile fracture energy Gf (N/m):", "100"),
            ("Gc", "Compression softening energy Gc (N/m):", "15000"),
            ("fy", "Steel yield stress fy (Pa):", "400e6"),
            ("H", "Continuum J2 hardening H (Pa):", "0"),
            ("phase_Gc", "AT1 tensile fracture energy Gc (J/m^2):", ""),
            ("length_scale", "AT1 regularization length (m):", ""),
        )
        for key, label, default in material_specs:
            field = QLineEdit(default)
            field.setToolTip("Editable continuum material parameter. " + label)
            if key == "H":
                field.setToolTip("Continuum J2 hardening in Pa; independent of embedded longitudinal rebar hardening.")
            self.material_fields[key] = field
            self.material_labels[key] = QLabel(label)
            nonlinear_layout.addRow(self.material_labels[key], field)

        self.btn_suggest_fracture = QPushButton("Suggest Gf/Gc")
        self.btn_suggest_fracture.setToolTip("Fill editable estimates using fcm=fc/MPa+8, Gf=73*fcm^0.18 N/m and heuristic Gc=150*Gf.")
        self.btn_suggest_fracture.clicked.connect(self._suggest_fracture)
        self.fracture_assumption = QLabel(); self.fracture_assumption.setWordWrap(True)
        nonlinear_layout.addRow(self.btn_suggest_fracture)
        nonlinear_layout.addRow(self.fracture_assumption)

        self.chk_case_controls = QCheckBox("Use saved step and convergence controls")
        self.chk_case_controls.setChecked(True)
        nonlinear_layout.addRow(self.chk_case_controls)

        self.case_summary = QLabel()
        self.case_summary.setObjectName("hint")
        self.case_summary.setWordWrap(True)
        nonlinear_layout.addRow(self.case_summary)

        self.spin_increments = QSpinBox()
        self.spin_increments.setRange(1, 2147483647)
        self.spin_increments.setValue(10)
        nonlinear_layout.addRow("Proportional load increments:", self.spin_increments)

        self.spin_iterations = QSpinBox()
        self.spin_iterations.setRange(2, 1000000)
        self.spin_iterations.setValue(30)
        nonlinear_layout.addRow("Maximum Newton iterations:", self.spin_iterations)

        self.chk_reinforcement = QCheckBox("Use longitudinal section bars (perfect bond)")
        self.chk_reinforcement.setChecked(True)
        nonlinear_layout.addRow(self.chk_reinforcement)

        self.txt_rebar_hardening = QLineEdit("0")
        self.txt_rebar_hardening.setToolTip("Embedded longitudinal steel hardening in Pa; independent of the continuum J2 hardening modulus.")
        nonlinear_layout.addRow("Embedded-rebar hardening H (Pa):", self.txt_rebar_hardening)
        nonlinear_layout.addRow(QLabel("Saved section-bar bridge: H = 0 Pa unless explicitly overridden for this run."))

        self.chk_profile = QCheckBox("Profile this run")
        self.chk_profile.setToolTip("Write cProfile data and readable timing summaries beside the solid results, including incomplete runs.")
        nonlinear_layout.addRow(self.chk_profile)

        self.settings_panel = SolidSettingsPanel(
            external_controls={"steps": self.spin_increments, "max_iterations": self.spin_iterations,
                               "profile": self.chk_profile}, recommendation=self._solid_recommendation)
        self.settings_panel.edited.connect(self._on_settings_edited)
        self.settings_panel.preset_changed.connect(self._on_preset_changed)
        nonlinear_layout.addRow(self.settings_panel)

        self.material_note = QLabel(
            "Section geometry and selected-case loads come from the current beam model. "
            "The initial solid domain uses one selected material. Concrete inputs are editable "
            "model parameters; damage contours are not explicit cracks."
        )
        self.material_note.setObjectName("hint")
        self.material_note.setWordWrap(True)
        nonlinear_layout.addRow(self.material_note)

        material_scroll = QScrollArea()
        material_scroll.setFrameShape(QFrame.Shape.NoFrame)
        material_scroll.setWidgetResizable(True)
        material_scroll.setWidget(scroll_content)
        material_scroll.viewport().setAutoFillBackground(False)
        scroll_content.setAutoFillBackground(False)
        material_scroll.setMinimumHeight(160)
        material_scroll.setMaximumHeight(280)

        grp_nonlinear_layout.addWidget(material_scroll)
        layout.addWidget(grp_nonlinear, stretch=1)

        # 3. Analysis Log (Larger output area)
        grp_log = QGroupBox("Analysis Log")
        log_layout = QVBoxLayout(grp_log)
        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setFont(QFont("Consolas", 10))
        self.log_output.setMinimumHeight(190)
        log_layout.addWidget(self.log_output)
        self._log_skeleton = SkeletonOverlay(self.log_output, variant="text")
        layout.addWidget(grp_log, stretch=2)

        run_actions = QHBoxLayout()
        self.btn_estimate = QPushButton("Estimate run time")
        self.btn_estimate.setToolTip("Measure one assembly and constrained factorization on this mesh without committing material states.")
        self.btn_estimate.clicked.connect(self._on_estimate_clicked)
        self.btn_pause = QPushButton("Pause")
        self.btn_pause.setEnabled(False)
        self.btn_pause.setToolTip("Finish the current attempt, then pause between attempts.")
        self.btn_pause.clicked.connect(self._on_pause_clicked)
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setObjectName("danger")
        self.btn_stop.setProperty("hold_to_confirm", True)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setToolTip("Finish the current attempt and save accepted states. Stop also wakes a paused run.")
        self.btn_stop.clicked.connect(self._on_stop_clicked)
        self.btn_partial = QPushButton("Open partial results")
        self.btn_partial.setVisible(False)
        self.btn_partial.clicked.connect(self._open_partial_results)
        for button in (self.btn_estimate, self.btn_pause, self.btn_stop, self.btn_partial):
            run_actions.addWidget(button)
        run_actions.addStretch()
        layout.addLayout(run_actions)

        # 4. Bottom Action Bar
        h_btns = QHBoxLayout()

        self.btn_preview = QPushButton("Preview Mesh")
        self.btn_preview.setObjectName("secondary")
        self.btn_preview.clicked.connect(self._on_preview_clicked)

        self.btn_submodel = QPushButton("Analyze Subsection")
        self.btn_submodel.setObjectName("secondary")
        self.btn_submodel.clicked.connect(self._on_submodel_clicked)

        self.btn_run = QPushButton("Run Full Solid Analysis")
        self.btn_run.setObjectName("primary")
        self.btn_run.clicked.connect(self._on_run_clicked)

        self.btn_close = QPushButton("Close")
        self.btn_close.setFixedWidth(100)
        self.btn_close.setObjectName("secondary")
        self.btn_close.clicked.connect(self.accept)

        h_btns.addWidget(self.btn_preview)
        h_btns.addWidget(self.btn_submodel)
        h_btns.addStretch()
        h_btns.addWidget(self.btn_run)
        h_btns.addWidget(self.btn_close)
        layout.addLayout(h_btns)

        self._progress_ctrls = {
            "full": attach_progress_button(self.btn_run),
            "mesh_only": attach_progress_button(self.btn_preview),
            "submodel": attach_progress_button(self.btn_submodel),
            "estimate": attach_progress_button(self.btn_estimate),
        }
        self._active_progress_ctrl = None

        # Signals
        self.cmb_analysis.currentIndexChanged.connect(self._on_analysis_type_changed)
        self.cmb_constitutive.currentIndexChanged.connect(self._on_analysis_type_changed)
        self.cmb_material.currentIndexChanged.connect(self._on_material_changed)
        self.cmb_cases.currentIndexChanged.connect(self._on_case_changed)
        self.chk_case_controls.toggled.connect(self._on_analysis_type_changed)

        self._on_material_changed()
        self.btn_run.setDefault(True)
        self.btn_run.setFocus()

    def _populate_cases(self):
        try:
            model = self.main_window.model
            if model is not None:
                cases = [
                    name for name, case in model.load_cases.items()
                    if "static" in str(getattr(case, "case_type", "Linear Static")).lower()
                ]
                if cases:
                    self.cmb_cases.addItems(cases)
                    return
        except Exception:
            pass
        # Do not invent a case absent from the editable model.

    def _get_params(self):
        case = self.cmb_cases.currentText()
        try:
            ms = float(self.txt_mesh_size.text())
        except ValueError:
            QMessageBox.warning(self, "Mesh Size", "Enter a positive mesh size in metres.")
            return None
        if not case or not math.isfinite(ms) or ms <= 0:
            QMessageBox.warning(self, "Solid Analysis", "Select a static load case and a positive mesh size.")
            return None
        return case, ms

    def _on_material_changed(self):
        material = getattr(self.main_window.model, "materials", {}).get(self.cmb_material.currentText())
        if material is not None:
            kind = str(getattr(material, "mat_type", "")).lower()
            choice = (
                "concrete_damage" if "concrete" in kind
                else "j2_steel" if any(token in kind for token in ("steel", "rebar"))
                else "elastic"
            )
            self.cmb_constitutive.setCurrentIndex(self.cmb_constitutive.findData(choice))
            if getattr(material, "fy", 0.0) > 0:
                self.material_fields["fy"].setText(f"{material.fy:.9g}")
                if "concrete" in kind:
                    self.material_fields["fc"].setText(f"{material.fy:.9g}")
        self._on_analysis_type_changed()

    def _case_chain(self):
        cases = getattr(self.main_window.model, "load_cases", {})
        names, seen = [], set()
        name = self.cmb_cases.currentText()
        while name:
            if name in seen:
                raise ValueError("Selected case continuation chain contains a cycle")
            if name not in cases:
                raise ValueError(f"Continuation case '{name}' is missing from the model")
            seen.add(name)
            names.append(name)
            name = getattr(cases[name], "continue_from_case", None)
        return names[::-1]

    def _on_case_changed(self):
        case = getattr(self.main_window.model, "load_cases", {}).get(self.cmb_cases.currentText())
        if case is None:
            self.case_summary.setText("No static load case selected.")
            return
        nonlinear = self._case_requires_nonlinear()
        self.cmb_analysis.setCurrentIndex(1 if nonlinear else 0)
        steps = 1 if getattr(case, "case_type", "Nonlinear Static") == "Linear Static" else int(getattr(case, "max_total_steps", 200))
        iterations = int(getattr(case, "max_nr_iter", 40))
        self.settings_panel.set_saved_case(case)
        if not self.settings_panel.is_overridden("steps"):
            self.spin_increments.setValue(steps)
        if not self.settings_panel.is_overridden("max_iterations"):
            self.spin_iterations.setValue(iterations)
        geometry = str(getattr(case, "geom_nonlin", "None"))
        continuum = "small strain" if geometry.lower() in ("none", "", "linear") else "total Lagrangian continuum"
        try:
            chain = " -> ".join(self._case_chain())
        except ValueError as exc:
            chain = str(exc)
        application = str(getattr(case, "load_application", "Full Load"))
        control = (
            f"; node {getattr(case, 'disp_control_node_id', None)}, "
            f"{getattr(case, 'disp_control_dof', 'U1')}, target {getattr(case, 'disp_control_magnitude', 0.0):.6g} m"
            if "disp" in application.lower() else ""
        )
        self.case_summary.setText(
            f"Case chain: {chain}\n"
            f"Saved controls: {application}{control}; {steps} steps; {iterations} Newton iterations; "
            f"tolerance {getattr(case, 'iter_conv_tol', 1e-4):.6g}.\n"
            f"Geometry: {geometry} -> {continuum}; results: {getattr(case, 'results_saved', 'Final State Only')}."
        )
        self._on_analysis_type_changed()

    def _case_requires_nonlinear(self):
        cases = getattr(self.main_window.model, "load_cases", {})
        try:
            names = self._case_chain()
        except ValueError:
            names = [self.cmb_cases.currentText()]
        for name in names:
            case = cases.get(name)
            if case is None:
                continue
            if (
                "nonlinear" in str(getattr(case, "case_type", "")).lower()
                or str(getattr(case, "geom_nonlin", "None")).lower() not in ("none", "", "linear")
                or "disp" in str(getattr(case, "load_application", "Full Load")).lower()
            ):
                return True
        return False

    def _on_analysis_type_changed(self):
        nonlinear = self.cmb_analysis.currentIndex() == 1
        if (not nonlinear and hasattr(self,'settings_panel')
                and self.settings_panel.controls['element_type'].currentData() == 'Hex8 B-bar'):
            self.settings_panel._set('element_type','Tet10')
            self.settings_panel._set_note('Elastic solid uses Tet10. To use Hex8 B-bar with elastic material, choose Nonlinear continuum solid and the Elastic 3D material law.')
        model = self.cmb_constitutive.currentData()
        active = (
            {"ft", "fc", "Gf", "Gc"} if model == "concrete_damage"
            else {"fy", "H"} if model == "j2_steel"
            else {"phase_Gc", "length_scale"} if model == "at1_phase_field"
            else set()
        )
        for key, field in self.material_fields.items():
            field.setVisible(key in active)
            self.material_labels[key].setVisible(key in active)
            field.setEnabled(nonlinear)
        for control in (
            self.cmb_material, self.cmb_constitutive,
            self.chk_case_controls, self.chk_reinforcement,
        ):
            control.setEnabled(nonlinear)
        for control in (self.spin_increments, self.spin_iterations):
            control.setEnabled(nonlinear and not self.chk_case_controls.isChecked())
        self.material_note.setText(
            "Current sections, loads, case geometry and continuation remain editable in the existing model. "
            "One saved material supplies continuum E and nu. "
            + (
                "AT1 needs explicit tensile fracture energy and length scale; strength depends on both. "
                "The mesh must resolve that length. It uses spectral elastic fracture without concrete crushing plasticity."
                if model == "at1_phase_field"
                else "Concrete model parameters are explicit inputs; local damage contours are not physical crack surfaces."
            )
        )
        if hasattr(self, "settings_panel"):
            self.settings_panel.set_constitutive_model(model)
            self.settings_panel.apply_enabled_state(nonlinear)
            for name, control in (("steps", self.spin_increments), ("max_iterations", self.spin_iterations)):
                control.setEnabled(nonlinear and (self.settings_panel.is_overridden(name) or not self.chk_case_controls.isChecked()))
            self.btn_suggest_fracture.setVisible(model == "concrete_damage")
            self.btn_suggest_fracture.setEnabled(nonlinear)
            self.fracture_assumption.setVisible(model == "concrete_damage")
            self.txt_rebar_hardening.setEnabled(nonlinear and self.chk_reinforcement.isChecked())
        if hasattr(self, "btn_submodel"):
            self.btn_submodel.setEnabled(not nonlinear and not self._case_requires_nonlinear())
            self.btn_submodel.setToolTip("Subsection retains the existing elastic global-boundary workflow.")

    def _analysis_config(self):
        if self.cmb_analysis.currentIndex() == 0:
            if self._case_requires_nonlinear():
                raise ValueError(
                    "The selected case/chain requires nonlinear continuum equilibrium. "
                    "Choose Nonlinear continuum solid; Elastic 3D remains available as its material law."
                )
            config = {"nonlinear": False, "use_case_controls": True}
            if self.chk_profile.isChecked():
                config["settings"] = SolidRunSettings(profile=True)
            return config
        name = self.cmb_material.currentText()
        if not name:
            raise ValueError("Define a continuum material in the current model first")
        material = {"model": self.cmb_constitutive.currentData()}
        keys = (
            ("ft", "fc", "Gf", "Gc") if material["model"] == "concrete_damage"
            else ("fy", "H") if material["model"] == "j2_steel"
            else ("phase_Gc", "length_scale") if material["model"] == "at1_phase_field"
            else ()
        )
        for key in keys:
            value = float(self.material_fields[key].text())
            if not math.isfinite(value) or value < 0 or (key != "H" and value == 0):
                raise ValueError(f"{key} must be finite and {'nonnegative' if key == 'H' else 'positive'}")
            material[key] = value
        if material["model"] == "concrete_damage" and material["fc"] <= material["ft"]:
            raise ValueError("Concrete compressive strength must exceed tensile strength")
        self._case_chain()
        config = {
            "nonlinear": True,
            "material_name": name,
            "material": material,
            "use_case_controls": True,
            "section_reinforcement": self.chk_reinforcement.isChecked(),
        }
        hardening = float(self.txt_rebar_hardening.text())
        if not math.isfinite(hardening) or hardening < 0:
            raise ValueError("Embedded-rebar hardening H must be finite and nonnegative in Pa")
        if hardening:
            config["embedded_rebar_hardening"] = hardening
        assumptions = self._material_assumptions if material["model"] == "concrete_damage" else ()
        settings = self.settings_panel.settings(SolidRunSettings, assumptions)
        selected_case = getattr(self.main_window.model, "load_cases", {}).get(self.cmb_cases.currentText())
        if settings.target_displacement is not None and "disp" not in str(getattr(selected_case, "load_application", "")).lower():
            raise ValueError("A target displacement override requires a displacement-controlled saved case")
        advanced = not self.settings_panel.uses_legacy_numerics()
        explicit_overrides = any(self.settings_panel.is_overridden(name) for name in self.settings_panel.overrides)
        if advanced or explicit_overrides or settings.profile or settings.material_assumptions:
            config["settings"] = settings
        if material["model"] == "at1_phase_field":
            config["phase_field_material"] = {
                "Gc": material["phase_Gc"],
                "length_scale": material["length_scale"],
            }
        if not self.chk_case_controls.isChecked() and advanced:
            config["settings"] = replace(settings,
                steps=settings.steps or self.spin_increments.value(),
                max_iterations=settings.max_iterations or self.spin_iterations.value(),
                results_saved=settings.results_saved or "Multiple States")
        elif not self.chk_case_controls.isChecked():
            count = self.spin_increments.value()
            config.update(
                options={"max_iterations": self.spin_iterations.value(), "store_history": True},
                load_factors=[(i + 1) / count for i in range(count)],
            )
        return config

    def _set_ui_enabled(self, enabled):
        self.btn_preview.setEnabled(enabled)
        self.btn_run.setEnabled(enabled)
        self.btn_submodel.setEnabled(enabled and not self._active_hex_selection())
        self.btn_close.setEnabled(enabled)
        self.cmb_cases.setEnabled(enabled)
        self.txt_mesh_size.setEnabled(enabled)
        self.cmb_analysis.setEnabled(enabled)
        self.chk_profile.setEnabled(enabled)
        self.btn_estimate.setEnabled(enabled)
        self.settings_panel.apply_enabled_state(enabled and self.cmb_analysis.currentIndex() == 1)
        self.btn_pause.setEnabled(not enabled)
        self.btn_stop.setEnabled(not enabled)
        if enabled:
            self._on_analysis_type_changed()
        else:
            for control in (
                self.cmb_material, self.cmb_constitutive, self.chk_case_controls,
                self.spin_increments, self.spin_iterations, self.chk_reinforcement,
                self.txt_rebar_hardening, self.btn_suggest_fracture, *self.material_fields.values(),
            ):
                control.setEnabled(False)

    def _on_settings_edited(self):
        if hasattr(self,'btn_submodel'):
            self.btn_submodel.setEnabled(not self._active_hex_selection())
            self.btn_submodel.setToolTip('Hex8 subsection analysis is not supported. Select Tet10 for subsection analysis.' if self._active_hex_selection() else '')
        self._on_analysis_type_changed()

    def _on_preset_changed(self, name):
        if name not in ("Legacy (exact)", "Custom") and hasattr(self, "btn_run"):
            self.cmb_analysis.setCurrentIndex(1)
        if hasattr(self, "material_note"):
            self._on_analysis_type_changed()

    def _suggest_fracture(self):
        try:
            gf, gc, assumption = suggest_fracture_energies(self.material_fields["fc"].text())
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Fracture energy estimate", str(exc))
            return
        self.material_fields["Gf"].setText(f"{gf:.12g}")
        self.material_fields["Gc"].setText(f"{gc:.12g}")
        self._material_assumptions = (assumption,)
        self.fracture_assumption.setText("Estimated Gf and heuristic Gc are editable. " + assumption)
        self.settings_panel._changed()

    def _load_solid_preferences(self):
        path = getattr(self.main_window.model, "file_path", None)
        if not path: return
        try:
            values = self._solid_preferences.load(path)
            if not values: return
            self.settings_panel.load_values(values.get("settings", {}))
            self._material_assumptions = tuple(values.get("material_assumptions", ()))
            self.txt_rebar_hardening.setText(str(values.get("embedded_rebar_hardening", "0")))
            self.txt_mesh_size.setText(str(values.get("mesh_size", ".15")))
            self.cmb_material.setCurrentText(values.get("material_name", self.cmb_material.currentText()))
            index = self.cmb_constitutive.findData(values.get("constitutive_model"))
            if index >= 0: self.cmb_constitutive.setCurrentIndex(index)
            for key, text in values.get("material_fields", {}).items():
                if key in self.material_fields: self.material_fields[key].setText(str(text))
            self.chk_reinforcement.setChecked(values.get("section_reinforcement", True))
            self.chk_case_controls.setChecked(values.get("use_case_controls", True))
            self.cmb_analysis.setCurrentIndex(values.get("analysis_index", self.cmb_analysis.currentIndex()))
            if not self.chk_case_controls.isChecked():
                self.spin_increments.setValue(int(values.get("manual_steps", self.spin_increments.value())))
                self.spin_iterations.setValue(int(values.get("manual_iterations", self.spin_iterations.value())))
            self.settings_panel.settings(SolidRunSettings, self._material_assumptions)
            self._on_analysis_type_changed()
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.settings_panel.select_preset("Legacy (exact)")
            self.log_output.append(f"Saved solid settings could not be loaded: {exc}")

    def _save_solid_preferences(self):
        try:
            values = {"settings": self.settings_panel.requested_values(self._material_assumptions),
                "material_assumptions": self._material_assumptions,
                "material_fields": {key: field.text() for key, field in self.material_fields.items()},
                "embedded_rebar_hardening": self.txt_rebar_hardening.text(), "mesh_size": self.txt_mesh_size.text(),
                "material_name": self.cmb_material.currentText(), "constitutive_model": self.cmb_constitutive.currentData(),
                "section_reinforcement": self.chk_reinforcement.isChecked(), "use_case_controls": self.chk_case_controls.isChecked(),
                "manual_steps": self.spin_increments.value(), "manual_iterations": self.spin_iterations.value(),
                "analysis_index": self.cmb_analysis.currentIndex()}
            self._solid_preferences.save(self.main_window.model.file_path, values)
        except (OSError, ValueError, TypeError) as exc:
            self.log_output.append(f"Solid preferences could not be saved: {exc}")

    def _on_preview_clicked(self):
        params = self._get_params()
        if params is None:
            return
        case, ms = params
        self._run_worker(mode="mesh_only", case=case, ms=ms)

    def _on_run_clicked(self):
        params = self._get_params()
        if params is None:
            return
        case, ms = params
        self._run_worker(mode="full", case=case, ms=ms)

    def _on_estimate_clicked(self):
        params = self._get_params()
        if params is not None:
            self._run_worker(mode="estimate", case=params[0], ms=params[1])

    def _on_pause_clicked(self):
        control = self.worker.run_control
        if self.btn_pause.text() == "Resume":
            control.resume()
            self.btn_pause.setText("Pause")
        else:
            control.request_pause()
            self.btn_pause.setText("Resume")

    def _on_stop_clicked(self):
        self.worker.run_control.request_stop()
        self.btn_stop.setEnabled(False)
        self.btn_pause.setEnabled(False)

    def _open_partial_results(self):
        dm, stresses, U = self._partial_results
        self.hide()
        QTimer.singleShot(50, lambda: self._launch_viewer(dm, stresses, U))

    def _on_estimate_ready(self, estimate):
        self.log_output.append(
            f"Measured {estimate['seconds_per_iteration']:.6g} s/iteration. "
            f"Rough configured-run estimate: {estimate['estimated_seconds']:.6g} s. "
            "Cutbacks, line searches and evolving tangents can change this estimate."
        )

    def _active_hex_selection(self):
        return self.cmb_analysis.currentIndex() == 1 and self.settings_panel.controls['element_type'].currentData() == 'Hex8 B-bar'

    def _on_submodel_clicked(self):
        params = self._get_params()
        if params is None:
            return
        case, ms = params

        selected_elements = list(getattr(self.main_window, "selected_ids", []))
        if not selected_elements:
            QMessageBox.warning(
                self, "No Selection",
                "Please select frame elements in the 3D viewport first!"
            )
            return

        model = self.main_window.model
        if not model or not getattr(model, "file_path", None):
            QMessageBox.warning(
                self, "No File",
                "Please save your model first before running solid analysis."
            )
            return

        results_path = model.file_path.replace(".mf", f"_{case}_results.json")
        if not os.path.exists(results_path):
            QMessageBox.warning(
                self, "Missing Global Results",
                f"Run the Linear Static solver for case '{case}' first.\n"
                f"Expected results at:\n{results_path}"
            )
            return

        self._run_worker(mode="submodel", case=case, ms=ms, selected_ids=selected_elements)

    def _run_worker(self, mode, case, ms, selected_ids=None):
        model = self.main_window.model
        if not model or not getattr(model, "file_path", None):
            self.log_output.append("Error: No active .mf file saved. Save model first.")
            return
        if not os.path.exists(model.file_path):
            self.log_output.append(f"Error: File not found at {model.file_path}")
            return

        if mode not in ("full", "estimate") and not self.main_window.on_save_model():
            return

        try:
            analysis_config = self._analysis_config() if mode in ("full", "estimate") else {"nonlinear": False}
            if mode == 'mesh_only' and self._active_hex_selection():
                analysis_config['settings']=SolidRunSettings(element_type='Hex8 B-bar',geometric_nonlinearity=False,quadrature='eight')
            if mode == 'submodel' and self._active_hex_selection():
                raise ValueError('Hex8 subsection analysis is not supported. Select Tet10 for subsection analysis.')
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Solid Material", str(exc))
            return

        snapshot = None
        if mode in ("full", "estimate"):
            try:
                snapshot = snapshot_editable_model(model, self._snapshot_root)
            except (OSError, ValueError, TypeError, RuntimeError) as exc:
                self.log_output.append(f"Snapshot preparation failed: {exc}")
                return
        self.log_output.clear()
        if mode in ("full", "estimate"):
            self._save_solid_preferences()
        self.btn_partial.setVisible(False)
        self.btn_pause.setText("Pause")
        self._set_ui_enabled(False)
        self._log_skeleton.start()
        self._active_progress_ctrl = self._progress_ctrls.get(mode)
        if self._active_progress_ctrl is not None:
            label = {
                "full": "Running...",
                "mesh_only": "Meshing...",
                "submodel": "Analyzing...",
                "estimate": "Estimating...",
            }.get(mode, "Working...")
            self._active_progress_ctrl.start_progress(indeterminate=True, text=label)

        try:
            self.worker = SolidAnalysisWorker(
                snapshot.path if snapshot else model.file_path, case, ms, mode=mode,
                selected_ids=selected_ids, analysis_config=analysis_config,
                source_identity=model.file_path, snapshot=snapshot,
            )
            self.worker.log_message.connect(self._on_worker_log)
            self.worker.estimate_ready.connect(self._on_estimate_ready)
            self.worker.finished.connect(self._on_worker_finished)
            if mode != "full":
                self.btn_pause.setEnabled(False)
                self.btn_stop.setEnabled(False)
            self.worker.start()
        except Exception as exc:
            if snapshot is not None:
                snapshot.cleanup()
            self._log_skeleton.handoff()
            if self._active_progress_ctrl is not None:
                self._active_progress_ctrl.reset_progress()
                self._active_progress_ctrl = None
            self._set_ui_enabled(True)
            self.log_output.append(f"Could not start solid worker: {exc}")

    def _on_worker_log(self, msg):
        if self._log_skeleton.is_active():
            self._log_skeleton.handoff()
        self.log_output.append(msg)

    def _on_worker_finished(self, success, dm, stresses, U):
        self._log_skeleton.handoff()
        self._set_ui_enabled(True)
        ctrl = getattr(self, "_active_progress_ctrl", None)
        self._active_progress_ctrl = None
        if ctrl is not None:
            ctrl.finish_progress(success=bool(success))

        if getattr(getattr(self, "worker", None), "mode", None) == "estimate":
            if not success:
                self.log_output.append("Run-time estimate failed; see the logged error.")
            return

        if not success or not dm:
            partial = getattr(dm, "solid_result", None)
            if partial is None or not getattr(partial, "element_results", None):
                self.log_output.append("Analysis failed or cancelled. See the solver terminal for details.")
                return
            stresses, U = partial.element_results, partial.displacements
            self._partial_results = (dm, stresses, U)
            self.btn_partial.setVisible(True)
            self.log_output.append("INCOMPLETE ANALYSIS: showing accepted states; requested target was not reached.")
        else:
            self.log_output.append(f"Completed: {len(dm.elements)} solid elements, {len(dm.nodes)} nodes.")

        self.hide()
        QTimer.singleShot(50, lambda: self._launch_viewer(dm, stresses, U))

    def _launch_viewer(self, dm, stresses, U):
        try:
            from core.solver.solid_elements.solid_results_viewer import SolidResultsViewer
            result = getattr(dm, "solid_result", None)
            self.viewer = SolidResultsViewer(
                dm, stresses, U_full=U,
                reinforcement_results=getattr(result, "reinforcement_results", None),
                steps=getattr(result, "steps", None),
            )

            _dlg_dir = os.path.dirname(__file__)
            icon_path = next(
                (
                    p for p in (
                        os.path.abspath(os.path.join(_dlg_dir, "..", "graphic", "logo.ico")),
                        os.path.abspath(os.path.join(_dlg_dir, "..", "graphic", "logo.png")),
                        os.path.abspath(os.path.join(_dlg_dir, "..", "..", "..", "graphic", "logo.ico")),
                        os.path.abspath(os.path.join(_dlg_dir, "..", "..", "..", "graphic", "logo.png")),
                    )
                    if os.path.exists(p)
                ),
                None,
            )
            if icon_path:
                self.viewer.setWindowIcon(QIcon(icon_path))

            self.viewer.destroyed.connect(self.show)
            self.viewer.show()
        except Exception as e:
            self.show()
            self.log_output.append(f"Viewer Error: {e}")

    def closeEvent(self, event):
        if getattr(self, "worker", None) is not None and self.worker.isRunning():
            event.ignore()
            return
        off_theme_changed(self._on_theme_changed)
        event.accept()

    def done(self, result):
        if getattr(self, "worker", None) is not None and self.worker.isRunning():
            return
        off_theme_changed(self._on_theme_changed)
        super().done(result)
