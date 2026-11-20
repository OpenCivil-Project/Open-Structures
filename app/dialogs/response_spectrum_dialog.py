import sys
import os
import csv
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, 
                             QLineEdit, QComboBox, QGroupBox, QTableWidget, 
                             QTableWidgetItem, QPushButton, QHeaderView, 
                             QFormLayout, QFrame, QMessageBox, QWidget,
                             QFileDialog, QTabWidget, QAbstractItemView)
from PyQt6.QtCore import Qt
import numpy as np
                         
from core.solver.RSA.tsc2018_generator import TSC2018SpectrumGenerator
from app.ui.function_plot import FunctionPlot
from app.ui.theme import (apply_dialog_style, COLORS, plot_color,
                          on_theme_changed, off_theme_changed)

class ResponseSpectrumDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        apply_dialog_style(self)
        self.setWindowTitle("Response Spectrum TSC-2018 Function Definition")
        self.resize(1180, 730)
        self.setMinimumSize(900, 580)
        
        self.generator = TSC2018SpectrumGenerator()
        self.root_layout = QVBoxLayout(self)
        self.main_layout = QHBoxLayout()
        self.main_layout.setSpacing(18)
        self.root_layout.addLayout(self.main_layout, stretch=1)

        settings = QWidget()
        settings.setMinimumWidth(330)
        settings.setMaximumWidth(390)
        self.left_panel = QVBoxLayout(settings)
        self.left_panel.setContentsMargins(0, 0, 0, 0)
        self.main_layout.addWidget(settings)

        form_name = QFormLayout()
        self.input_name = QLineEdit("FUNC1")
        form_name.addRow("Function Name:", self.input_name)
        self.left_panel.addLayout(form_name)

        grp_params = QGroupBox("Parameters")
        layout_params = QFormLayout(grp_params)
        
        self.in_ss = self.create_input("0.55")
        self.in_s1 = self.create_input("0.22")
        self.in_tl = self.create_input("6.0")
        self.in_R = self.create_input("8.0")
        self.in_D = self.create_input("3.0")
        self.in_I = self.create_input("1.0")
        
        layout_params.addRow("0.2 Sec Spectral Accel, Ss", self.in_ss)
        layout_params.addRow("1 Sec Spectral Accel, S1", self.in_s1)
        layout_params.addRow("Long-Period Transition Period", self.in_tl)
        layout_params.addRow("Response Modification, R", self.in_R)
        layout_params.addRow("System Overstrength, D", self.in_D)
        layout_params.addRow("Occupancy Importance, I", self.in_I)

        self.combo_site = QComboBox()
        self.combo_site.addItems(["ZA", "ZB", "ZC", "ZD", "ZE"])
        self.combo_site.setCurrentText("ZB")
        self.combo_site.currentTextChanged.connect(self.update_graph)
        layout_params.addRow("Site Class", self.combo_site)

        self.combo_dir = QComboBox()
        self.combo_dir.addItems(["Horizontal", "Vertical"])
        self.combo_dir.currentTextChanged.connect(self.update_graph)
        layout_params.addRow("Design Spectrum Direction", self.combo_dir)

        self.combo_interp = QComboBox()
        self.combo_interp.addItems(["Linear (Standard)", "Cubic / Exact (TBDY)"])
        self.combo_interp.setToolTip("Linear: Straight-line approximation.\nExact: Uses the curved 1/R formula from TBDY-2018.")
        layout_params.addRow("Interpolation Method", self.combo_interp)

        line = QFrame(); line.setFrameShape(QFrame.Shape.HLine)
        layout_params.addRow(line)
        self.lbl_fs = QLabel("0.0"); layout_params.addRow("Site Coefficient, Fs", self.lbl_fs)
        self.lbl_f1 = QLabel("0.0"); layout_params.addRow("Site Coefficient, F1", self.lbl_f1)
        
        line2 = QFrame(); line2.setFrameShape(QFrame.Shape.HLine)
        layout_params.addRow(line2)
        self.lbl_sds = QLabel("0.0"); layout_params.addRow("Calculated SDS = Fs * Ss", self.lbl_sds)
        self.lbl_sd1 = QLabel("0.0"); layout_params.addRow("Calculated SD1 = F1 * S1", self.lbl_sd1)

        self.left_panel.addWidget(grp_params)
        self.left_panel.addStretch()

        btn_box = QHBoxLayout()
        self.btn_ok = QPushButton("OK"); self.btn_ok.clicked.connect(self.accept)
        self.btn_ok.setObjectName("primary")
        self.btn_cancel = QPushButton("Cancel"); self.btn_cancel.clicked.connect(self.reject)
        self.btn_cancel.setObjectName("secondary")

        self.btn_export = QPushButton("Export to CSV")
        self.btn_export.setObjectName("secondary")
        self.btn_export.clicked.connect(self.export_spectrum)
        btn_box.addWidget(self.btn_export)
        btn_box.addStretch()
        btn_box.addWidget(self.btn_ok); btn_box.addWidget(self.btn_cancel)
        self.root_layout.addLayout(btn_box)

        self.right_panel = QVBoxLayout()
        self.main_layout.addLayout(self.right_panel, stretch=2)

        damp_layout = QHBoxLayout()
        damp_layout.addStretch()
        damp_layout.addWidget(QLabel("Function Damping Ratio"))
        self.in_damp = QLineEdit("0.05")
        self.in_damp.setFixedWidth(60)
        damp_layout.addWidget(self.in_damp)
        self.right_panel.addLayout(damp_layout)

        self.tabs = QTabWidget()
        self.plot = FunctionPlot(self)
        self.plot.set_cursor_labels("T", "s", "Sa", "g")
        self.tabs.addTab(self.plot, "Plot")

        self.table = QTableWidget()
        self.table.setColumnCount(2)
        self.table.setHorizontalHeaderLabels(["Period (s)", "Spectral acceleration (g)"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabs.addTab(self.table, "Values")
        self.right_panel.addWidget(self.tabs, stretch=1)

        self.figure = self.plot.figure
        self.canvas = self.plot.canvas
        self.ax = self.plot.ax
        self.nav = self.plot.nav
        self.lbl_coords = self.plot.lbl_cursor
        self.input_name.textChanged.connect(self.plot.header_title.setText)

        self.update_graph()
        on_theme_changed(self._on_theme_changed)

    def _on_theme_changed(self, _name):
        apply_dialog_style(self)

    def done(self, r):
        off_theme_changed(self._on_theme_changed)
        self.plot.dispose()
        super().done(r)

    def create_input(self, default_val):
        le = QLineEdit(default_val)
        le.editingFinished.connect(self.update_graph)
        return le

    def get_float(self, line_edit):
        try: return float(line_edit.text())
        except ValueError: return 0.0

    def get_data(self):
        return {
            "type": "TSC-2018",
            "name": self.input_name.text(),
            "Ss": self.get_float(self.in_ss), "S1": self.get_float(self.in_s1),
            "TL": self.get_float(self.in_tl), "R": self.get_float(self.in_R),
            "D": self.get_float(self.in_D), "I": self.get_float(self.in_I),
            "SiteClass": self.combo_site.currentText(),
            "Direction": self.combo_dir.currentText(),
            "Interpolation": "Linear" if "Linear" in self.combo_interp.currentText() else "Exact",
            "Damping": self.get_float(self.in_damp),
        }

    def export_spectrum(self):
        """Exports the current spectrum curve to a CSV file"""
        filepath, _ = QFileDialog.getSaveFileName(
            self, 
            "Export Response Spectrum", 
            f"{self.input_name.text()}_spectrum.csv",
            "CSV Files (*.csv)"
        )
        
        if not filepath:
            return                  
        
        ss = self.get_float(self.in_ss)
        s1 = self.get_float(self.in_s1)
        tl = self.get_float(self.in_tl)
        R = self.get_float(self.in_R)
        D = self.get_float(self.in_D)
        I = self.get_float(self.in_I)
        site_class = self.combo_site.currentText()
        direction = self.combo_dir.currentText()
        
        periods, accels, params = self.generator.generate_spectrum_curve(
            ss, s1, site_class, R, D, I, tl, direction=direction
        )
        
        try:
            with open(filepath, 'w', newline='') as f:
                writer = csv.writer(f)
                
                writer.writerow(['Response Spectrum - TBDY 2018'])
                writer.writerow(['Function Name:', self.input_name.text()])
                writer.writerow(['Direction:', direction])
                writer.writerow(['Site Class:', site_class])
                writer.writerow(['Ss:', ss, 'S1:', s1, 'TL:', tl])
                writer.writerow(['R:', R, 'D:', D, 'I:', I])
                writer.writerow(['SDS:', params['SDS'], 'SD1:', params['SD1']])
                writer.writerow([])              
                
                writer.writerow(['Period (sec)', 'Spectral Acceleration (g)'])
                for t, sa in zip(periods, accels):
                    writer.writerow([f'{t:.4f}', f'{sa:.5f}'])
            
            QMessageBox.information(self, "Success", f"Spectrum exported to:\n{filepath}")
        
        except Exception as e:
            QMessageBox.critical(self, "Export Failed", f"Could not write file:\n{e}")

    def update_graph(self):
        ss = self.get_float(self.in_ss); s1 = self.get_float(self.in_s1)
        tl = self.get_float(self.in_tl); R = self.get_float(self.in_R)
        D = self.get_float(self.in_D); I = self.get_float(self.in_I)
        site_class = self.combo_site.currentText()
        direction = self.combo_dir.currentText()

        periods, accels, params = self.generator.generate_spectrum_curve(
            ss, s1, site_class, R, D, I, tl, direction=direction
        )

        self.lbl_fs.setText(f"{params['Fs']:.3f}")
        self.lbl_f1.setText(f"{params['F1']:.3f}")
        self.lbl_sds.setText(f"{params['SDS']:.3f}")
        self.lbl_sd1.setText(f"{params['SD1']:.3f}")

        self.plot.prepare("Period (s)", "Spectral acceleration (g)")
        color = lambda: COLORS["accent"] if direction == "Horizontal" else plot_color("vertical")
        self.plot.finish(
            periods, accels, title=self.input_name.text(),
            subtitle=f"TSC-2018 · {direction}", color=color, linewidth=2.0,
            stats=f"TA = {params['TA']:.3g} s    TB = {params['TB']:.3g} s",
        )

        self.table.setRowCount(len(periods))
        
        for r, (t, sa) in enumerate(zip(periods, accels)):
            self.table.setItem(r, 0, QTableWidgetItem(f"{t:.4f}"))
            self.table.setItem(r, 1, QTableWidgetItem(f"{sa:.4f}"))
            
if __name__ == "__main__":
    from PyQt6.QtWidgets import QApplication
    app = QApplication(sys.argv)
    dlg = ResponseSpectrumDialog()
    dlg.show()
    sys.exit(app.exec())
