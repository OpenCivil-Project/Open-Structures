"""Additive viewer controls and derived geometry; existing playback stays default."""

import numpy as np
import pyqtgraph as pg
import pyqtgraph.opengl as gl
from pyqtgraph.opengl import GLMeshItem
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDockWidget, QDoubleSpinBox,
                             QLabel, QSlider, QSpinBox, QStyle, QStyleOptionSlider,
                             QVBoxLayout, QWidget)

try:
    from .solid_damage_visualization import (DerivedGeometryCache, DAMAGE_SURFACE_LABEL,
        WIDTH_COMPONENT, damage_isosurface, equivalent_crack_width, principal_tensile_glyphs,
        retained_damage_elements, retained_surface_triangles)
    from .solid_history_plot import (accepted_diagnostics, case_boundaries, curve_points,
                                     nearest_saved_state, snapshot_diagnostic_indices)
except ImportError:
    from solid_damage_visualization import (DerivedGeometryCache, DAMAGE_SURFACE_LABEL,
        WIDTH_COMPONENT, damage_isosurface, equivalent_crack_width, principal_tensile_glyphs,
        retained_damage_elements, retained_surface_triangles)
    from solid_history_plot import (accepted_diagnostics, case_boundaries, curve_points,
                                     nearest_saved_state, snapshot_diagnostic_indices)


class CaseBoundarySlider(QSlider):
    def set_case_boundaries(self, positions):
        self.case_boundary_positions = tuple(positions)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionSlider(); self.initStyleOption(option)
        groove = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
            QStyle.SubControl.SC_SliderGroove, self)
        handle = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
            QStyle.SubControl.SC_SliderHandle, self)
        painter = QPainter(self); painter.setPen(QPen(QColor('#C27416'), 2))
        for value in getattr(self, 'case_boundary_positions', ()):
            offset = QStyle.sliderPositionFromValue(self.minimum(), self.maximum(), value,
                max(groove.width()-handle.width(), 0), option.upsideDown)
            x = groove.x()+handle.width()//2+offset
            painter.drawLine(x, groove.bottom()+3, x, groove.bottom()+8)
        painter.end()


class SolidViewerExtras:
    def _init_extras(self, steps, supplied_diagnostics=None):
        self.loop_checkbox = self.path_label = self.lambda_label = self.control_label = None
        self._diagnostics = accepted_diagnostics(self.dm, steps, supplied_diagnostics)
        self._snapshot_diagnostics = snapshot_diagnostic_indices(self._diagnostics, self._history_steps)
        self._derived_cache = DerivedGeometryCache()
        self._damage_item = self._glyph_item = None
        self._damage_geometry = self._glyph_geometry = None
        self._plot_dock = self.history_plot = self._plot_marker = None
        self._plot_boundaries = []

    def _build_step_extras(self, layout):
        self.loop_checkbox = QCheckBox('Loop')
        self.loop_checkbox.setChecked(False)
        self.loop_checkbox.setToolTip('Repeat saved-state playback. Default off.')
        layout.addWidget(self.loop_checkbox)
        self.path_label, self.lambda_label, self.control_label = QLabel(), QLabel(), QLabel()
        for label in (self.path_label, self.lambda_label, self.control_label):
            label.setWordWrap(True); layout.addWidget(label)
        boundaries = [index for index in range(1, len(self._history_steps)) if
            self._history_steps[index][1].get('case_name') != self._history_steps[index-1][1].get('case_name')]
        self.step_slider.set_case_boundaries(boundaries)

    def _sync_step_extras(self, index):
        if self.path_label is not None:
            step = self._history_steps[index][1]
            def text(name, value, unit=''):
                return f'{name}: {float(value):.8g}{unit}' if value is not None else f'{name}: unavailable'
            self.path_label.setText(text('Path progress', step.get('path_factor')))
            self.lambda_label.setText(text('Load multiplier λ', step.get('lambda', step.get('load_multiplier', step.get('load_factor')))))
            self.control_label.setText(text('Control displacement', step.get('control_displacement'), ' m'))
        self._sync_plot_marker(index)

    def _build_history_plot(self):
        x, _, _ = curve_points(self._diagnostics)
        if len(x) < 2:
            return
        self._plot_dock = QDockWidget('Accepted load–displacement path', self)
        content = QWidget(); layout = QVBoxLayout(content)
        self.plot_ordinate = QComboBox(); self.plot_ordinate.addItem('Load multiplier λ', 'lambda')
        if len(curve_points(self._diagnostics, 'reaction')[0]):
            self.plot_ordinate.addItem('Projected reaction (N)', 'reaction')
        self.plot_ordinate.setToolTip('Reaction requires an explicitly stored control projection.')
        self.plot_ordinate.currentIndexChanged.connect(self._update_history_curve)
        layout.addWidget(self.plot_ordinate)
        self.history_plot = pg.PlotWidget(background='w')
        self.history_plot.setMinimumHeight(155); self.history_plot.showGrid(x=True, y=True, alpha=.2)
        self._plot_curve = self.history_plot.plot(pen=pg.mkPen('#294A73', width=2))
        self._plot_marker = pg.ScatterPlotItem(size=11, brush=pg.mkBrush('#C43D27'), pen=pg.mkPen('w'))
        self.history_plot.addItem(self._plot_marker)
        self.history_plot.scene().sigMouseClicked.connect(self._on_history_plot_click)
        layout.addWidget(self.history_plot)
        note = QLabel('Complete accepted diagnostics; click to select the nearest available saved state.')
        note.setWordWrap(True); layout.addWidget(note)
        self._plot_dock.setWidget(content)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self._plot_dock)
        self.menuBar().addMenu('History').addAction(self._plot_dock.toggleViewAction())
        self._update_history_curve()
        self._plot_dock.setVisible(len(self._history_steps) > 1)

    def _update_history_curve(self):
        if self.history_plot is None:
            return
        ordinate = self.plot_ordinate.currentData()
        self._plot_x, self._plot_y, self._plot_sources = curve_points(self._diagnostics, ordinate)
        self._plot_curve.setData(self._plot_x, self._plot_y)
        self.history_plot.setLabel('bottom', 'Control displacement', units='m')
        self.history_plot.setLabel('left', 'Load multiplier λ' if ordinate == 'lambda' else 'Projected reaction', units=None if ordinate == 'lambda' else 'N')
        for item in self._plot_boundaries:
            self.history_plot.removeItem(item)
        self._plot_boundaries = []
        for boundary in case_boundaries(self._diagnostics):
            matching = np.flatnonzero(self._plot_sources == boundary)
            if len(matching):
                index = matching[0]
                marker = pg.ScatterPlotItem([self._plot_x[index]], [self._plot_y[index]],
                    symbol='s', size=8, brush=pg.mkBrush('#C27416'), pen=pg.mkPen('#C27416'))
                self.history_plot.addItem(marker); self._plot_boundaries.append(marker)
        self._sync_plot_marker(self._active_step_index)

    def _sync_plot_marker(self, saved_index):
        if self._plot_marker is None or saved_index is None:
            return
        source = self._snapshot_diagnostics[saved_index]
        matching = np.flatnonzero(self._plot_sources == source)
        if len(matching):
            index = matching[0]; self._plot_marker.setData([self._plot_x[index]], [self._plot_y[index]])
        else:
            self._plot_marker.setData([], [])

    def _on_history_plot_click(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not len(self._plot_sources):
            return
        if not self.history_plot.plotItem.vb.sceneBoundingRect().contains(event.scenePos()):
            return
        point = self.history_plot.plotItem.vb.mapSceneToView(event.scenePos())
        ranges = self.history_plot.plotItem.vb.viewRange()
        scale_x, scale_y = max(abs(ranges[0][1]-ranges[0][0]), 1e-15), max(abs(ranges[1][1]-ranges[1][0]), 1e-15)
        distance = ((self._plot_x-point.x())/scale_x)**2+((self._plot_y-point.y())/scale_y)**2
        source = int(self._plot_sources[int(np.argmin(distance))])
        index = nearest_saved_state(source, self._snapshot_diagnostics)
        if index is not None:
            self._on_step_changed(index)

    def _build_damage_controls(self, side_layout):
        content = QWidget(); layout = QVBoxLayout(content); layout.setContentsMargins(0, 0, 0, 0)
        self.chk_damage_surface = QCheckBox('Show smeared damage surface')
        self.chk_damage_surface.setToolTip(DAMAGE_SURFACE_LABEL)
        layout.addWidget(self.chk_damage_surface)
        label = QLabel(DAMAGE_SURFACE_LABEL); label.setWordWrap(True); layout.addWidget(label)
        self.damage_level = QDoubleSpinBox(); self.damage_level.setRange(.05, .95)
        self.damage_level.setSingleStep(.05); self.damage_level.setValue(.5)
        self.damage_level.setToolTip('Recovered tensile-damage fraction; display threshold only.')
        layout.addWidget(QLabel('Damage surface threshold (0–1):')); layout.addWidget(self.damage_level)
        self.chk_strain_glyphs = QCheckBox('Principal tensile-strain axes (reference basis)')
        self.chk_strain_glyphs.setToolTip('Weighted mean strain axes with deterministic subsampling. Green-Lagrange axes use the material/reference basis; small-strain axes use the original global basis. Centers translate with displayed deformation; axes do not rotate.')
        layout.addWidget(self.chk_strain_glyphs)
        self.glyph_limit = QSpinBox(); self.glyph_limit.setRange(1, 512); self.glyph_limit.setValue(128)
        layout.addWidget(QLabel('Maximum direction glyphs:')); layout.addWidget(self.glyph_limit)
        self.chk_damage_filter = QCheckBox('Filter by maximum IP tensile damage')
        self.chk_damage_filter.setToolTip('Retain elements at or above the threshold; expose their internal boundary faces.')
        layout.addWidget(self.chk_damage_filter)
        self.damage_filter_level = QDoubleSpinBox(); self.damage_filter_level.setRange(0., 1.)
        self.damage_filter_level.setSingleStep(.05); self.damage_filter_level.setValue(.5)
        layout.addWidget(QLabel('Minimum element damage (0–1):')); layout.addWidget(self.damage_filter_level)
        width_note = QLabel('Equivalent crack-width estimate: tensile damage × kappa_t × characteristic length (m).')
        width_note.setWordWrap(True); layout.addWidget(width_note)
        for control in (self.chk_damage_surface, self.chk_strain_glyphs, self.chk_damage_filter):
            control.setChecked(False); control.toggled.connect(lambda: self._render(self.combo.currentText()))
        for control in (self.damage_level, self.damage_filter_level, self.glyph_limit):
            control.valueChanged.connect(lambda: self._render(self.combo.currentText()))
        if len(self._history_steps) > 1:
            side_layout.addWidget(content)
        else:
            dock = QDockWidget('Derived solid displays', self); dock.setWidget(content)
            self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
            self.menuBar().addMenu('Display').addAction(dock.toggleViewAction()); dock.hide()
        self._sync_damage_control_availability()

    def _sync_damage_control_availability(self):
        has_damage = bool(self.results) and not self._phase_values and all(
            record.get('integration_points') and all('tensile_damage' in point for point in record['integration_points'])
            for record in self.results)
        self.chk_damage_surface.setEnabled(has_damage and (getattr(self,'_hex_mesh',False) or all(len(element['node_indices']) == 10 for element in self.dm.elements)))
        self.chk_damage_filter.setEnabled(has_damage)
        self.chk_strain_glyphs.setEnabled(bool(self.results))

    def _filter_active(self):
        return hasattr(self, 'chk_damage_filter') and self.chk_damage_filter.isEnabled() and self.chk_damage_filter.isChecked()

    def _retained_elements(self):
        return self._derived_cache.get(('filter', self._active_step_index, id(self.results), self.damage_filter_level.value()),
            lambda: retained_damage_elements(self.results, self.damage_filter_level.value()))

    def _filtered_surface_geometry(self, coords):
        retained = self._retained_elements()
        triangles, owners = self._derived_cache.get(('filtered_faces', self._active_step_index, id(self.results), self.damage_filter_level.value()),
            lambda: retained_surface_triangles(self.dm.elements, retained))
        if self.cut_enabled and len(triangles):
            keep = np.any(coords[triangles, self.cut_axis] <= self.cut_value+1e-9, axis=1)
            triangles, owners = triangles[keep], owners[keep]
        nodes = triangles.ravel(); base = np.asarray(coords[nodes], dtype=np.float32).reshape(-1, 3)
        faces = np.arange(len(nodes), dtype=np.uint32).reshape(-1, 3)
        return nodes, base, faces, owners

    def _render_damage_extras(self):
        self._sync_damage_control_availability()
        if self.chk_damage_surface.isEnabled() and self.chk_damage_surface.isChecked():
            self._damage_geometry = self._derived_cache.get(('surface', self._active_step_index, id(self.results), self.damage_level.value()),
                lambda: damage_isosurface(self.dm.elements, self.results, self.U_full, self.damage_level.value()))
            base, displacement, _, _ = self._damage_geometry
            if self.cut_enabled and len(base):
                keep = np.any(base.reshape(-1, 3, 3)[:, :, self.cut_axis] <= self.cut_value+1e-9, axis=1)
                base = base.reshape(-1, 3, 3)[keep].reshape(-1, 3)
                displacement = displacement.reshape(-1, 3, 3)[keep].reshape(-1, 3)
            self._visible_damage_geometry = base, displacement
            faces = np.arange(len(base), dtype=np.uint32).reshape(-1, 3)
            colors = np.tile([.72, .18, .12, .85], (len(base), 1))
            if self._damage_item is None:
                self._damage_item = GLMeshItem(smooth=False, drawEdges=False)
            self._damage_item.setMeshData(vertexes=base+displacement*self.scale_factor, faces=faces, vertexColors=colors)
            self._damage_item.setGLOptions('translucent')
            if len(base) and self._damage_item not in self.gl_view.items:
                self.gl_view.addItem(self._damage_item)
        elif self._damage_item in self.gl_view.items:
            self.gl_view.removeItem(self._damage_item)
        if self.chk_strain_glyphs.isEnabled() and self.chk_strain_glyphs.isChecked():
            geometry = self._derived_cache.get(('glyphs', self._active_step_index, id(self.results), self.glyph_limit.value()),
                lambda: principal_tensile_glyphs(self.dm.elements, self.results, self.U_full, self.glyph_limit.value()))
            centers, deltas, directions, owners, _ = geometry
            keep = np.ones(len(centers), dtype=bool)
            if self._filter_active():
                keep &= self._retained_elements()[owners]
            if self.cut_enabled:
                keep &= centers[:, self.cut_axis] <= self.cut_value+1e-9
            centers, deltas, directions = centers[keep], deltas[keep], directions[keep]
            span = max(float(np.max(np.ptp(self._node_coords_arr, axis=0))), 1e-12)
            base = np.stack((centers-directions*span*.02, centers+directions*span*.02), axis=1).reshape(-1, 3)
            displacement = np.repeat(deltas, 2, axis=0); self._glyph_geometry = base, displacement
            if self._glyph_item is None:
                self._glyph_item = gl.GLLinePlotItem(mode='lines', color=(.1, .2, .7, 1.), width=2., antialias=True)
            self._glyph_item.setData(pos=base+displacement*self.scale_factor)
            if len(base) and self._glyph_item not in self.gl_view.items:
                self.gl_view.addItem(self._glyph_item)
        elif self._glyph_item in self.gl_view.items:
            self.gl_view.removeItem(self._glyph_item)

    def _update_damage_geometry(self):
        if self._damage_item in self.gl_view.items and hasattr(self, '_visible_damage_geometry'):
            base, delta = self._visible_damage_geometry
            self._damage_item.setMeshData(vertexes=base+delta*self.scale_factor)
        if self._glyph_item in self.gl_view.items and self._glyph_geometry is not None:
            base, delta = self._glyph_geometry; self._glyph_item.setData(pos=base+delta*self.scale_factor)
