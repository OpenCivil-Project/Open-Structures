import sys
import os
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, 
                             QPushButton, QComboBox, QLineEdit, QTextEdit, 
                             QApplication, QMessageBox, QGroupBox, QWidget, QFrame)
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QFont, QCursor

from core.solver.solid_elements.solid_main_engine import (
    run_mesh_only, run_solid_analysis, run_submodel_analysis,
)

class SolidAnalysisWorker(QThread):
    finished = pyqtSignal(bool, object, list, object)
    log_message = pyqtSignal(str)

    def __init__(self, mf_path, case_name, mesh_size, mode="full", selected_ids=None):
        super().__init__()
        self.mf_path = mf_path
        self.case_name = case_name
        self.mesh_size = mesh_size
        self.mode = mode
        self.selected_ids = selected_ids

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
                success, dm, stresses, U = run_solid_analysis(
                    self.mf_path, self.case_name, self.mesh_size, launch_viewer=False,
                    result_path=os.path.splitext(self.mf_path)[0] + f"_{self.case_name}_results.json",
                    progress_callback=lambda message, percent: self.log_message.emit(f"[{percent:3d}%] {message}"),
                )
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
        if getattr(main_window.model, "solid_elements", None):
            self.txt_mesh_size.setEnabled(False)
            self.btn_submodel.setEnabled(False)
            self.btn_preview.setText("Preview Existing Tet10 Mesh")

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
                cases = list(model.load_cases)
                if cases:
                    self.cmb_cases.addItems(cases)
                    return
        except Exception:
            pass
        self.cmb_cases.addItem("DEAD")

    def _get_params(self):
        case = self.cmb_cases.currentText()
        try:
            ms = float(self.txt_mesh_size.text())
        except ValueError:
            ms = 0.15
        return case, ms

    def _set_ui_enabled(self, enabled):
        self.btn_preview.setEnabled(enabled)
        self.btn_run.setEnabled(enabled)
        self.btn_submodel.setEnabled(enabled)
        self.btn_close.setEnabled(enabled)
        self.cmb_cases.setEnabled(enabled)
        self.txt_mesh_size.setEnabled(enabled)
        if getattr(self.main_window.model, "solid_elements", None):
            self.txt_mesh_size.setEnabled(False)
            self.btn_submodel.setEnabled(False)

    def _on_preview_clicked(self):
        case, ms = self._get_params()
        self._run_worker(mode="mesh_only", case=case, ms=ms)

    def _on_run_clicked(self):
        case, ms = self._get_params()
        self._run_worker(mode="full", case=case, ms=ms)

    def _on_submodel_clicked(self):
        case, ms = self._get_params()

        selected_elements = list(getattr(self.main_window, 'selected_ids', []))
        if not selected_elements:
            QMessageBox.warning(self, "No Selection",
                                "Please select frame elements in the 3D viewport first!")
            return

        model = self.main_window.model
        if not model or not model.file_path:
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
        if not model or not model.file_path:
            print("Error: No active .mf file saved. Save model first.")
            return
        if not os.path.exists(model.file_path):
            self.log_output.append(f"Error: File not found at {model.file_path}")
            return

        if not self.main_window.on_save_model():
            return

        self.log_output.clear()
        self._set_ui_enabled(False)

        self.worker = SolidAnalysisWorker(model.file_path, case, ms, mode=mode, selected_ids=selected_ids)
        self.worker.log_message.connect(self.log_output.append)
        self.worker.finished.connect(self._on_worker_finished)
        self.worker.start()

    def _on_worker_finished(self, success, dm, stresses, U):
        self._set_ui_enabled(True)

        if not success or not dm:
            self.log_output.append("Analysis failed or cancelled. See the solver terminal for details.")
            return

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
