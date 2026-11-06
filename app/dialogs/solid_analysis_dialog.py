import sys
import os
import math
import re
from copy import deepcopy
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, 
                             QPushButton, QComboBox, QLineEdit, QTextEdit, 
                             QApplication, QMessageBox, QGroupBox, QWidget, QFrame,
                             QFormLayout, QSpinBox, QCheckBox, QScrollArea)
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QFont, QCursor

from core.solver.solid_elements.solid_main_engine import (
    run_mesh_only, run_solid_analysis, run_submodel_analysis,
)

class SolidAnalysisWorker(QThread):
    finished = pyqtSignal(bool, object, list, object)
    log_message = pyqtSignal(str)

    def __init__(self, mf_path, case_name, mesh_size, mode="full", selected_ids=None,
                 analysis_config=None):
        super().__init__()
        self.mf_path = mf_path
        self.case_name = case_name
        self.mesh_size = mesh_size
        self.mode = mode
        self.selected_ids = selected_ids
        self.analysis_config = deepcopy(analysis_config or {})
        safe_case = re.sub(r'[<>:"/\\|?*]', '_', case_name)
        self.result_path = os.path.splitext(mf_path)[0] + f"_{safe_case}_solid_results.json"

    def run(self):
        try:
            self.log_message.emit(f"Starting solid {self.mode}: {self.case_name}")
            if self.mode == "mesh_only":
                success, dm = run_mesh_only(self.mf_path, self.case_name, self.mesh_size)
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
                    self.log_message.emit("Generating Tet10 mesh from the current beam geometry and sections.")
                    success, existing_dm = run_mesh_only(self.mf_path,self.case_name,self.mesh_size)
                    if not success:
                        self.finished.emit(False,existing_dm,[],None)
                        return
                    name = config["material_name"]
                    if name not in existing_dm.materials:
                        raise ValueError(f"Continuum material '{name}' is missing from the saved model")
                    material = dict(existing_dm.materials[name])
                    phase_definition = config.get("phase_field_material")
                    material["solid_material"] = {"model":"elastic"} if phase_definition else deepcopy(config["material"])
                    if phase_definition:
                        from core.solver.solid_elements.phase_field_material import PhaseFieldMaterial3D
                        phase_material = PhaseFieldMaterial3D(material["E"],material["nu"],**phase_definition)
                        self.log_message.emit("AT1 spatial fracture: explicit surface energy and length scale; "
                                              "corner mesh must resolve the length scale.")
                    # This initial frame-to-volume bridge is a uniform domain.
                    # The choice is explicit in the dialog; section geometry,
                    # boundary conditions and current loads remain unchanged.
                    for element in existing_dm.elements:
                        element["material"] = material
                    self.log_message.emit(f"Uniform 3D continuum material: {name} / {config['material']['model']}")
                    if config.get("section_reinforcement"):
                        from core.solver.solid_elements.frame_reinforcement import reinforcement_from_frame_model
                        reinforcement = reinforcement_from_frame_model(existing_dm.raw)
                        self.log_message.emit(f"Embedded longitudinal section bars: {len(reinforcement)} definitions; ties and confinement are not generated.")
                success, dm, stresses, U = run_solid_analysis(
                    self.mf_path, self.case_name, self.mesh_size, launch_viewer=False,
                    existing_dm=existing_dm, nonlinear=bool(config.get("nonlinear")),
                    nonlinear_options=config.get("options"),load_factors=config.get("load_factors"),
                    reinforcement=reinforcement,result_path=self.result_path,
                    use_case_controls=config.get("use_case_controls",True),
                    phase_field_material=phase_material,phase_options=config.get("phase_options"),
                    progress_callback=lambda message, percent: self.log_message.emit(f"[{percent:3d}%] {message}"),
                )
                if success and config.get("nonlinear") and os.path.exists(self.result_path):
                    self.log_message.emit(f"Solid results: {self.result_path}")
                if not success and getattr(dm,"solid_error",None):
                    self.log_message.emit(dm.solid_error)
                self.finished.emit(success, dm, stresses, U)
        except Exception as e:
            self.log_message.emit(f"Worker Error: {e}")
            self.finished.emit(False, None, [], None)

class SolidAnalysisDialog(QDialog):
    def __init__(self, main_window):
        super().__init__(main_window)
        self.main_window = main_window
        self.setWindowTitle("OpenCivil — Solid FEM Engine")
        self.setMinimumWidth(650)
        self.setMinimumHeight(550)

        self.setStyleSheet("""
            QGroupBox {
                font-weight: bold;
                border: 1px solid #CCCCCC;
                border-radius: 5px;
                margin-top: 10px;
                padding-top: 15px;
                background-color: #FFFFFF;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                subcontrol-position: top left;
                padding: 0 5px;
                color: #333333;
            }
        """)

        self._build_ui()

        # Worker signals own the dialog log. Never install a global stdout
        # wrapper pointing to a Qt widget that can be hidden or destroyed.
        self._on_case_changed()

    def _build_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(15)
        main_layout.setContentsMargins(15, 15, 15, 15)

        config_group = QGroupBox("Engine Configuration")
        config_layout = QHBoxLayout()
        config_layout.setSpacing(20)

        case_container = QVBoxLayout()
        case_container.addWidget(QLabel("Target Load Case:"))
        self.cmb_cases = QComboBox()
        self.cmb_cases.setMinimumHeight(28)
        self._populate_cases()
        case_container.addWidget(self.cmb_cases)
        config_layout.addLayout(case_container)

        mesh_container = QVBoxLayout()
        mesh_container.addWidget(QLabel("Tetra Mesh Size (m):"))
        self.txt_mesh_size = QLineEdit("0.15")
        self.txt_mesh_size.setMinimumHeight(28)
        self.txt_mesh_size.setFixedWidth(120)
        self.txt_mesh_size.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mesh_container.addWidget(self.txt_mesh_size)
        config_layout.addLayout(mesh_container)

        config_layout.addStretch()
        config_group.setLayout(config_layout)
        main_layout.addWidget(config_group, stretch=0)

        nonlinear_group = QGroupBox("Solid Material Analysis")
        nonlinear_layout = QFormLayout(nonlinear_group)
        self.cmb_analysis = QComboBox()
        self.cmb_analysis.addItems(["Elastic solid", "Nonlinear continuum solid"])
        nonlinear_layout.addRow("Analysis:",self.cmb_analysis)
        self.cmb_material = QComboBox()
        self.cmb_material.addItems(list(getattr(self.main_window.model,"materials",{})))
        first_member = next(iter(getattr(self.main_window.model,"elements",{}).values()),None)
        member_material = getattr(getattr(first_member,"section",None),"material",None)
        if member_material is not None:
            self.cmb_material.setCurrentText(member_material.name)
        nonlinear_layout.addRow("Uniform continuum material:",self.cmb_material)
        self.cmb_constitutive = QComboBox()
        self.cmb_constitutive.addItem("Elastic 3D","elastic")
        self.cmb_constitutive.addItem("Concrete damage 3D","concrete_damage")
        self.cmb_constitutive.addItem("J2 steel 3D","j2_steel")
        self.cmb_constitutive.addItem("AT1 spatial fracture (spectral elasticity)","at1_phase_field")
        nonlinear_layout.addRow("3D material model:",self.cmb_constitutive)
        self.material_fields = {}
        self.material_labels = {}
        for key,label,default in (("ft","Tensile strength ft (Pa):","3e6"),
            ("fc","Compressive strength fc (Pa):","30e6"),
            ("Gf","Tensile fracture energy Gf (N/m):","100"),
            ("Gc","Compression softening energy Gc (N/m):","15000"),
            ("fy","Steel yield stress fy (Pa):","400e6"),
            ("H","Steel hardening modulus H (Pa):","0"),
            ("phase_Gc","AT1 tensile fracture energy Gc (J/m^2):",""),
            ("length_scale","AT1 regularization length (m):","")):
            field = QLineEdit(default)
            self.material_fields[key] = field
            self.material_labels[key] = QLabel(label)
            nonlinear_layout.addRow(self.material_labels[key],field)
        self.chk_case_controls = QCheckBox("Use saved step and convergence controls")
        self.chk_case_controls.setChecked(True)
        nonlinear_layout.addRow(self.chk_case_controls)
        self.case_summary = QLabel(); self.case_summary.setWordWrap(True)
        nonlinear_layout.addRow(self.case_summary)
        self.spin_increments = QSpinBox(); self.spin_increments.setRange(1,2147483647); self.spin_increments.setValue(10)
        self.spin_iterations = QSpinBox(); self.spin_iterations.setRange(2,1000000); self.spin_iterations.setValue(30)
        nonlinear_layout.addRow("Proportional load increments:",self.spin_increments)
        nonlinear_layout.addRow("Maximum Newton iterations:",self.spin_iterations)
        self.chk_reinforcement = QCheckBox("Use longitudinal section bars (perfect bond)")
        self.chk_reinforcement.setChecked(True)
        nonlinear_layout.addRow(self.chk_reinforcement)
        self.material_note = QLabel(
            "Section geometry and selected-case loads come from the current beam model. "
            "The initial solid domain uses one selected material. Concrete inputs are editable "
            "model parameters; damage contours are not explicit cracks.")
        self.material_note.setWordWrap(True)
        nonlinear_layout.addRow(self.material_note)
        material_scroll = QScrollArea()
        material_scroll.setWidget(nonlinear_group); material_scroll.setWidgetResizable(True)
        material_scroll.setMinimumHeight(180); material_scroll.setMaximumHeight(500)
        main_layout.addWidget(material_scroll,stretch=1)
        self.cmb_analysis.currentIndexChanged.connect(self._on_analysis_type_changed)
        self.cmb_constitutive.currentIndexChanged.connect(self._on_analysis_type_changed)
        self.cmb_material.currentIndexChanged.connect(self._on_material_changed)
        self.cmb_cases.currentIndexChanged.connect(self._on_case_changed)
        self.chk_case_controls.toggled.connect(self._on_analysis_type_changed)
        self._on_material_changed()

        action_group = QGroupBox("Execution Dashboard")
        action_layout = QHBoxLayout()
        action_layout.setSpacing(10)

        self.btn_preview = QPushButton("Preview Mesh")
        self.btn_preview.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_preview.clicked.connect(self._on_preview_clicked)

        self.btn_run = QPushButton("Run Full Solid Analysis")
        self.btn_run.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_run.setStyleSheet("""
            QPushButton {
                background-color: #D6E9FF;
                color: #003A75;
                border: 1px solid #A8CFFF;
                padding: 5px;
            }
            QPushButton:hover { background-color: #C4E0FF; }
        """)
        self.btn_run.clicked.connect(self._on_run_clicked)

        self.btn_submodel = QPushButton("Analyze Subsection")
        self.btn_submodel.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_submodel.setStyleSheet("""
            QPushButton {
                background-color: #EEEEEE;
                color: #333333;
                border: 1px solid #CCCCCC;
                padding: 5px;
            }
            QPushButton:hover { background-color: #E0E0E0; }
        """)
        self.btn_submodel.clicked.connect(self._on_submodel_clicked)

        action_layout.addWidget(self.btn_preview)
        action_layout.addWidget(self.btn_submodel)
        action_layout.addWidget(self.btn_run)
        action_group.setLayout(action_layout)
        main_layout.addWidget(action_group, stretch=0)

        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setFont(QFont("Consolas", 10))
        self.log_output.setFrameShape(QFrame.Shape.StyledPanel)
        self.log_output.setStyleSheet("""
            QTextEdit {
                background-color: #FFFFFF;
                color: #000000;
                border: 1px solid #CCCCCC;
                border-radius: 4px;
                padding: 5px;
            }
        """)
        main_layout.addWidget(self.log_output, stretch=1)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        self.btn_close = QPushButton("Close Viewer")
        self.btn_close.setFixedWidth(120)
        self.btn_close.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_close.clicked.connect(self.accept)
        btn_layout.addWidget(self.btn_close)
        main_layout.addLayout(btn_layout, stretch=0)

    def _populate_cases(self):
        try:
            model = self.main_window.model
            if model is not None:
                cases = [name for name,case in model.load_cases.items()
                         if "static" in str(getattr(case,"case_type","Linear Static")).lower()]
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
            QMessageBox.warning(self,"Mesh Size","Enter a positive mesh size in metres.")
            return None
        if not case or not math.isfinite(ms) or ms <= 0:
            QMessageBox.warning(self,"Solid Analysis","Select a static load case and a positive mesh size.")
            return None
        return case, ms

    def _on_material_changed(self):
        material = getattr(self.main_window.model,"materials",{}).get(self.cmb_material.currentText())
        if material is not None:
            kind = str(getattr(material,"mat_type","")).lower()
            choice = "concrete_damage" if "concrete" in kind else "j2_steel" if any(
                token in kind for token in ("steel","rebar")) else "elastic"
            self.cmb_constitutive.setCurrentIndex(self.cmb_constitutive.findData(choice))
            if getattr(material,"fy",0.) > 0:
                self.material_fields["fy"].setText(f"{material.fy:.9g}")
                if "concrete" in kind:
                    self.material_fields["fc"].setText(f"{material.fy:.9g}")
        self._on_analysis_type_changed()

    def _case_chain(self):
        cases = getattr(self.main_window.model,"load_cases",{})
        names,seen = [],set()
        name = self.cmb_cases.currentText()
        while name:
            if name in seen:
                raise ValueError("Selected case continuation chain contains a cycle")
            if name not in cases:
                raise ValueError(f"Continuation case '{name}' is missing from the model")
            seen.add(name); names.append(name)
            name = getattr(cases[name],"continue_from_case",None)
        return names[::-1]

    def _on_case_changed(self):
        case = getattr(self.main_window.model,"load_cases",{}).get(self.cmb_cases.currentText())
        if case is None:
            self.case_summary.setText("No static load case selected.")
            return
        nonlinear = self._case_requires_nonlinear()
        self.cmb_analysis.setCurrentIndex(1 if nonlinear else 0)
        steps = int(getattr(case,"max_total_steps",200))
        iterations = int(getattr(case,"max_nr_iter",40))
        self.spin_increments.setValue(steps); self.spin_iterations.setValue(iterations)
        geometry = str(getattr(case,"geom_nonlin","None"))
        continuum = "small strain" if geometry.lower() in ("none","","linear") else "total Lagrangian continuum"
        try:
            chain = " -> ".join(self._case_chain())
        except ValueError as exc:
            chain = str(exc)
        application = str(getattr(case,"load_application","Full Load"))
        control = (f"; node {getattr(case,'disp_control_node_id',None)}, "
            f"{getattr(case,'disp_control_dof','U1')}, target {getattr(case,'disp_control_magnitude',0.):.6g} m"
            if "disp" in application.lower() else "")
        self.case_summary.setText(f"Case chain: {chain}\nSaved controls: {application}{control}; "
            f"{steps} steps; {iterations} Newton iterations; tolerance {getattr(case,'iter_conv_tol',1e-4):.6g}.\n"
            f"Geometry: {geometry} -> {continuum}; results: {getattr(case,'results_saved','Final State Only')}.")
        self._on_analysis_type_changed()

    def _case_requires_nonlinear(self):
        cases = getattr(self.main_window.model,"load_cases",{})
        try:
            names = self._case_chain()
        except ValueError:
            names = [self.cmb_cases.currentText()]
        for name in names:
            case = cases.get(name)
            if case is None:
                continue
            if ("nonlinear" in str(getattr(case,"case_type","")).lower()
                    or str(getattr(case,"geom_nonlin","None")).lower() not in ("none","","linear")
                    or "disp" in str(getattr(case,"load_application","Full Load")).lower()):
                return True
        return False

    def _on_analysis_type_changed(self):
        nonlinear = self.cmb_analysis.currentIndex() == 1
        model = self.cmb_constitutive.currentData()
        active = ({"ft","fc","Gf","Gc"} if model == "concrete_damage" else {"fy","H"} if model == "j2_steel"
                  else {"phase_Gc","length_scale"} if model == "at1_phase_field" else set())
        for key,field in self.material_fields.items():
            field.setVisible(key in active)
            self.material_labels[key].setVisible(key in active)
            field.setEnabled(nonlinear)
        for control in (self.cmb_material,self.cmb_constitutive,self.chk_case_controls,
                        self.chk_reinforcement):
            control.setEnabled(nonlinear)
        for control in (self.spin_increments,self.spin_iterations):
            control.setEnabled(nonlinear and not self.chk_case_controls.isChecked())
        self.material_note.setText(
            "Current sections, loads, case geometry and continuation remain editable in the existing model. "
            "One saved material supplies continuum E and nu. " +
            ("AT1 needs explicit tensile fracture energy and length scale; strength depends on both. "
             "The mesh must resolve that length. It uses spectral elastic fracture without concrete crushing plasticity."
             if model == "at1_phase_field" else "Concrete model parameters are explicit inputs; local damage contours are not physical crack surfaces."))
        if hasattr(self,"btn_submodel"):
            self.btn_submodel.setEnabled(not nonlinear and not self._case_requires_nonlinear())
            self.btn_submodel.setToolTip("Subsection retains the existing elastic global-boundary workflow.")

    def _analysis_config(self):
        if self.cmb_analysis.currentIndex() == 0:
            if self._case_requires_nonlinear():
                raise ValueError("The selected case/chain requires nonlinear continuum equilibrium. "
                    "Choose Nonlinear continuum solid; Elastic 3D remains available as its material law.")
            return {"nonlinear":False,"use_case_controls":True}
        name = self.cmb_material.currentText()
        if not name:
            raise ValueError("Define a continuum material in the current model first")
        material = {"model":self.cmb_constitutive.currentData()}
        keys = (("ft","fc","Gf","Gc") if material["model"] == "concrete_damage" else
                ("fy","H") if material["model"] == "j2_steel" else
                ("phase_Gc","length_scale") if material["model"] == "at1_phase_field" else ())
        for key in keys:
            value = float(self.material_fields[key].text())
            if not math.isfinite(value) or value < 0 or (key != "H" and value == 0):
                raise ValueError(f"{key} must be finite and {'nonnegative' if key == 'H' else 'positive'}")
            material[key] = value
        if material["model"] == "concrete_damage" and material["fc"] <= material["ft"]:
            raise ValueError("Concrete compressive strength must exceed tensile strength")
        self._case_chain()
        config = {"nonlinear":True,"material_name":name,"material":material,
                  "use_case_controls":True,
                  "section_reinforcement":self.chk_reinforcement.isChecked()}
        if material["model"] == "at1_phase_field":
            config["phase_field_material"] = {"Gc":material["phase_Gc"],"length_scale":material["length_scale"]}
        if not self.chk_case_controls.isChecked():
            count = self.spin_increments.value()
            config.update(options={"max_iterations":self.spin_iterations.value(),"store_history":True},
                          load_factors=[(i+1)/count for i in range(count)])
        return config

    def _set_ui_enabled(self, enabled):
        self.btn_preview.setEnabled(enabled)
        self.btn_run.setEnabled(enabled)
        self.btn_submodel.setEnabled(enabled)
        self.btn_close.setEnabled(enabled)
        self.cmb_cases.setEnabled(enabled)
        self.txt_mesh_size.setEnabled(enabled)
        self.cmb_analysis.setEnabled(enabled)
        if enabled:
            self._on_analysis_type_changed()
        else:
            for control in (self.cmb_material,self.cmb_constitutive,self.chk_case_controls,self.spin_increments,self.spin_iterations,
                            self.chk_reinforcement,*self.material_fields.values()):
                control.setEnabled(False)

    def _on_preview_clicked(self):
        params = self._get_params()
        if params is None: return
        case, ms = params
        self._run_worker(mode="mesh_only", case=case, ms=ms)

    def _on_run_clicked(self):
        params = self._get_params()
        if params is None: return
        case, ms = params
        self._run_worker(mode="full", case=case, ms=ms)

    def _on_submodel_clicked(self):
        params = self._get_params()
        if params is None: return
        case, ms = params

        selected_elements = list(getattr(self.main_window, 'selected_ids', []))
        if not selected_elements:
            QMessageBox.warning(self, "No Selection",
                                "Please select frame elements in the 3D viewport first!")
            return

        model = self.main_window.model
        if not model or not getattr(model,"file_path",None):
            QMessageBox.warning(self, "No File",
                                "Please save your model first before running solid analysis.")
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
        if not model or not getattr(model,"file_path",None):
            self.log_output.append("Error: No active .mf file saved. Save model first.")
            return
        if not os.path.exists(model.file_path):
            self.log_output.append(f"Error: File not found at {model.file_path}")
            return

        if not self.main_window.on_save_model():
            return

        try:
            analysis_config = self._analysis_config() if mode == "full" else {"nonlinear":False}
        except (ValueError,TypeError) as exc:
            QMessageBox.warning(self,"Solid Material",str(exc))
            return

        self.log_output.clear()
        self._set_ui_enabled(False)

        self.worker = SolidAnalysisWorker(model.file_path, case, ms, mode=mode, selected_ids=selected_ids,
                                          analysis_config=analysis_config)
        self.worker.log_message.connect(self.log_output.append)
        self.worker.finished.connect(self._on_worker_finished)
        self.worker.start()

    def _on_worker_finished(self, success, dm, stresses, U):
        self._set_ui_enabled(True)

        if not success or not dm:
            partial = getattr(dm,"solid_result",None)
            if partial is None or not getattr(partial,"element_results",None):
                self.log_output.append("Analysis failed or cancelled. See the solver terminal for details.")
                return
            stresses,U = partial.element_results,partial.displacements
            self.log_output.append("INCOMPLETE ANALYSIS: showing accepted states; requested target was not reached.")
        else:
            self.log_output.append(f"Completed: {len(dm.elements)} solid elements, {len(dm.nodes)} nodes.")

        self.hide()

        from PyQt6.QtCore import QTimer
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

            icon_path = os.path.abspath(
                os.path.join(os.path.dirname(__file__), '..', '..', '..', 'graphic', 'logo.png')
            )
            if os.path.exists(icon_path):
                from PyQt6.QtGui import QIcon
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
        event.accept()

    def done(self, result):
        if getattr(self, "worker", None) is not None and self.worker.isRunning():
            return
        super().done(result)
