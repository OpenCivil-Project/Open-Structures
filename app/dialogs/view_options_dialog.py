from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QCheckBox,
                             QPushButton, QGroupBox, QRadioButton, QButtonGroup,
                             QScrollArea, QWidget, QLabel, QTabWidget, QComboBox)
from PyQt6.QtCore import Qt

from app.ui.theme import apply_dialog_style, set_theme, current_theme, COLORS
from core.opensees_port.os_case_scope import section_mesh_case_type

class ViewOptionsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Set Display Options")
        self.resize(460, 540)
        self.setModal(False)

        self.main_window = parent
        self.pattern_checkboxes = {}

        self._build_ui()
        self._load_from_active_canvas()

    def _get_active_canvas(self):
        if self.main_window:
            return getattr(self.main_window, 'active_canvas', None)
        return None

    def _canvas_label(self):
        cvs = self._get_active_canvas()
        if self.main_window and cvs:
            if cvs is getattr(self.main_window, 'canvas', None):
                return "Canvas 1"
            elif cvs is getattr(self.main_window, 'canvas2', None):
                return "Canvas 2"
        return "Canvas"

    def _build_ui(self):
        main_layout = QVBoxLayout(self)

        self.lbl_target = QLabel()
        self.lbl_target.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_target.setStyleSheet("font-weight: bold; padding: 3px;")
        main_layout.addWidget(self.lbl_target)

        gen_group = QGroupBox("General")
        gen_vbox = QVBoxLayout()
        self.cb_extrude = QCheckBox("Extrude Frames/Areas")
        self.cb_areas = QCheckBox("Show Shells / Areas")
        self.cb_areas.setToolTip("Show Floors and Walls")
        self.cb_grid = QCheckBox("Show Grid")
        self.cb_ghost = QCheckBox("Ghost Structure (Stage View)")
        self.cb_ghost.setToolTip("Show off-plane elements as transparent ghosts in stage views")
        for w in (self.cb_extrude, self.cb_areas, self.cb_grid, self.cb_ghost):
            gen_vbox.addWidget(w)
        gen_group.setLayout(gen_vbox)

        joint_group = QGroupBox("Joints")
        joint_vbox = QVBoxLayout()
        self.cb_nodes = QCheckBox("Show Joints")
        self.cb_supports = QCheckBox("Show Supports")
        self.cb_constraints = QCheckBox("Show Diaphragms")
        self.cb_constraints.setToolTip("Show Master Nodes and Spiderwebs")
        self.cb_constraints.setStyleSheet("color: green;")
        self.chk_joint_axes = QCheckBox("Local Axes")
        self.chk_joint_axes.setToolTip(
            "Show joint local axes: 1 red, 2 green, 3 blue."
        )
        for w in (self.cb_nodes, self.cb_supports, self.cb_constraints, self.chk_joint_axes):
            joint_vbox.addWidget(w)
        joint_group.setLayout(joint_vbox)

        frame_group = QGroupBox("Frames / Cables")
        frame_vbox = QVBoxLayout()
        self.chk_axes = QCheckBox("Local Axes")
        self.chk_axes.setStyleSheet(f"color: {COLORS['accent']};")
        self.chk_axes.setToolTip(
            "Show the frame local axes: 1 red, 2 green, 3 blue."
        )
        self.cb_releases = QCheckBox("Releases (Partial Fixity)")
        self.cb_hinges = QCheckBox("Hinges")
        for w in (self.chk_axes, self.cb_releases, self.cb_hinges):
            frame_vbox.addWidget(w)
        self.cb_opensees_sections = QCheckBox("OpenSees Fiber Mesh / Integration Points")
        self.cb_opensees_sections.setToolTip(
            "<p>Select a frame to show its concrete mesh and rebar at every integration "
            "station. Centroid dots are hidden to keep the view clear.</p>"
            "<p>Depth is the fine subdivision direction across the section; Strips is "
            "the long direction of each cross-section strip. These arrows use global directions. "
            "Control appears for displacement-controlled static cases. Longitudinal fibers run along the member.</p>"
            "<p>Purple marks the two Radau stations at each active end. The orange dashed "
            "bracket marks their integration span: four times the effective hinge length (4 Lp). "
            "Teal marks the Gauss stations in the remaining span, or the stations of a distributed Lobatto rule. "
            "These locations do not measure yielding.</p>"
            "<p>When a rule is invalid, the midspan drawing is the section mesh only. "
            "The canvas legend gives the full reason; scroll inside it if needed.</p>"
            "<p>This display does not run or change the analysis.</p>"
        )
        self.cb_opensees_sections.toggled.connect(self._update_opensees_options)
        frame_vbox.addWidget(self.cb_opensees_sections)
        section_case_row = QHBoxLayout()
        self.lbl_opensees_case = QLabel("Load Case:")
        self.combo_opensees_case = QComboBox()
        self.combo_opensees_case.setToolTip(
            "The mesh and integration layout follow the selected nonlinear OpenSees load case's settings."
        )
        section_case_row.addWidget(self.lbl_opensees_case)
        section_case_row.addWidget(self.combo_opensees_case, 1)
        frame_vbox.addLayout(section_case_row)
        self.lbl_opensees_help = QLabel(
            "Select a frame for its mesh at every integration station."
        )
        self.lbl_opensees_help.setWordWrap(True)
        frame_vbox.addWidget(self.lbl_opensees_help)
        frame_group.setLayout(frame_vbox)

        loads_group = QGroupBox("Loads")
        loads_vbox = QVBoxLayout()
        self.cb_show_loads = QCheckBox("Show Loads")
        self.cb_show_loads.toggled.connect(self.toggle_load_options)
        loads_vbox.addWidget(self.cb_show_loads)

        self.cb_tributary_loads = QCheckBox("Show Tributary Area Loads")
        self.cb_tributary_heatmap = QCheckBox("Show Tributary Heatmap / Yield Lines")
        self.cb_tributary_heatmap.toggled.connect(self._on_heatmap_toggled)
        self.cb_extrude.toggled.connect(self._on_extrude_toggled)
        self.cb_tributary_loads.setChecked(False)                      
        loads_vbox.addWidget(self.cb_tributary_loads)
        loads_vbox.addWidget(self.cb_tributary_heatmap)                    

        loads_vbox.addWidget(QLabel("Load Type:"))
        self.rb_nodal = QRadioButton("Nodal Only")
        self.rb_frame = QRadioButton("Frame Only")
        self.rb_both  = QRadioButton("Both")
        self.rb_both.setChecked(True)
        self.load_type_group = QButtonGroup()
        for rb in (self.rb_nodal, self.rb_frame, self.rb_both):
            self.load_type_group.addButton(rb)
            loads_vbox.addWidget(rb)

        loads_vbox.addWidget(QLabel("Visible Patterns:"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(110)
        self.scroll_widget = QWidget()
        self.pattern_layout = QVBoxLayout(self.scroll_widget)
        scroll.setWidget(self.scroll_widget)
        loads_vbox.addWidget(scroll)
        loads_group.setLayout(loads_vbox)

        self.tabs = QTabWidget()

        page_general = QWidget()
        v_general = QVBoxLayout(page_general)

        theme_group = QGroupBox("Application Theme")
        theme_hbox = QHBoxLayout()
        theme_hbox.addWidget(QLabel("UI Mode:"))
        self.combo_theme = QComboBox()
        self.combo_theme.addItems(["Light", "Dark"])
        self.combo_theme.setCurrentText(current_theme())
                                                                     
        self.combo_theme.currentTextChanged.connect(self._on_theme_combo)
        theme_hbox.addWidget(self.combo_theme)
        theme_hbox.addStretch()
        theme_group.setLayout(theme_hbox)
        
        v_general.addWidget(theme_group)
        
        v_general.addWidget(gen_group)
        v_general.addStretch()
        self.tabs.addTab(page_general, "General")

        area_group = QGroupBox("Areas / Shells")
        area_vbox = QVBoxLayout()
        self.chk_area_axes = QCheckBox("Local Axes")
        self.chk_area_axes.setToolTip(
            "Show area local axes: 1 red, 2 green, 3 blue."
        )
        area_vbox.addWidget(self.chk_area_axes)
        area_group.setLayout(area_vbox)

        page_objects = QWidget()
        v_objects = QVBoxLayout(page_objects)
        v_objects.addWidget(joint_group)
        v_objects.addWidget(frame_group)
        v_objects.addWidget(area_group)
        v_objects.addStretch()
        self.tabs.addTab(page_objects, "Joints / Frames / Areas")

        page_loads = QWidget()
        v_loads = QVBoxLayout(page_loads)
        v_loads.addWidget(loads_group)
        v_loads.addStretch()
        self.tabs.addTab(page_loads, "Loads")

        main_layout.addWidget(self.tabs)

        btn_layout = QHBoxLayout()
        btn_sync = QPushButton("↺  Sync from Active Canvas")
        btn_sync.setObjectName("secondary")
        btn_sync.setToolTip("Reload settings from whichever canvas is currently active")
        btn_sync.clicked.connect(self._load_from_active_canvas)

        btn_apply  = QPushButton("Apply")
        btn_apply.setObjectName("secondary")
        btn_apply.clicked.connect(self.on_apply)
        btn_ok     = QPushButton("OK")
        btn_ok.setObjectName("primary")
        btn_ok.clicked.connect(self.on_ok)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setObjectName("secondary")
        btn_cancel.clicked.connect(self.reject)

        btn_layout.addWidget(btn_sync)
        btn_layout.addStretch()
        btn_layout.addWidget(btn_apply)
        btn_layout.addWidget(btn_ok)
        btn_layout.addWidget(btn_cancel)
        main_layout.addLayout(btn_layout)

    def _on_theme_combo(self, text):
        set_theme(text)
        apply_dialog_style(self)                                                        

    def _update_target_label(self):
        self.lbl_target.setText(f"{self._canvas_label()}")

    def _load_from_active_canvas(self):
        cvs = self._get_active_canvas()
        self._update_target_label()
        self._rebuild_opensees_cases(cvs)
        self.cb_opensees_sections.setChecked(
            bool(getattr(cvs, 'show_opensees_sections', False))
            and self.combo_opensees_case.currentData() is not None
        )
        self._update_opensees_options()
        if not cvs:
            return

        self.cb_extrude.setChecked(cvs.view_extruded)
        self.cb_areas.setChecked(cvs.show_slabs)
        self.cb_grid.setChecked(cvs.show_grid)
        self.cb_ghost.setChecked(cvs.show_ghost_structure)
        self.cb_nodes.setChecked(cvs.show_joints)
        self.cb_supports.setChecked(cvs.show_supports)
        self.cb_constraints.setChecked(cvs.show_constraints)
        self.cb_releases.setChecked(cvs.show_releases)
        self.cb_hinges.setChecked(getattr(cvs, 'show_hinges', True))
        self.cb_show_loads.setChecked(cvs.show_loads)
        self.cb_tributary_loads.setChecked(getattr(cvs, 'show_tributary_loads', False))
        self.cb_tributary_heatmap.setChecked(getattr(cvs, 'show_tributary_heatmap', False))
        
        self.chk_axes.setChecked(cvs.show_local_axes)
        self.chk_joint_axes.setChecked(bool(getattr(cvs, 'show_joint_local_axes', False)))
        self.chk_area_axes.setChecked(bool(getattr(cvs, 'show_area_local_axes', False)))

        lt = getattr(cvs, 'load_type_filter', 'both')
        if lt == 'nodal':   self.rb_nodal.setChecked(True)
        elif lt == 'frame': self.rb_frame.setChecked(True)
        else:               self.rb_both.setChecked(True)

        self._rebuild_pattern_checkboxes(cvs)
        self.toggle_load_options(cvs.show_loads)

    def _rebuild_opensees_cases(self, cvs):
        self.combo_opensees_case.clear()
        model = getattr(self.main_window, 'model', None)
        for name, case in getattr(model, 'load_cases', {}).items():
            if section_mesh_case_type(case):
                self.combo_opensees_case.addItem(name, name)
        saved = getattr(cvs, 'opensees_section_case', None)
        index = self.combo_opensees_case.findData(saved)
        if index >= 0:
            self.combo_opensees_case.setCurrentIndex(index)
        if not self.combo_opensees_case.count():
            self.combo_opensees_case.addItem("(no nonlinear OpenSees cases)", None)

    def _update_opensees_options(self, _checked=None):
        has_case = self.combo_opensees_case.currentData() is not None
        self.cb_opensees_sections.setEnabled(has_case)
        enabled = has_case and self.cb_opensees_sections.isChecked()
        self.combo_opensees_case.setEnabled(enabled)
        self.lbl_opensees_case.setEnabled(enabled)
        self.lbl_opensees_help.setText(
            "Select a frame for its mesh at every integration station."
            if has_case else "Define a nonlinear OpenSees load case to preview its section mesh."
        )

    def _rebuild_pattern_checkboxes(self, cvs):
        for i in reversed(range(self.pattern_layout.count())):
            w = self.pattern_layout.itemAt(i).widget()
            if w:
                w.deleteLater()
        self.pattern_checkboxes = {}

        model = getattr(self.main_window, 'model', None)
        if not model:
            return

        saved = getattr(cvs, 'visible_load_patterns', None)
        for name in model.load_patterns.keys():
            cb = QCheckBox(name)
            cb.setChecked(True if not saved else name in saved)
            self.pattern_checkboxes[name] = cb
            self.pattern_layout.addWidget(cb)

    def get_data(self):
        if self.rb_nodal.isChecked():   load_type = "nodal"
        elif self.rb_frame.isChecked(): load_type = "frame"
        else:                           load_type = "both"

        visible_patterns = [n for n, cb in self.pattern_checkboxes.items() if cb.isChecked()]
        if not visible_patterns:
            visible_patterns = ['__NONE__']

        return {
            'extrude':           self.cb_extrude.isChecked(),
            'areas':             self.cb_areas.isChecked(),
            'grid':              self.cb_grid.isChecked(),
            'ghost':             self.cb_ghost.isChecked(),
            'joints':            self.cb_nodes.isChecked(),
            'supports':          self.cb_supports.isChecked(),
            'constraints':       self.cb_constraints.isChecked(),
            'releases':          self.cb_releases.isChecked(),
            'hinges':            self.cb_hinges.isChecked(),
            'opensees_sections': self.cb_opensees_sections.isChecked(),
            'opensees_section_case': self.combo_opensees_case.currentData(),
            'loads':             self.cb_show_loads.isChecked(),
            'tributary_loads':   self.cb_tributary_loads.isChecked(),
            'tributary_heatmap': self.cb_tributary_heatmap.isChecked(),
            'axes':              self.chk_axes.isChecked(),
            'joint_axes':        self.chk_joint_axes.isChecked(),
            'area_axes':         self.chk_area_axes.isChecked(),
            'load_type':         load_type,
            'visible_patterns':  visible_patterns,
        }

    def toggle_load_options(self, enabled):
        for w in (self.rb_nodal, self.rb_frame, self.rb_both):
            w.setEnabled(enabled)
        for cb in self.pattern_checkboxes.values():
            cb.setEnabled(enabled)

    def _on_heatmap_toggled(self, checked):
        if checked and self.cb_extrude.isChecked():
            self.cb_extrude.setChecked(False)

    def _on_extrude_toggled(self, checked):
        if checked and self.cb_tributary_heatmap.isChecked():
            self.cb_tributary_heatmap.setChecked(False)

    def on_apply(self):
        self._update_target_label()
        if self.main_window:
            self.main_window.apply_view_options(self.get_data())

    def on_ok(self):
        self.on_apply()
        self.accept()
