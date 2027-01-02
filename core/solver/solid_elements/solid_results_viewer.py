"""
SolidResultsViewer — Phase 5d
==============================
Standalone PyQt6 solid results: weighted integration-point contours, continuous
phase and computed regularized-band iso surfaces, reinforcement and saved
accepted states. Supports quadratic geometry, deformation and element queries.
"""

import numpy as np
import sys, os, json, tempfile, time
from collections import Counter

from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget,
                             QVBoxLayout, QHBoxLayout, QLabel,
                             QComboBox, QPushButton, QFrame, QSizePolicy,
                             QSlider, QCheckBox, QDoubleSpinBox)
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QLinearGradient, QFont, QShortcut, QKeySequence

import pyqtgraph.opengl as gl
from pyqtgraph.opengl import GLMeshItem
import pyqtgraph as pg
from PyQt6.QtCore import QEvent

if not __package__:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from .solid_color_mapper import (stress_to_colors, element_to_node_stresses,
                                     tetrahedron_surface_triangles)
    from .solid_result_io import (available_result_components, result_component_values,
                                  component_unit, load_result)
    from .tet10 import Tet10Kinematics
    from .phase_field_visualization import corner_phase_values, phase_display_values, phase_isosurface
    from .solid_viewer_history import unresolved_record_ids, history_displacements, native_component_records
except ImportError:  # Standalone solid viewer process.
    from solid_color_mapper import (stress_to_colors, element_to_node_stresses,
                                    tetrahedron_surface_triangles)
    from solid_result_io import (available_result_components, result_component_values,
                                 component_unit, load_result)
    from tet10 import Tet10Kinematics
    from phase_field_visualization import corner_phase_values, phase_display_values, phase_isosurface
    from solid_viewer_history import unresolved_record_ids, history_displacements, native_component_records


try:
    from .hex8_kinematics import FACES as HEX_FACES, Hex8Kinematics
    from .hex8_visualization import split_quad, _hex_indices
    from .hex8_color_mapper import hex8_element_to_node_stresses
except ImportError:
    from hex8_kinematics import FACES as HEX_FACES, Hex8Kinematics
    from hex8_visualization import split_quad, _hex_indices
    from hex8_color_mapper import hex8_element_to_node_stresses

def _solid_host_kinematics(host):
    return Hex8Kinematics(host['coords']) if host.get('element_type') == 'Hex8 B-bar' else Tet10Kinematics(host['coords'])

def _local_hex_triangles(indices):
    inverse = {node:local for local,node in enumerate(indices)}
    return np.asarray([[inverse[node] for node in triangle] for face in HEX_FACES
                       for triangle in split_quad([indices[index] for index in face])],dtype=np.uint32)

class ColorBar(QWidget):
    def __init__(self, vmin=0.0, vmax=1.0, label="Von Mises (Pa)", parent=None):
        super().__init__(parent)
        self.vmin  = vmin
        self.vmax  = vmax
        self.label = label
        self.setFixedWidth(80)
        self.setMinimumHeight(300)

    def update_range(self, vmin, vmax, label=None):
        self.vmin  = vmin
        self.vmax  = vmax
        if label:
            self.label = label
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        bar_x, bar_w, bar_y, bar_h = 10, 12, 10, h - 30

        grad = QLinearGradient(bar_x, bar_y, bar_x, bar_y + bar_h)
        grad.setColorAt(0.00, QColor(255,   0,   0))   
        grad.setColorAt(0.25, QColor(255, 255,   0))   
        grad.setColorAt(0.50, QColor(  0, 255,   0))   
        grad.setColorAt(0.75, QColor(  0, 255, 255))   
        grad.setColorAt(1.00, QColor(  0,   0, 255))   

        painter.fillRect(bar_x, bar_y, bar_w, bar_h, grad)
        
        painter.setPen(QColor(50, 50, 50))
        font = QFont("Consolas", 8)
        painter.setFont(font)
        for i in range(6):
            t = i / 5
            val = self.vmax - t * (self.vmax - self.vmin)
            y_pos = int(bar_y + t * bar_h)
            painter.drawText(bar_x + bar_w + 8, y_pos + 4, f"{val:.2e}")

        painter.setPen(QColor(20, 20, 20))
        font_title = QFont("Consolas", 7, QFont.Weight.Bold)
        painter.setFont(font_title)
        painter.save()
        painter.translate(5, bar_y + bar_h // 2)
        painter.rotate(-90)
        painter.drawText(-60, 0, self.label)
        painter.restore()

try:
    from .solid_viewer_extras import SolidViewerExtras, CaseBoundarySlider
    from .solid_damage_visualization import WIDTH_COMPONENT, equivalent_crack_width, native_equivalent_crack_width, DerivedGeometryCache
except ImportError:
    from solid_viewer_extras import SolidViewerExtras, CaseBoundarySlider
    from solid_damage_visualization import WIDTH_COMPONENT, equivalent_crack_width, native_equivalent_crack_width, DerivedGeometryCache


class SolidResultsViewer(SolidViewerExtras, QMainWindow):
    def __init__(self, solid_dm, stress_results, U_full=None, parent=None,
                 reinforcement_results=None, steps=None, converged=None, accepted_diagnostics=None):
        super().__init__(parent)
        self.dm      = solid_dm
        self._hex_mesh = any(element.get('element_type') == 'Hex8 B-bar' for element in self.dm.elements)
        if self._hex_mesh:
            for element in self.dm.elements:
                _hex_indices(element,len(self.dm.nodes))
            if any('phase_field' in record for record in stress_results):
                raise ValueError('Hex8 B-bar does not support AT1 result histories')
        result = getattr(solid_dm,"solid_result",None)
        default_converged = result.get("converged",True) if isinstance(result,dict) else getattr(result,"converged",True)
        self._converged = bool(default_converged if converged is None else converged)
        self.results = stress_results
        self.U_full  = U_full
        self.reinforcement_results = reinforcement_results or []
        self._phase_values = corner_phase_values(self.dm.elements,self.results)
        self._corner_faces = HEX_FACES if self._hex_mesh else ((0,1,2),(0,1,3),(0,2,3),(1,2,3))
        self._surface_face_counts = Counter(tuple(sorted(element["node_indices"][i] for i in face))
            for element in self.dm.elements for face in self._corner_faces)
        self._history_steps = self._usable_history_steps(steps)
        self._active_step_index = len(self._history_steps)-1 if self._history_steps else None
        self._init_extras(steps, accepted_diagnostics)
        self.step_combo = None
        self.step_controls = None
        self.step_slider = None
        self.step_label = None
        self.previous_step_button = None
        self.next_step_button = None
        self.play_button = None
        self.playback_speed_combo = None
        self.colour_range_lock = None
        self._component_range_cache = {}
        self._colour_range_preferences = {}
        self._history_component_cache = {}
        self._surface_geometry_cache = {}
        self._base_node_coords = None
        self._bar_interpolation_cache = {}
        self._bar_host_kinematics = {}
        self._playback_timer = QTimer(self)
        self._playback_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._playback_timer.timeout.connect(self._advance_playback)
        self._playback_next_time = None
        self._playback_advancing = False
        if self._history_steps:
            self._apply_step_snapshot(self._history_steps[-1][1])
        self._reinforcement_items = []
        self._reinforcement_geometry = None
        self._phase_item = None
        self.scale_factor = 0.0

        self.cut_enabled = False
        self.cut_axis    = 0          
        self.cut_value   = 0.0        
        self._cut_default_initialized = False

        self._node_coords_arr   = None  
        self._node_disp_arr     = None  
        self._elem_stress_arr   = None  
        self.current_verts      = None                                  
        self.face_to_elem       = None                                        
        self._selected_elem_idx = None
        self._highlight_item    = None
        self._current_component = "von_mises"

        self.setWindowTitle("OpenCivil — Solid FEM Stress Viewer")
        if not self._converged:
            self.setWindowTitle("OpenCivil — Incomplete solid analysis / accepted states")
        self.resize(1000, 700)
        self.setStyleSheet("background-color: #FFFFFF; color: #333333;")                   

        self._build_ui()
        self._render(self.combo.currentText())

    def _usable_history_steps(self, steps):
        """Expose accepted snapshots, excluding diagnostics-only histories."""
        usable = []
        previous_phase = {}
        element_ids = [element["id"] for element in self.dm.elements]
        for number, step in enumerate(steps or []):
            if not isinstance(step, dict) or "element_results" not in step or "displacements" not in step:
                continue
            deferred_ids = unresolved_record_ids(step)
            if deferred_ids is None:
                records = step["element_results"]
                if not isinstance(records, list) or len(records) != len(element_ids):
                    raise ValueError("Stored solid step does not match the displayed element mesh")
                if [record["id"] for record in records] != element_ids:
                    raise ValueError("Stored solid step element IDs/order do not match the displayed mesh")
                phase = None
            else:
                if len(deferred_ids) != len(element_ids):
                    raise ValueError("Stored solid step does not match the displayed element mesh")
                if deferred_ids != element_ids:
                    raise ValueError("Stored solid step element IDs/order do not match the displayed mesh")
                phase = {}
            displacement = history_displacements(step)
            if displacement.shape != (self.dm.total_dofs,) or not np.all(np.isfinite(displacement)):
                raise ValueError("Stored solid step has invalid nodal displacements")
            if phase is None:
                phase = corner_phase_values(self.dm.elements,records)
            if phase and ("phase_node_indices" in step or "phase_values" in step):
                indices = np.asarray(step.get("phase_node_indices",[]),dtype=int)
                values = np.asarray(step.get("phase_values",[]),dtype=float)
                if (indices.ndim != 1 or values.shape != indices.shape or len(indices) != len(phase)
                        or set(indices) != set(phase) or not np.all(np.isfinite(values))
                        or any(abs(phase[index]-value) > 2e-12 for index,value in zip(indices,values))):
                    raise ValueError("Stored global phase does not match the element corner phase")
            if previous_phase and (set(phase) != set(previous_phase) or any(
                    phase[node] < value-2e-12 for node,value in previous_phase.items())):
                raise ValueError("Stored irreversible fracture phase heals between accepted steps")
            previous_phase = phase
            usable.append((number, step))
        return usable

    def _apply_step_snapshot(self, step):
        self.results = step["element_results"]
        self.U_full = history_displacements(step).copy()
        self.reinforcement_results = step.get("reinforcement_results", [])
        self._phase_values = corner_phase_values(self.dm.elements,self.results)

    def _available_components(self):
        components = available_result_components(self.results)
        if self.reinforcement_results:
            components += ["reinforcement_stress", "reinforcement_strain"]
        if self._phase_values:
            components += ["band_normal_strain"]
        if len(self._history_steps) > 1:
            components += ["ux", "uy", "uz", "displacement_magnitude"]
        if not self._phase_values:
            try:
                equivalent_crack_width(self.results)
                if self.results:
                    components.append(WIDTH_COMPONENT)
            except (KeyError, ValueError):
                pass
        return components

    @staticmethod
    def _step_label(number, step):
        factor = step.get("load_factor")
        factor_label = f"{float(factor):.6g}" if factor is not None else "unavailable"
        iterations = step.get("iterations")
        iterations_label = str(iterations) if iterations is not None else "unavailable"
        case = step.get("case_name")
        control = step.get("control_displacement")
        label = f"Saved state {number+1}: factor {factor_label}; iterations {iterations_label}"
        if case:
            label = f"{case} / "+label
        if control is not None:
            label += f"; control {float(control):.6g} m"
        return label

    def _sync_step_controls(self, index):
        for control in (self.step_combo, self.step_slider):
            if control is None:
                continue
            blocked = control.blockSignals(True)
            try:
                if control is self.step_combo:
                    control.setCurrentIndex(index)
                else:
                    control.setValue(index)
            finally:
                control.blockSignals(blocked)
        if self.step_label is not None:
            number, step = self._history_steps[index]
            label = self._step_label(number, step)
            for key, name in (("lambda", "lambda"), ("path_factor", "path"),
                              ("load_multiplier", "load multiplier")):
                if step.get(key) is not None:
                    label += f"; {name} {float(step[key]):.6g}"
            self.step_label.setText(label)
            self.step_label.setToolTip(label)
            self.step_slider.setToolTip(label)
            self.step_combo.setToolTip(label)
            self.previous_step_button.setEnabled(index > 0)
            self.next_step_button.setEnabled(index < len(self._history_steps)-1)
        self._sync_step_extras(index)

    def _on_step_changed(self, index):
        if not 0 <= index < len(self._history_steps):
            return
        self._sync_step_controls(index)
        if index == self._active_step_index:
            return
        selected_component = self.combo.currentText()
        self._active_step_index = index
        self._apply_step_snapshot(self._history_steps[index][1])
        self._reinforcement_geometry = None
        self._node_disp_arr = None
        self._elem_stress_arr = None
        components = self._component_choices_for_step(index,selected_component)
        self.phase_controls.setVisible(bool(self._phase_values))
        previous_block = self.combo.blockSignals(True)
        try:
            self.combo.clear()
            self.combo.addItems(components or ["von_mises"])
            if selected_component in components:
                self.combo.setCurrentText(selected_component)
        finally:
            self.combo.blockSignals(previous_block)
        self._render(self.combo.currentText())
        if index == len(self._history_steps)-1 and not (self.loop_checkbox and self.loop_checkbox.isChecked()):
            self._pause_playback()
        elif self._playback_timer.isActive() and not self._playback_advancing:
            self._playback_next_time = time.monotonic()+self._playback_interval_seconds()

    def _component_choices_for_step(self, index, selected_component):
        # Retain the selector across states, including a field absent from this
        # state. Probe one element for new fields and validate only new choices
        # against the full mesh; immutable history indices cache that discovery.
        choices = [self.combo.itemText(i) for i in range(self.combo.count())]
        candidates = self._history_component_cache.get(index)
        if candidates is None:
            candidates = []
            for component in available_result_components(self.results[:1]):
                if component not in choices:
                    try:
                        result_component_values(self.results,component)
                    except (KeyError,ValueError,IndexError):
                        continue
                candidates.append(component)
            if self.reinforcement_results:
                candidates += ["reinforcement_stress","reinforcement_strain"]
            if self._phase_values:
                candidates.append("band_normal_strain")
            if not self._phase_values:
                try:
                    equivalent_crack_width(self.results)
                    candidates.append(WIDTH_COMPONENT)
                except (KeyError, ValueError):
                    pass
            self._history_component_cache[index] = tuple(candidates)
        for component in (*candidates,selected_component):
            if component and component not in choices:
                choices.append(component)
        return choices

    def _step_by(self, offset):
        if len(self._history_steps) > 1:
            self._on_step_changed(max(0, min(len(self._history_steps)-1,
                                           self._active_step_index+offset)))

    def _playback_interval_seconds(self):
        speed = float(self.playback_speed_combo.currentData()) if self.playback_speed_combo else 1.
        return .5/speed

    def _pause_playback(self):
        self._playback_timer.stop()
        self._playback_next_time = None
        if self.play_button is not None:
            self.play_button.setText("Play")

    def _toggle_playback(self):
        if len(self._history_steps) <= 1:
            return
        if self._playback_timer.isActive():
            self._pause_playback()
            return
        if self._active_step_index == len(self._history_steps)-1:
            self._on_step_changed(0)
        interval = self._playback_interval_seconds()
        self._playback_next_time = time.monotonic()+interval
        self._playback_timer.start(round(interval*1000))
        self.play_button.setText("Pause")

    def _on_playback_speed_changed(self):
        if self._playback_timer.isActive():
            interval = self._playback_interval_seconds()
            self._playback_timer.setInterval(round(interval*1000))
            self._playback_next_time = time.monotonic()+interval

    def _advance_playback(self):
        if (self._playback_advancing or not self._playback_timer.isActive()
                or self._playback_next_time is None):
            return
        now = time.monotonic()
        if now < self._playback_next_time:
            return
        interval = self._playback_interval_seconds()
        due = 1+int((now-self._playback_next_time)//interval)
        self._playback_next_time += due*interval
        self._playback_advancing = True
        try:
            if self.loop_checkbox and self.loop_checkbox.isChecked():
                self._on_step_changed((self._active_step_index+due) % len(self._history_steps))
            else:
                self._step_by(due)
        finally:
            self._playback_advancing = False

    @staticmethod
    def _absolute_colour_component(component):
        return component in ("tensile_damage", "compression_damage", "crack_indicator", "phase", "degradation")

    @staticmethod
    def _displacement_component(component):
        return component in ("ux", "uy", "uz", "displacement_magnitude")

    def _component_unit(self, component):
        return "m" if self._displacement_component(component) or component == WIDTH_COMPONENT else component_unit(component)

    def _displacement_values(self, component, displacement):
        values = np.asarray(displacement, dtype=float)[:len(self.dm.nodes)*3].reshape(-1,3)
        if component == "displacement_magnitude":
            return np.linalg.norm(values,axis=1)
        return values[:,("ux","uy","uz").index(component)]

    def _sync_colour_range_lock(self, component):
        if self.colour_range_lock is not None:
            checked = self._colour_range_preferences.get(component,self._absolute_colour_component(component))
            blocked = self.colour_range_lock.blockSignals(True)
            try:
                self.colour_range_lock.setChecked(checked)
            finally:
                self.colour_range_lock.blockSignals(blocked)

    def _on_colour_range_lock_changed(self, checked):
        component = self.combo.currentText()
        self._colour_range_preferences[component] = bool(checked)
        self._render(component)

    def _phase_elements(self, records):
        return [dict(element,strain_measure=next((point.get("strain_measure", "infinitesimal")
                    for point in record.get("integration_points", [])),"infinitesimal"))
                    for element,record in zip(self.dm.elements,records)]

    def _global_component_range(self, component):
        key = (component,self.phase_level.value()) if component == "band_normal_strain" else component
        if key in self._component_range_cache:
            return self._component_range_cache[key]
        if component == WIDTH_COMPONENT:
            arrays = []
            for _, step in self._history_steps:
                try:
                    values = native_equivalent_crack_width(step)
                    arrays.extend(values if values is not None else equivalent_crack_width(step['element_results']))
                except (KeyError, ValueError):
                    continue
            bounds = (min(float(value.min()) for value in arrays), max(float(value.max()) for value in arrays)) if arrays else (0., 0.)
            self._component_range_cache[key] = bounds
            return bounds
        lower, upper = float("inf"), -float("inf")
        for _,step in self._history_steps:
            if self._displacement_component(component):
                vectors = [self._displacement_values(component,history_displacements(step))]
            elif component.startswith("reinforcement_"):
                field = "stress" if component == "reinforcement_stress" else "strain"
                vectors = [np.asarray([point[field] for point in bar["integration_points"]],dtype=float)
                           for bar in step.get("reinforcement_results",[])]
            elif component == "band_normal_strain":
                records = step["element_results"]
                phase = corner_phase_values(self.dm.elements,records)
                vectors = [phase_isosurface(self._phase_elements(records),phase,
                            history_displacements(step),self.phase_level.value())[3]] if phase else []
            else:
                try:
                    records = native_component_records(step,component)
                    vectors,_ = result_component_values(step["element_results"] if records is None else records,component)
                except (KeyError,ValueError,IndexError):
                    # A field absent from an earlier saved snapshot contributes
                    # no fabricated contour values to the shared range.
                    vectors = []
            for values in vectors:
                finite = np.asarray(values,dtype=float)
                finite = finite[np.isfinite(finite)]
                if len(finite):
                    lower, upper = min(lower,float(finite.min())),max(upper,float(finite.max()))
        bounds = (lower,upper) if lower != float("inf") else (0.,0.)
        self._component_range_cache[key] = bounds
        return bounds

    def _display_colour_range(self, component, lower, upper):
        if self._absolute_colour_component(component):
            return 0.,1.
        if self.colour_range_lock is not None and self.colour_range_lock.isChecked():
            return self._global_component_range(component)
        return lower,upper

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.gl_view = gl.GLViewWidget()
        self.gl_view.setBackgroundColor('#F8F9FA')                               
        self.gl_view.opts['distance'] = 3.0
        self.gl_view.installEventFilter(self)   
        layout.addWidget(self.gl_view, stretch=1)

        self.sidebar = QFrame()
        self.sidebar.setStyleSheet("""
            QFrame { 
                background-color: #FFFFFF; 
                border-left: 1px solid #DDDDDD;
            }
            QLabel { color: #555; font-family: 'Segoe UI', sans-serif; font-size: 11px; }
            QComboBox { 
                background: #FFFFFF; color: #333; border: 1px solid #CCC; 
                border-radius: 3px; padding: 4px; font-size: 12px;
            }
            QPushButton {
                background: #E0E0E0; color: #333; border: 1px solid #CCC; border-radius: 4px; 
                padding: 6px; font-weight: bold; font-size: 10px;
            }
            QPushButton:hover { background: #D0D0D0; }
        """)
        
        side_layout = QVBoxLayout(self.sidebar)
        side_layout.setContentsMargins(15, 20, 15, 20)
        side_layout.setSpacing(15)
        if not self._converged:
            self.incomplete_label = QLabel("INCOMPLETE ANALYSIS\nAccepted states; requested target was not reached.")
            self.incomplete_label.setWordWrap(True)
            self.incomplete_label.setStyleSheet("color: #A34B00; font-weight: bold;")
            side_layout.addWidget(self.incomplete_label)

        if self._history_steps:
            side_layout.addWidget(QLabel("SAVED ANALYSIS STATE"))
            self.step_combo = QComboBox()
            self.step_combo.addItems([self._step_label(number, step)
                                     for number, step in self._history_steps])
            self.step_combo.setCurrentIndex(len(self._history_steps)-1)
            self.step_combo.currentIndexChanged.connect(self._on_step_changed)
            side_layout.addWidget(self.step_combo)
            if len(self._history_steps) > 1:
                self.step_controls = QWidget()
                step_layout = QVBoxLayout(self.step_controls)
                step_layout.setContentsMargins(0,0,0,0)
                step_layout.setSpacing(6)
                self.step_slider = CaseBoundarySlider(Qt.Orientation.Horizontal)
                self.step_slider.setRange(0,len(self._history_steps)-1)
                self.step_slider.setValue(self._active_step_index)
                self.step_slider.valueChanged.connect(self._on_step_changed)
                step_layout.addWidget(self.step_slider)
                self.step_label = QLabel()
                self.step_label.setWordWrap(True)
                step_layout.addWidget(self.step_label)
                buttons = QHBoxLayout()
                self.previous_step_button = QPushButton("Prev")
                self.next_step_button = QPushButton("Next")
                self.play_button = QPushButton("Play")
                self.previous_step_button.clicked.connect(lambda: self._step_by(-1))
                self.next_step_button.clicked.connect(lambda: self._step_by(1))
                self.play_button.clicked.connect(self._toggle_playback)
                for button in (self.previous_step_button,self.play_button,self.next_step_button):
                    buttons.addWidget(button)
                step_layout.addLayout(buttons)
                self.playback_speed_combo = QComboBox()
                for label,speed in (("1x",1.),("2x",2.),("4x",4.)):
                    self.playback_speed_combo.addItem(label,speed)
                self.playback_speed_combo.setToolTip("Playback speed: 1x shows two saved states per second.")
                self.playback_speed_combo.currentIndexChanged.connect(self._on_playback_speed_changed)
                step_layout.addWidget(self.playback_speed_combo)
                self._build_step_extras(step_layout)
                side_layout.addWidget(self.step_controls)
                self._sync_step_controls(self._active_step_index)
                self._step_shortcuts = []
                self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                for target in (self,self.gl_view,self.step_slider,self.step_combo,
                               self.previous_step_button,self.next_step_button,self.play_button):
                    for key,callback in ((Qt.Key.Key_Left,lambda: self._step_by(-1)),
                                         (Qt.Key.Key_Right,lambda: self._step_by(1)),
                                         (Qt.Key.Key_Space,self._toggle_playback)):
                        shortcut = QShortcut(QKeySequence(key),target)
                        shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
                        shortcut.setAutoRepeat(False)
                        shortcut.activated.connect(callback)
                        self._step_shortcuts.append(shortcut)

        side_layout.addWidget(QLabel("RESULTS COMPONENT"))
        self.combo = QComboBox()
        components = self._available_components()
        self.combo.addItems(components or ["von_mises"])
        self.combo.currentTextChanged.connect(self._render)
        side_layout.addWidget(self.combo)
        if len(self._history_steps) > 1:
            self.colour_range_lock = QCheckBox("Lock colour range across steps")
            self.colour_range_lock.setChecked(self._absolute_colour_component(self.combo.currentText()))
            self.colour_range_lock.toggled.connect(self._on_colour_range_lock_changed)
            side_layout.addWidget(self.colour_range_lock)
        self.recovery_note = QLabel(
            "Solid contours smooth weighted integration-point means. "
            "Damage and crack indicators are not explicit physical cracks.")
        self.recovery_note.setWordWrap(True)
        side_layout.addWidget(self.recovery_note)
        self.phase_controls = QWidget()
        phase_layout = QVBoxLayout(self.phase_controls)
        phase_layout.setContentsMargins(0,0,0,0)
        self.chk_phase_band = QCheckBox("Show regularized fracture band")
        self.chk_phase_band.setChecked(True)
        self.chk_phase_band.toggled.connect(lambda: self._render(self.combo.currentText()))
        phase_layout.addWidget(self.chk_phase_band)
        phase_layout.addWidget(QLabel("Band iso phase (display threshold):"))
        self.phase_level = QDoubleSpinBox()
        self.phase_level.setRange(.05,.95); self.phase_level.setSingleStep(.05); self.phase_level.setValue(.5)
        self.phase_level.valueChanged.connect(lambda: self._render(self.combo.currentText()))
        phase_layout.addWidget(self.phase_level)
        self.fracture_note = QLabel("Band color: red = normal extension; blue = compression. "
            "Irreversible phase does not heal during closure. This is a diffuse fracture band, "
            "without a displacement jump, opening width or contact surface.")
        self.fracture_note.setWordWrap(True); phase_layout.addWidget(self.fracture_note)
        self.phase_controls.setVisible(bool(self._phase_values))
        side_layout.addWidget(self.phase_controls)
        self._build_damage_controls(side_layout)

        side_layout.addSpacing(10)
        line = QFrame(); line.setFrameShape(QFrame.Shape.HLine); line.setStyleSheet("color: #DDDDDD"); side_layout.addWidget(line)
        side_layout.addSpacing(10)

        side_layout.addWidget(QLabel("DEFLECTION SCALE"))
        self.lbl_scale = QLabel("Scale: 0.0x")
        self.lbl_scale.setStyleSheet("color: #333; font-weight: bold; font-family: Consolas;")
        side_layout.addWidget(self.lbl_scale)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 500) 
        self.slider.setValue(0)
        
        self.slider.setStyleSheet("""
            QSlider::groove:horizontal { height: 4px; background: #DDDDDD; border-radius: 2px; }
            QSlider::handle:horizontal { background: #666666; width: 14px; margin: -5px 0; border-radius: 7px; }
        """)
        self.slider.valueChanged.connect(self._on_scale_changed)
        side_layout.addWidget(self.slider)

        btn_lay = QHBoxLayout()
        btn_reset = QPushButton("REAL (0x)")
        btn_reset.clicked.connect(lambda: self.slider.setValue(0))
        btn_auto = QPushButton("MAX (100x)")
        btn_auto.clicked.connect(lambda: self.slider.setValue(100))
        btn_lay.addWidget(btn_reset)
        btn_lay.addWidget(btn_auto)
        side_layout.addLayout(btn_lay)

        side_layout.addSpacing(10)
        line2 = QFrame(); line2.setFrameShape(QFrame.Shape.HLine); line2.setStyleSheet("color: #DDDDDD"); side_layout.addWidget(line2)
        side_layout.addSpacing(10)

        side_layout.addWidget(QLabel("SECTION CUT"))

        axis_btn_lay = QHBoxLayout()
        self._cut_axis_btns = []
        for i, ax in enumerate(["X", "Y", "Z"]):
            btn = QPushButton(ax)
            btn.setCheckable(True)
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda checked, idx=i: self._on_cut_axis_changed(idx))
            self._cut_axis_btns.append(btn)
            axis_btn_lay.addWidget(btn)
        self._cut_axis_btns[0].setChecked(True)   
        self._update_axis_btn_styles()
        side_layout.addLayout(axis_btn_lay)

        self._cut_slider = QSlider(Qt.Orientation.Horizontal)
        self._cut_slider.setRange(0, 1000)
        self._cut_slider.setValue(1000)
        self._cut_slider.setStyleSheet("""
            QSlider::groove:horizontal { height: 4px; background: #DDDDDD; border-radius: 2px; }
            QSlider::handle:horizontal { background: #666666; width: 14px; margin: -5px 0; border-radius: 7px; }
        """)
        self._cut_slider.valueChanged.connect(self._on_cut_slider_changed)
        side_layout.addWidget(self._cut_slider)

        self._cut_lbl = QLabel("Cut: OFF")
        self._cut_lbl.setStyleSheet("color: #888; font-family: Consolas; font-size: 10px;")
        side_layout.addWidget(self._cut_lbl)

        btn_cut_row = QHBoxLayout()
        btn_cut_on  = QPushButton("ENABLE")
        btn_cut_on.clicked.connect(lambda: self._set_cut_enabled(True))
        btn_cut_off = QPushButton("RESET")
        btn_cut_off.clicked.connect(lambda: self._set_cut_enabled(False))
        btn_cut_row.addWidget(btn_cut_on)
        btn_cut_row.addWidget(btn_cut_off)
        side_layout.addLayout(btn_cut_row)

        side_layout.addSpacing(10)
        line3 = QFrame(); line3.setFrameShape(QFrame.Shape.HLine); line3.setStyleSheet("color: #DDDDDD"); side_layout.addWidget(line3)
        side_layout.addSpacing(10)

        side_layout.addWidget(QLabel("ELEMENT QUERY  [dbl-click]"))
        self._query_lbl = QLabel("—")
        self._query_lbl.setWordWrap(True)
        self._query_lbl.setStyleSheet(
            "color: #000000; font-family: Consolas; font-size: 10px; "
            "background: #F8F9FA; border: 1px solid #CCCCCC; border-radius: 4px; padding: 6px;"
        )
        side_layout.addWidget(self._query_lbl)

        side_layout.addStretch()

        self.colorbar = ColorBar(label="STRESS (Pa)")
        self.stats_label = QLabel()
        
        self.stats_label.setStyleSheet("color: #333; font-family: Consolas; font-size: 10px; background: rgba(255,255,255,220); padding: 6px; border-radius: 4px; border: 1px solid #ccc;")
                                                                      
        overlay_layout = QVBoxLayout(self.gl_view)
        overlay_layout.setContentsMargins(20, 20, 20, 20)
        overlay_layout.addStretch()                                   
        overlay_layout.addWidget(self.colorbar, alignment=Qt.AlignmentFlag.AlignLeft)
        overlay_layout.addWidget(self.stats_label, alignment=Qt.AlignmentFlag.AlignLeft)

        from PyQt6.QtWidgets import QScrollArea

        scroll = QScrollArea()
        scroll.setWidget(self.sidebar)
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(200)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet("""
            QScrollArea { background-color: #FFFFFF; border-left: 1px solid #DDDDDD; border-top: none; border-bottom: none; border-right: none; }
            QScrollBar:vertical { background: #F0F0F0; width: 6px; border-radius: 3px; }
            QScrollBar::handle:vertical { background: #CCCCCC; border-radius: 3px; min-height: 20px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
        """)
        layout.addWidget(scroll)
        if len(self._history_steps) > 1:
            self._fit_history_sidebar()
        self._build_history_plot()

    def _fit_history_sidebar(self):
        # Saved-state labels can be much wider than the fixed sidebar. Keep
        # their full text in the popup/tooltip while the controls fit its view.
        for combo in (self.step_combo,self.combo,self.playback_speed_combo):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(10)
            combo.setMinimumWidth(0)
            policy = combo.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
            combo.setSizePolicy(policy)
            combo.view().setTextElideMode(Qt.TextElideMode.ElideNone)
            popup_width = max((combo.fontMetrics().horizontalAdvance(combo.itemText(i))
                               for i in range(combo.count())),default=0)+40
            combo.view().setMinimumWidth(popup_width)
        for checkbox,caption in ((self.colour_range_lock,"Lock colour range across steps"),
                                 (self.chk_phase_band,"Show regularized fracture band")):
            lines, line = [], ""
            for word in caption.split():
                proposed = (line+" "+word).strip()
                if line and checkbox.fontMetrics().horizontalAdvance(proposed) > 128:
                    lines.append(line)
                    line = word
                else:
                    line = proposed
            checkbox.setText("\n".join(lines+[line]))
            checkbox.setToolTip(caption)
        for label in self.sidebar.findChildren(QLabel):
            label.setWordWrap(True)
            policy = label.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
            label.setSizePolicy(policy)
        for widget_type in (QCheckBox,QPushButton):
            for widget in self.sidebar.findChildren(widget_type):
                policy = widget.sizePolicy()
                policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
                widget.setSizePolicy(policy)

    def _on_scale_changed(self, val):
        self.scale_factor = float(val)
        self.lbl_scale.setText(f"Scale: {val:>.1f}x")
        
        if hasattr(self, 'mesh_item') and hasattr(self, 'base_verts'):
            new_verts = self.base_verts + self.delta_verts * self.scale_factor
            self.current_verts = new_verts                               
            self.mesh_item.setMeshData(
                vertexes=new_verts, 
                faces=self.faces, 
                vertexColors=self.colors
            )
            self._update_highlight()
            self._update_reinforcement_geometry()
            self._update_phase_geometry()
            self._update_damage_geometry()

    def _get_stress_array(self, component):
        if component == WIDTH_COMPONENT:
            values = equivalent_crack_width(self.results)
            self._elem_weights = [np.asarray(record.get('integration_weights', [point.get('weight', 1.) for point in record['integration_points']])) for record in self.results]
            return values
        values, self._elem_weights = result_component_values(self.results, component)
        return values

    def _contour_node_values(self, component, elements, node_count):
        try:
            self._elem_stress_arr = self._get_stress_array(component)
        except (KeyError,ValueError,IndexError):
            if len(self._history_steps) <= 1:
                raise
            self._elem_stress_arr = None
            return None,0.,0.
        recovery = hex8_element_to_node_stresses if self._hex_mesh else element_to_node_stresses
        node_values = recovery(
            self._elem_stress_arr,node_count,[element["node_indices"] for element in elements],
            integration_weights=self._elem_weights,
            element_volumes=[float(record.get("volume",weights.sum()))
                             for record,weights in zip(self.results,self._elem_weights)])
        integration_values = np.concatenate(self._elem_stress_arr)
        return node_values,float(integration_values.min()),float(integration_values.max())

    def _surface_geometry(self, coords, show_translucent_band):
        if self._filter_active():
            return self._filtered_surface_geometry(coords)
        if self._hex_mesh:
            return self._hex_surface_geometry(coords,show_translucent_band)
        key = (bool(self.cut_enabled),self.cut_axis if self.cut_enabled else None,
               self.cut_value if self.cut_enabled else None,bool(show_translucent_band))
        if key in self._surface_geometry_cache:
            return self._surface_geometry_cache[key]
        vertex_nodes, face_elements = [], []
        for elem_idx,element in enumerate(self.dm.elements):
            indices = element["node_indices"]
            tet_faces = tetrahedron_surface_triangles(len(indices))
            if self.cut_enabled and not np.any(coords[indices,self.cut_axis] <= self.cut_value+1e-9):
                continue
            for face_number,face in enumerate(tet_faces):
                if show_translucent_band and not self.cut_enabled:
                    corner_face = self._corner_faces[face_number//4 if len(indices) == 10 else face_number]
                    if self._surface_face_counts[tuple(sorted(indices[i] for i in corner_face))] != 1:
                        continue
                nodes = [indices[i] for i in face]
                if self.cut_enabled and np.all(coords[nodes,self.cut_axis] > self.cut_value+1e-9):
                    continue
                vertex_nodes.extend(nodes)
                face_elements.append(elem_idx)
        vertex_nodes = np.asarray(vertex_nodes,dtype=int)
        base = np.asarray(coords[vertex_nodes],dtype=np.float32).reshape(-1,3)
        faces = np.arange(len(base),dtype=np.uint32).reshape(-1,3)
        geometry = vertex_nodes,base,faces,np.asarray(face_elements,dtype=int)
        self._surface_geometry_cache[key] = geometry
        while self._surface_geometry_cache and (len(self._surface_geometry_cache) > 4 or
                sum(DerivedGeometryCache._bytes(value) for value in self._surface_geometry_cache.values()) > 32*1024*1024):
            del self._surface_geometry_cache[next(iter(self._surface_geometry_cache))]
        return geometry


    def _hex_surface_geometry(self,coords,show_translucent_band):
        key = ('Hex8',bool(self.cut_enabled),self.cut_axis if self.cut_enabled else None,
               self.cut_value if self.cut_enabled else None,bool(show_translucent_band))
        if key in self._surface_geometry_cache:
            return self._surface_geometry_cache[key]
        vertex_nodes, face_elements = [], []
        for owner,element in enumerate(self.dm.elements):
            indices = element['node_indices']
            if self.cut_enabled and not np.any(coords[indices,self.cut_axis] <= self.cut_value+1e-9):
                continue
            for face in HEX_FACES:
                nodes = [indices[index] for index in face]
                if show_translucent_band and not self.cut_enabled and self._surface_face_counts[tuple(sorted(nodes))] != 1:
                    continue
                for triangle in split_quad(nodes):
                    if self.cut_enabled and np.all(coords[list(triangle),self.cut_axis] > self.cut_value+1e-9):
                        continue
                    vertex_nodes.extend(triangle)
                    face_elements.append(owner)
        vertex_nodes = np.asarray(vertex_nodes,dtype=int)
        base = np.asarray(coords[vertex_nodes],dtype=np.float32).reshape(-1,3)
        faces = np.arange(len(base),dtype=np.uint32).reshape(-1,3)
        geometry = vertex_nodes,base,faces,np.asarray(face_elements,dtype=int)
        self._surface_geometry_cache[key] = geometry
        while self._surface_geometry_cache and (len(self._surface_geometry_cache) > 4 or
                sum(DerivedGeometryCache._bytes(value) for value in self._surface_geometry_cache.values()) > 32*1024*1024):
            del self._surface_geometry_cache[next(iter(self._surface_geometry_cache))]
        return geometry

    def _render(self, component):
        self._sync_colour_range_lock(component)
        self._current_component = component
        self._sync_damage_control_availability()
        reuse_geometry = self._hex_mesh or len(self._history_steps) > 1 or self._filter_active()
        if not reuse_geometry or not component.startswith("reinforcement_"):
            for item, _, _, _ in self._reinforcement_items:
                if item in self.gl_view.items:
                    self.gl_view.removeItem(item)
            self._reinforcement_items = []
        if not reuse_geometry:
            for item in list(self.gl_view.items):
                if isinstance(item, GLMeshItem):
                    if hasattr(self, '_cut_plane_item') and item is self._cut_plane_item:
                        continue
                    self.gl_view.removeItem(item)

        nodes    = self.dm.nodes
        elements = self.dm.elements
        n_nodes  = len(nodes)

        if reuse_geometry and self._base_node_coords is not None:
            coords = self._base_node_coords
        else:
            coords = np.zeros((n_nodes, 3))
            for node in nodes:
                coords[node['idx']] = node['coords']
            if reuse_geometry:
                self._base_node_coords = coords

        reinforcement_component = component.startswith("reinforcement_")
        band_component = component == "band_normal_strain"
        displacement_component = self._displacement_component(component)
        show_translucent_band = band_component or (component == "phase" and self._phase_values
                                                     and self.chk_phase_band.isChecked())
        show_translucent_band = bool(show_translucent_band or
            (self.chk_damage_surface.isEnabled() and self.chk_damage_surface.isChecked()) or
            (self.chk_strain_glyphs.isEnabled() and self.chk_strain_glyphs.isChecked()))
        is_preview_only = (len(self.results) == 0 and not reinforcement_component and not band_component)
        missing_component = False

        if displacement_component:
            node_values = self._displacement_values(component,self.U_full)
            self._elem_stress_arr = [node_values[element["node_indices"]] for element in elements]
            self._elem_weights = [np.ones(len(values)) for values in self._elem_stress_arr]
            ip_min,ip_max = float(node_values.min()),float(node_values.max())
            vmin,vmax = self._display_colour_range(component,ip_min,ip_max)
            node_colors,_,_ = stress_to_colors(node_values,vmin=vmin,vmax=vmax)
        elif is_preview_only or reinforcement_component or band_component:
            self._elem_stress_arr = None
            node_colors = np.full((n_nodes, 4), [0.55, 0.65, 0.72, 1.0], dtype=np.float32)
            vmin, vmax  = 0.0, 0.0
        else:
            node_stress,ip_min,ip_max = self._contour_node_values(component,elements,n_nodes)
            missing_component = node_stress is None
            vmin,vmax = ip_min,ip_max
            if component == "phase" and self._phase_values:
                # Phase is an actual continuous nodal unknown, unlike local IP damage.
                node_stress = phase_display_values(elements,self._phase_values,n_nodes)
            if component in ("tensile_damage", "compression_damage", "crack_indicator", "phase", "degradation"):
                # Damage has an absolute physical scale. A uniformly damaged
                # patch must not look blue simply because its minimum is one.
                vmin, vmax = 0.0, 1.0
            vmin,vmax = self._display_colour_range(component,vmin,vmax)
            if node_stress is None:
                node_colors = np.full((n_nodes,4),[.55,.65,.72,1.],dtype=np.float32)
            else:
                node_colors, _, _ = stress_to_colors(np.where(np.isfinite(node_stress),node_stress,0.), vmin=vmin, vmax=vmax)
            if component == "phase" and self._phase_values:
                node_colors[~np.isfinite(node_stress)] = [0.55,0.65,0.72,1.]
                                                                                 
        if not reuse_geometry or self._node_coords_arr is None:
            self._node_coords_arr = coords.astype(np.float32)
        if self.U_full is not None:
            disp = np.zeros((n_nodes, 3), dtype=np.float32)
            for node in nodes:
                i = node['idx']
                disp[i] = self.U_full[i*3 : i*3+3]
            self._node_disp_arr = disp

        self._model_min = coords.min(axis=0)
        self._model_max = coords.max(axis=0)
        if self.cut_value == 0.0 and (len(self._history_steps) <= 1 or not self._cut_default_initialized):
            self.cut_value = float(self._model_max[self.cut_axis])
            self._cut_default_initialized = True

        if reuse_geometry:
            vertex_nodes,self.base_verts,self.faces,self.face_to_elem = self._surface_geometry(coords,show_translucent_band)
            self.colors = np.asarray(node_colors[vertex_nodes],dtype=np.float32).reshape(-1,4)
            self.delta_verts = (self._node_disp_arr[vertex_nodes].copy() if self.U_full is not None
                                else np.zeros_like(self.base_verts))
        else:
            all_verts, all_colors, all_deltas = [], [], []
            face_elem_mapping = []
            for elem_idx, el in enumerate(elements):
                ni = el['node_indices']
                tet_faces = tetrahedron_surface_triangles(len(ni))
                if self.cut_enabled:
                    ax = self.cut_axis
                    keep = any(coords[ni[fi]][ax] <= self.cut_value + 1e-9
                               for f in tet_faces for fi in f)
                    if not keep:
                        continue
                for face_number,f in enumerate(tet_faces):
                    if show_translucent_band and not self.cut_enabled:
                        corner_face = self._corner_faces[face_number//4 if len(ni) == 10 else face_number]
                        if self._surface_face_counts[tuple(sorted(ni[i] for i in corner_face))] != 1:
                            continue
                    if self.cut_enabled:
                        ax = self.cut_axis
                        if all(coords[ni[fi]][ax] > self.cut_value + 1e-9 for fi in f):
                            continue
                    for fi in f:
                        n_idx = ni[fi]
                        all_verts.append(coords[n_idx])
                        all_colors.append(node_colors[n_idx])
                        if self.U_full is not None:
                            dx = self.U_full[n_idx*3]
                            dy = self.U_full[n_idx*3+1]
                            dz = self.U_full[n_idx*3+2]
                            all_deltas.append([dx,dy,dz])
                    face_elem_mapping.append(elem_idx)
            self.face_to_elem = np.array(face_elem_mapping, dtype=int)
            self.base_verts = np.asarray(all_verts, dtype=np.float32).reshape(-1, 3)
            self.colors = np.asarray(all_colors, dtype=np.float32).reshape(-1, 4)
            self.delta_verts = (np.asarray(all_deltas,dtype=np.float32).reshape(-1,3) if self.U_full is not None
                                else np.zeros_like(self.base_verts))
            self.faces = np.arange(len(self.base_verts),dtype=np.uint32).reshape(-1,3)
        self.current_verts = self.base_verts + self.delta_verts * self.scale_factor

        if show_translucent_band:
            self.colors[:,3] = .18
        if reuse_geometry and hasattr(self,"mesh_item"):
            self.mesh_item.setMeshData(vertexes=self.current_verts,faces=self.faces,
                                      vertexColors=self.colors,drawEdges=not show_translucent_band)
        else:
            self.mesh_item = GLMeshItem(
                vertexes=self.current_verts, faces=self.faces,
                faceColors=None, vertexColors=self.colors,
                smooth=True, drawEdges=not show_translucent_band,
                edgeColor=(0.15, 0.15, 0.15, 0.6),
            )
        self.mesh_item.setGLOptions('translucent' if show_translucent_band else 'opaque')
        if self.mesh_item not in self.gl_view.items:
            self.gl_view.addItem(self.mesh_item)

        self._update_highlight()
        if reinforcement_component:
            vmin, vmax = self._render_reinforcement(component)
            ip_min,ip_max = self._current_reinforcement_range
        band_values = self._render_phase_band(component)
        if band_component:
            ip_min,ip_max = (float(band_values.min()),float(band_values.max())) if len(band_values) else (0.,0.)
            vmin,vmax = self._display_colour_range(component,ip_min,ip_max)
        self._update_recovery_note()
        self._render_damage_extras()

        if not hasattr(self, '_camera_set') and len(self.base_verts):
            centre = self.base_verts.mean(axis=0)
            span   = float(np.max(self.base_verts.max(axis=0) - self.base_verts.min(axis=0)))
            self.gl_view.opts['center']    = pg.Vector(float(centre[0]),
                                                        float(centre[1]),
                                                        float(centre[2]))
            self.gl_view.opts['distance']  = max(span * 3.0, 1.0)
            self.gl_view.opts['elevation'] = 25
            self.gl_view.opts['azimuth']   = -120
            self._camera_set = True

        if is_preview_only:
            self.colorbar.update_range(0, 1, "MESH PREVIEW")
            self.stats_label.setText(
                f"MESH PREVIEW\n(run full analysis for stress)\n\n"
                f"Nodes: {n_nodes}\nElems: {len(elements)}"
            )
        else:
            self.colorbar.update_range(vmin, vmax, f"{component} ({self._component_unit(component)})")
            if not reuse_geometry and not self._absolute_colour_component(component):
                ip_min, ip_max = vmin, vmax
            self.stats_label.setText(
                f"{'Node' if displacement_component else 'IP'} Min: {ip_min:.3e}\n"
                f"{'Node' if displacement_component else 'IP'} Max: {ip_max:.3e}\n\n"
                f"Nodes: {n_nodes}\nElems: {len(elements)}"
            )
            if missing_component:
                self.stats_label.setText(f"{component}: not stored in this saved state\n"
                                         f"Nodes: {n_nodes}\nElems: {len(elements)}")
            if component == "phase" and self._phase_values:
                self.stats_label.setText(f"Corner phase Min: {min(self._phase_values.values()):.3e}\n"
                    f"Corner phase Max: {max(self._phase_values.values()):.3e}\n"
                    f"Nodes: {n_nodes}\nElems: {len(elements)}")
            elif band_component:
                self.stats_label.setText(f"Band normal strain Min: {ip_min:.3e}\nMax: {ip_max:.3e}")
        if self._phase_values:
            self.stats_label.setText(self.stats_label.text()+f"\nBand iso phase: {self.phase_level.value():.2f}; "
                f"{len(band_values)} contour triangles")
        if self._active_step_index is not None:
            number, step = self._history_steps[self._active_step_index]
            self.stats_label.setText(self._step_label(number, step)+"\n"+self.stats_label.text())
        if not self._converged:
            self.stats_label.setText("INCOMPLETE ANALYSIS\n"+self.stats_label.text())
        if self._selected_elem_idx is not None:
            self._update_element_query()

    def _update_recovery_note(self):
        reinforcement = self._current_component.startswith("reinforcement_")
        records = self.reinforcement_results if reinforcement else self.results
        points = [point for record in records for point in record.get("integration_points", [])]
        finite = any(point.get("strain_measure") == "green_lagrange" for point in points)
        stress_measures = {point.get("stress_measure","cauchy") for point in points}
        stress_label = ("Cauchy stress" if stress_measures == {"cauchy"} else
                        "second Piola-Kirchhoff stress" if stress_measures <= {"second_piola_kirchhoff","second_piola"}
                        else "mixed stress measures (see integration-point records)")
        note = ("Green-Lagrange strain; "+stress_label+". " if finite else "Small-strain continuum results. ")
        if reinforcement:
            note = "Reinforcement axial "+("Green-Lagrange strain; "+stress_label+". " if finite
                                           else "strain and stress. ")
        note += "Stress and strain contours smooth weighted integration-point means. "
        if self._phase_values:
            note += "Phase uses the actual corner-linear field; tensile_energy is current W+ (J/m^3). "
            note += "Tensile damage here denotes stiffness degradation, not a separate damage law."
        else:
            note += "Damage and crack indicators are not explicit physical cracks."
        if self._current_component == WIDTH_COMPONENT:
            note += ' Equivalent crack width is an estimate: tensile damage × kappa_t × characteristic length, not a measured opening.'
        self.recovery_note.setText(note)

    def _render_phase_band(self, component):
        previous_item = self._phase_item
        self._phase_item = None
        if not self._phase_values or (not self.chk_phase_band.isChecked() and component != "band_normal_strain"):
            if len(self._history_steps) > 1 and previous_item in self.gl_view.items:
                self.gl_view.removeItem(previous_item)
            return np.array([])
        elements = self._phase_elements(self.results)
        base,displacement,owners,normal_strain = phase_isosurface(
            elements,self._phase_values,self.U_full,self.phase_level.value())
        triangles = base.reshape(-1,3,3)
        if self.cut_enabled and len(triangles):
            keep = np.any(triangles[:,:,self.cut_axis] <= self.cut_value+1e-9,axis=1)
            base=triangles[keep].reshape(-1,3)
            displacement=displacement.reshape(-1,3,3)[keep].reshape(-1,3)
            owners=owners[keep]; normal_strain=normal_strain[keep]
        self._phase_base_verts,self._phase_deltas = base,displacement
        self._phase_owners,self._phase_normal_strain = owners,normal_strain
        self._phase_faces = np.arange(len(base),dtype=np.uint32).reshape(-1,3)
        if not len(base):
            if len(self._history_steps) > 1 and previous_item in self.gl_view.items:
                self.gl_view.removeItem(previous_item)
            return normal_strain
        if component == "band_normal_strain":
            bounds = self._display_colour_range(component,float(normal_strain.min()),float(normal_strain.max()))
            colors,_,_ = stress_to_colors(np.repeat(normal_strain,3),vmin=bounds[0],vmax=bounds[1])
        else:
            colors=np.tile([.55,.55,.55,1.],(len(base),1))
            colors[np.repeat(normal_strain > 0,3)] = [1.,.15,.05,1.]
            colors[np.repeat(normal_strain < 0,3)] = [.05,.25,1.,1.]
        self._phase_colors = colors
        if len(self._history_steps) > 1 and previous_item is not None:
            self._phase_item = previous_item
            self._phase_item.setMeshData(vertexes=base+displacement*self.scale_factor,
                                        faces=self._phase_faces,vertexColors=colors)
        else:
            self._phase_item = GLMeshItem(vertexes=base+displacement*self.scale_factor,
                faces=self._phase_faces,vertexColors=colors,smooth=False,drawEdges=False)
        self._phase_item.setGLOptions('opaque')
        if self._phase_item not in self.gl_view.items:
            self.gl_view.addItem(self._phase_item)
        return normal_strain

    def _update_phase_geometry(self):
        if self._phase_item is not None:
            self._phase_item.setMeshData(vertexes=self._phase_base_verts+self._phase_deltas*self.scale_factor,
                faces=self._phase_faces,vertexColors=self._phase_colors)

    def _render_reinforcement(self, component):
        """Display axial bar integration-point stresses/strains on line segments."""
        field = "stress" if component == "reinforcement_stress" else "strain"
        vectors = [np.asarray([p[field] for p in bar["integration_points"]], dtype=float)
                   for bar in self.reinforcement_results]
        all_values = np.concatenate(vectors) if vectors else np.array([])
        self._current_reinforcement_range = ((float(all_values.min()),float(all_values.max()))
                                            if len(all_values) else (0.,0.))
        vmin,vmax = self._display_colour_range(component,*self._current_reinforcement_range)
        if self._reinforcement_geometry is None:
            hosts = {el["id"]: el for el in self.dm.elements}
            self._reinforcement_geometry = []
            for bar in self.reinforcement_results:
                host = hosts[bar["host_element_id"]]
                kin = _solid_host_kinematics(host) if len(self._history_steps) <= 1 else None
                coordinates = np.asarray([bar["start"]] + [p["coordinates"] for p in
                    bar["integration_points"]] + [bar["end"]], dtype=float)
                displacements = np.zeros_like(coordinates)
                if self.U_full is not None:
                    indices = np.asarray(host["node_indices"])
                    host_u = np.asarray(self.U_full)[(indices[:, None]*3+np.arange(3)).ravel()].reshape(len(indices),3)
                    if len(self._history_steps) > 1:
                        host_key = (host["id"],np.asarray(host["coords"]).dtype.str,
                                    np.asarray(host["coords"]).tobytes())
                        key = host_key+(coordinates.tobytes(),)
                        interpolation = self._bar_interpolation_cache.get(key)
                        if interpolation is None:
                            kin = self._bar_host_kinematics.get(host_key)
                            if kin is None:
                                kin = _solid_host_kinematics(host)
                                self._bar_host_kinematics[host_key] = kin
                            interpolation = np.vstack([kin.evaluate(kin.natural_coordinates(position))[0]
                                                       for position in coordinates])
                            self._bar_interpolation_cache[key] = interpolation
                            while self._bar_interpolation_cache and (len(self._bar_interpolation_cache) > max(4,2*len(self.reinforcement_results)) or
                                    sum(DerivedGeometryCache._bytes(value) for value in self._bar_interpolation_cache.values()) > 32*1024*1024):
                                del self._bar_interpolation_cache[next(iter(self._bar_interpolation_cache))]
                        displacements = interpolation @ host_u
                    else:
                        for q, position in enumerate(coordinates):
                            natural = kin.natural_coordinates(position)
                            N, _, _ = kin.evaluate(natural)
                            displacements[q] = N @ host_u
                self._reinforcement_geometry.append((coordinates, displacements))
        previous_items = self._reinforcement_items
        self._reinforcement_items = []
        for number,(values, (base, displacement)) in enumerate(zip(vectors,self._reinforcement_geometry)):
            padded = np.r_[values[0], values, values[-1]]
            colors, _, _ = stress_to_colors(padded, vmin, vmax)
            if len(self._history_steps) > 1 and number < len(previous_items):
                item = previous_items[number][0]
                item.setData(pos=base+displacement*self.scale_factor,color=colors)
            else:
                item = gl.GLLinePlotItem(pos=base+displacement*self.scale_factor,
                                         color=colors, width=3, antialias=True, mode="line_strip")
            if item not in self.gl_view.items:
                self.gl_view.addItem(item)
            self._reinforcement_items.append((item, base, displacement, colors))
        for item,_,_,_ in previous_items[len(self._reinforcement_items):]:
            if item in self.gl_view.items:
                self.gl_view.removeItem(item)
        return vmin, vmax

    def _update_reinforcement_geometry(self):
        for item, base, displacement, colors in self._reinforcement_items:
            item.setData(pos=base+displacement*self.scale_factor, color=colors)
                  
    def _update_axis_btn_styles(self):
        for i, btn in enumerate(self._cut_axis_btns):
            if btn.isChecked():
                btn.setStyleSheet(
                    "background: #0078D7; color: #fff; border: none; border-radius: 4px; "
                    "padding: 4px; font-weight: bold; font-size: 11px;"
                )
            else:
                btn.setStyleSheet(
                    "background: #E0E0E0; color: #333; border: 1px solid #CCC; border-radius: 4px; "
                    "padding: 4px; font-size: 11px;"
                )

    def _on_cut_axis_changed(self, axis_id):
        self.cut_axis = axis_id
        for i, btn in enumerate(self._cut_axis_btns):
            btn.setChecked(i == axis_id)
        self._update_axis_btn_styles()
        if hasattr(self, '_model_min'):
            self.cut_value = float(self._model_max[axis_id])
            self._cut_slider.setValue(1000)
        if self.cut_enabled:
            self._render(self._current_component)
            self._update_cut_plane()

    def _on_cut_slider_changed(self, val):
        if not hasattr(self, '_model_min'):
            return
        lo = float(self._model_min[self.cut_axis])
        hi = float(self._model_max[self.cut_axis])
        self.cut_value = lo + (val / 1000.0) * (hi - lo)
        ax_name = ["X", "Y", "Z"][self.cut_axis]
        self._cut_lbl.setText(f"Cut {ax_name}: {self.cut_value:.3f} m")
        self._cut_lbl.setStyleSheet("color: #eee; font-family: Consolas; font-size: 10px;")
        if self.cut_enabled:
            self._render(self._current_component)
            self._update_cut_plane()

    def _set_cut_enabled(self, enabled):
        self.cut_enabled = enabled
        if not enabled:
            self._cut_slider.setValue(1000)
            self._cut_lbl.setText("Cut: OFF")
            self._cut_lbl.setStyleSheet("color: #888; font-family: Consolas; font-size: 10px;")
            self._remove_cut_plane()
        else:
            self._update_cut_plane()
        self._render(self._current_component)

    def _update_cut_plane(self):
        self._remove_cut_plane()
        if not hasattr(self, '_model_min') or not self.cut_enabled:
            return

        mn = self._model_min
        mx = self._model_max
        pad = (mx - mn).max() * 0.05   
        v   = self.cut_value
        ax  = self.cut_axis

        if ax == 0:   
            corners = np.array([
                [v, mn[1]-pad, mn[2]-pad],
                [v, mx[1]+pad, mn[2]-pad],
                [v, mx[1]+pad, mx[2]+pad],
                [v, mn[1]-pad, mx[2]+pad],
            ], dtype=np.float32)
        elif ax == 1: 
            corners = np.array([
                [mn[0]-pad, v, mn[2]-pad],
                [mx[0]+pad, v, mn[2]-pad],
                [mx[0]+pad, v, mx[2]+pad],
                [mn[0]-pad, v, mx[2]+pad],
            ], dtype=np.float32)
        else:         
            corners = np.array([
                [mn[0]-pad, mn[1]-pad, v],
                [mx[0]+pad, mn[1]-pad, v],
                [mx[0]+pad, mx[1]+pad, v],
                [mn[0]-pad, mx[1]+pad, v],
            ], dtype=np.float32)

        faces  = np.array([[0,1,2],[0,2,3]], dtype=np.uint32)
        color  = np.array([[0.4, 0.7, 1.0, 0.25]] * 4, dtype=np.float32)

        self._cut_plane_item = GLMeshItem(
            vertexes=corners, faces=faces,
            vertexColors=color, smooth=False, drawEdges=True,
            edgeColor=(0.5, 0.8, 1.0, 0.6),
        )
        self._cut_plane_item.setGLOptions('translucent')
        self.gl_view.addItem(self._cut_plane_item)

    def _remove_cut_plane(self):
        if hasattr(self, '_cut_plane_item') and self._cut_plane_item is not None:
            if self._cut_plane_item in self.gl_view.items:
                self.gl_view.removeItem(self._cut_plane_item)
            self._cut_plane_item = None

    def eventFilter(self, obj, event):
        if obj is self.gl_view:
            if event.type() == QEvent.Type.MouseButtonDblClick:
                self._on_canvas_click(event)
                return True
        return super().eventFilter(obj, event)

    def _on_canvas_click(self, event):
        """Double-click: cast a 3D ray to pick the exact visible element face."""
        if not hasattr(self, 'current_verts') or self.current_verts is None:
            return

        try:
            pos = event.position()
            mx, my = float(pos.x()), float(pos.y())
        except AttributeError:
            mx, my = float(event.x()), float(event.y())

        w, h = self.gl_view.width(), self.gl_view.height()
        opts = self.gl_view.opts
        dist = float(opts['distance'])
        az   = np.radians(float(opts['azimuth']))
        el   = np.radians(float(opts['elevation']))
        cx   = float(opts['center'].x())
        cy   = float(opts['center'].y())
        cz   = float(opts['center'].z())
        fov  = float(opts.get('fov', 60))
        aspect = w / max(h, 1)

        fwd = np.array([
            -(np.cos(el) * np.cos(az)),
            -(np.cos(el) * np.sin(az)),
            -np.sin(el),
        ])
        world_up = np.array([0.0, 0.0, 1.0])
        if abs(fwd[2]) > 0.95:
            world_up = np.array([0.0, 1.0, 0.0])
        right = np.cross(fwd, world_up); right /= np.linalg.norm(right)
        up    = np.cross(right, fwd)
        cam   = np.array([cx, cy, cz]) - fwd * dist

        if fov < 1.0:                        
            world_y = (0.5 - my / h) * dist
            world_x = (mx / w - 0.5) * dist * aspect
            O = cam + world_x * right + world_y * up
            D = fwd
        else:                      
            ndc_x = (mx / w - 0.5) * 2.0
            ndc_y = (0.5 - my / h) * 2.0
            f_val = 1.0 / np.tan(np.radians(fov) / 2.0)
            D = fwd + (ndc_x * aspect / f_val) * right + (ndc_y / f_val) * up
            D /= np.linalg.norm(D)
            O = cam

        V0 = self.current_verts[self.faces[:, 0]]
        V1 = self.current_verts[self.faces[:, 1]]
        V2 = self.current_verts[self.faces[:, 2]]

        E1 = V1 - V0
        E2 = V2 - V0
        P = np.cross(D, E2)
        det = np.sum(E1 * P, axis=1)

        eps = 1e-8
        valid = np.abs(det) > eps

        inv_det = np.zeros_like(det)
        inv_det[valid] = 1.0 / det[valid]
        
        T = O - V0
        u = np.sum(T * P, axis=1) * inv_det
        valid &= (u >= 0.0) & (u <= 1.0)

        Q = np.cross(T, E1)
        v = np.sum(D * Q, axis=1) * inv_det
        valid &= (v >= 0.0) & (u + v <= 1.0)

        t = np.sum(E2 * Q, axis=1) * inv_det
        valid &= (t > eps)

        if not np.any(valid):
            self._selected_elem_idx = None
            self._update_highlight()
            self._query_lbl.setText("—")
            return

        valid_idx = np.where(valid)[0]
        hit_t = t[valid_idx]
        closest_hit_idx = valid_idx[np.argmin(hit_t)]
        hit_elem_idx = self.face_to_elem[closest_hit_idx]

        self._selected_elem_idx = hit_elem_idx
        self._update_highlight()
        self._update_element_query()

    def _update_element_query(self):
        hit_elem_idx = self._selected_elem_idx
        if hit_elem_idx is None:
            return

        el_data  = self.dm.elements[hit_elem_idx]
        node_ids = [self.dm.nodes[ni].get('id', ni+1) for ni in el_data['node_indices']]

        if self._elem_stress_arr is None:
            self._query_lbl.setText(
                f"ELEMENT #{el_data.get('id', hit_elem_idx+1)}\n"
                f"Type: Tetra\n"
                f"Nodes: {node_ids}\n\n"
                f"(No stress — run full\nanalysis first)"
            )
            return

        s_val = self._elem_stress_arr[hit_elem_idx]
        comp  = self._current_component
        
        disp_str = ""
        if self._node_disp_arr is not None:
            ni = el_data['node_indices']
            avg_d = np.mean(self._node_disp_arr[ni], axis=0)
            mag = float(np.linalg.norm(avg_d))
            disp_str = (f"\n\nAvg Disp:\n"
                        f"Ux: {avg_d[0]:.3e} m\n"
                        f"Uy: {avg_d[1]:.3e} m\n"
                        f"Uz: {avg_d[2]:.3e} m\n"
                        f"|U|: {mag:.3e} m")

        node_ids = [self.dm.nodes[ni].get('id', ni+1) for ni in el_data['node_indices']]

        self._query_lbl.setText(
            f"ELEMENT #{el_data.get('id', hit_elem_idx+1)}\n"
            f"Type: Tetra\n"
            f"Nodes: {node_ids}\n"
            f"\n{comp} ({'nodal mean' if self._displacement_component(comp) else 'IP mean'}):\n  "
            f"{np.average(s_val, weights=self._elem_weights[hit_elem_idx]):.4e} {self._component_unit(comp)}"
            f"{disp_str}"
        )

    def _update_highlight(self):
        """Draws the selected Tet element slightly scaled out so it's always visible."""
        if self._selected_elem_idx is not None and self._filter_active() and not self._retained_elements()[self._selected_elem_idx]:
            self._selected_elem_idx = None
        reuse_geometry = len(self._history_steps) > 1
        previous_item = self._highlight_item
        if (self._highlight_item in self.gl_view.items and
                (not reuse_geometry or self._selected_elem_idx is None)):
            self.gl_view.removeItem(self._highlight_item)
            if reuse_geometry:
                self._highlight_item = None
            
        if not hasattr(self, '_selected_elem_idx') or self._selected_elem_idx is None:
            return
            
        el = self.dm.elements[self._selected_elem_idx]
        ni = el['node_indices']
        
        pts = self._node_coords_arr[ni].copy()
        if hasattr(self, '_node_disp_arr') and self._node_disp_arr is not None:
            pts += self._node_disp_arr[ni] * self.scale_factor
            
        centroid = np.mean(pts, axis=0)
        pts = centroid + (pts - centroid) * 1.02
        
        faces = _local_hex_triangles(ni) if self._hex_mesh else tetrahedron_surface_triangles(len(ni))
        colors = np.array([[1.0, 0.2, 0.8, 0.6]] * len(ni), dtype=np.float32)
        
        if reuse_geometry and previous_item is not None:
            self._highlight_item = previous_item
            self._highlight_item.setMeshData(vertexes=pts,faces=faces,vertexColors=colors)
        else:
            self._highlight_item = GLMeshItem(
                vertexes=pts, faces=faces, vertexColors=colors,
                drawEdges=True, edgeColor=(1.0, 1.0, 0.0, 1.0), smooth=False
            )
        self._highlight_item.setGLOptions('translucent')
        if self._highlight_item not in self.gl_view.items:
            self.gl_view.addItem(self._highlight_item)

    def closeEvent(self, event):
        """
        Clear every GL item before Qt tears down the OpenGL context.
        Without this, pyqtgraph's GLMeshItem.paint() fires one last time
        on a dead context and crashes with:
            AttributeError: 'NoneType' object has no attribute 'hasExtension'
        """
        self._pause_playback()
        try:
            for item in list(self.gl_view.items):
                self.gl_view.removeItem(item)
        except Exception:
            pass
        super().closeEvent(event)

class _DmProxy:
    def __init__(self, nodes, elements, total_dofs):
        self.nodes      = nodes
        self.elements   = elements
        self.total_dofs = total_dofs

if __name__ == "__main__":
    import ctypes
    from PyQt6.QtGui import QIcon

    if sys.platform == 'win32':
        myappid = 'metu.civil.OPENCIVIL.v03'
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)

    if len(sys.argv) >= 2:
                                                                       
        result_path = sys.argv[1]
        try:
            if result_path.lower().endswith(".json"):
                data = load_result(result_path)
            else:
                # Preserve the existing trusted local launcher protocol.
                import pickle
                with open(result_path, 'rb') as f:
                    data = pickle.load(f)
                try:
                    os.unlink(result_path)
                except Exception:
                    pass
            dm_proxy = _DmProxy(
                nodes      = data['nodes'],
                elements   = data['elements'],
                total_dofs = data['total_dofs'],
            )
            stress_results = data['stress_results']
            U_full = data.get('U_full', None)
        except Exception as e:
            print(f"[Viewer] Failed to load data: {e}")
            sys.exit(1)

        app = QApplication(sys.argv)
        viewer = SolidResultsViewer(dm_proxy, stress_results, U_full=U_full,
                                    reinforcement_results=data.get("reinforcement_results", []),
                                    steps=data.get("steps"), accepted_diagnostics=[{**step, "case_name": case["name"]} for case in data.get("convergence", {}).get("metadata", {}).get("case_diagnostics", []) for step in case.get("steps", [])] or None, converged=data.get("convergence",{}).get("converged",
                                        data.get("analysis",{}).get("converged",data.get("status") != "FAILED")))
        
        _viewer_dir = os.path.dirname(__file__)
        icon_path = next(
            (
                p for p in (
                    os.path.abspath(os.path.join(_viewer_dir, '..', '..', '..', 'app', 'graphic', 'logo.ico')),
                    os.path.abspath(os.path.join(_viewer_dir, '..', '..', '..', 'graphic', 'logo.ico')),
                    os.path.abspath(os.path.join(_viewer_dir, '..', '..', '..', 'app', 'graphic', 'logo.png')),
                    os.path.abspath(os.path.join(_viewer_dir, '..', '..', '..', 'graphic', 'logo.png')),
                )
                if os.path.exists(p)
            ),
            None,
        )
        if icon_path:
            viewer.setWindowIcon(QIcon(icon_path))
            
        viewer.show()
        sys.exit(app.exec())

    else:
        from solid_data_manager import SolidDataManager
        from solid_assembler import SolidAssembler

        L, b, h = 1.0, 0.1, 0.1
        E, nu   = 210e9, 0.3
        P       = 1000.0
        nx, ny, nz = 12, 2, 2

        xs = np.linspace(0, L, nx+1)
        ys = np.linspace(0, b, ny+1)
        zs = np.linspace(0, h, nz+1)

        def nid(i, j, k):
            return i*(ny+1)*(nz+1) + j*(nz+1) + k

        node_coords = []
        for i in range(nx+1):
            for j in range(ny+1):
                for k in range(nz+1):
                    node_coords.append([xs[i], ys[j], zs[k]])

        elements_raw = []
        for i in range(nx):
            for j in range(ny):
                for k in range(nz):
                    n0=nid(i,j,k); n1=nid(i+1,j,k); n2=nid(i+1,j+1,k)
                    n3=nid(i,j+1,k); n4=nid(i,j,k+1); n5=nid(i+1,j,k+1)
                    n6=nid(i+1,j+1,k+1); n7=nid(i,j+1,k+1)
                    elements_raw += [
                        [n0,n1,n3,n4],[n1,n2,n3,n6],
                        [n4,n5,n6,n1],[n4,n6,n7,n3],[n1,n3,n4,n6]
                    ]

        tol = 1e-9
        tip_nodes = [i for i,c in enumerate(node_coords) if abs(c[0]-L)<tol]
        p_each    = P / len(tip_nodes)

        model = {
            "materials": [{"name": "Steel", "E": E, "nu": nu}],
            "nodes": [
                {"id": i+1, "x": float(c[0]), "y": float(c[1]), "z": float(c[2]),
                 "restraints": [bool(abs(c[0])<tol)]*3}
                for i, c in enumerate(node_coords)
            ],
            "elements": [
                {"id": eid+1, "n1": int(e[0]+1), "n2": int(e[1]+1),
                 "n3": int(e[2]+1), "n4": int(e[3]+1), "mat": "Steel"}
                for eid, e in enumerate(elements_raw)
            ],
            "loads": [
                {"node_id": int(ni+1), "fx": 0.0, "fy": 0.0, "fz": -p_each}
                for ni in tip_nodes
            ]
        }

        tmp = tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False)
        json.dump(model, tmp); tmp.close()

        dm = SolidDataManager(tmp.name)
        dm.process_all()
        asm = SolidAssembler(dm)
        asm.assemble_system()
        U, _ = asm.solve()
        stress_results = asm.compute_element_stresses(U)
        os.unlink(tmp.name)

        print(f"Launching viewer — {len(dm.nodes)} nodes, {len(dm.elements)} elements")
        app = QApplication.instance() or QApplication(sys.argv)
        viewer = SolidResultsViewer(dm, stress_results, U_full=U)
        viewer.show()
        sys.exit(app.exec())
