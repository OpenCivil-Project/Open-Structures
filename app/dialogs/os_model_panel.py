"""
os_model_panel.py   (put next to material_dialog.py, e.g. app/dialogs/)

Catalog-driven "OpenSees material model" picker.  The combo and every parameter field are
generated from core/opensees_port/os_materials.py, so adding a model to the catalog adds it
here automatically -- no dialog edits.

    panel = OsModelPanel("concrete")            # or "steel"
    panel.set_state("Concrete02", {"lam": 0.1}, rupture=False)
    model, params, rupture = panel.get_state()  # params only holds fields the user actually filled in

Blank numeric field = "auto" (derived from the material's own curve, see each model's tooltip).
"""
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QFormLayout, QComboBox, QLineEdit, QCheckBox,
                             QLabel, QPushButton)
from PyQt6.QtCore import pyqtSignal

from core.opensees_port import os_materials as osm
from app.ui.details_panel import DetailsPanel

class OsModelPanel(QWidget):
    preview_requested = pyqtSignal()
    model_changed = pyqtSignal()
    parameters_changed = pyqtSignal()

    def __init__(self, kind, parent=None):
        super().__init__(parent)
        self.kind = kind                                                         
        self._catalog = osm.models_for(kind)
        self._fields = {}                                                 
        self._shown = None
        self._saved = {}                                                                                                   
        self._missing_fu = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self.combo = QComboBox()
        for name, entry in self._catalog.items():
            self.combo.addItem(entry["label"], name)
        root.addWidget(self.combo)

        self.model_details = DetailsPanel("Model details")
        self.lbl_tip = self.model_details.label
        root.addWidget(self.model_details)
        if kind == "steel":
            self.lbl_missing_fu = QLabel("Ultimate strength unavailable: ElasticPP yield plateau.")
            self.lbl_missing_fu.setWordWrap(True)
            self.lbl_missing_fu.setToolTip(osm.MISSING_FU_HELP)
            self.lbl_missing_fu.hide()
            root.addWidget(self.lbl_missing_fu)
            self.missing_fu_details = DetailsPanel("Missing strength details", osm.MISSING_FU_HELP)
            self.missing_fu_details.hide()
            root.addWidget(self.missing_fu_details)

        self.override_toggle = QCheckBox("Parameter overrides")
        self.override_toggle.setToolTip("Expand to change automatic values or enable optional effects.")
        root.addWidget(self.override_toggle)
        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.form_host)
        self.override_toggle.toggled.connect(self.form_host.setVisible)

        self.chk_rupture = None
        if kind == "steel":
            self.chk_rupture = QCheckBox("Bar rupture at \u00b1\u03b5_su")
            self.chk_rupture.setToolTip("Wraps the steel in OpenSees MinMax: stress drops to zero beyond +/- eps_su "
                                        "(tension and compression). Off = bars never fail.")
            root.addWidget(self.chk_rupture)

        self.btn_preview = QPushButton("Preview OpenSees response...")
        self.btn_preview.setToolTip("Runs a cyclic strain history on this single material in OpenSees and plots "
                                    "stress-strain, so you can check the model before running a structure.")
        self.btn_preview.clicked.connect(self.preview_requested.emit)
        root.addWidget(self.btn_preview)

        self.combo.currentIndexChanged.connect(self._on_model_changed)
        self._rebuild()

    def current_model(self):
        return self.combo.currentData()

    def set_state(self, model, params=None, rupture=False):
        idx = self.combo.findData(model)
        self.combo.blockSignals(True)
        self.combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo.blockSignals(False)
        self._saved = {self.current_model(): dict(params or {})}
        self._rebuild(self._saved[self.current_model()])
        if self.chk_rupture is not None:
            self.chk_rupture.setChecked(bool(rupture))

    def get_state(self):
        return (self.current_model(), self._collect(),
                bool(self.chk_rupture.isChecked()) if self.chk_rupture is not None else False)

    def set_os_enabled(self, on):
        self.setEnabled(bool(on))

    def set_material_context(self, fu):
        """Display the missing-strength convention only for the actual material."""
        self._missing_fu = self.kind == "steel" and fu == 0
        if self.kind == "steel":
            self.lbl_missing_fu.setVisible(self._missing_fu)
            self.missing_fu_details.setVisible(self._missing_fu)

    def _on_model_changed(self, *_):
        self._saved[self._shown] = self._collect(self._shown)                                                        
        self._rebuild(self._saved.get(self.current_model(), {}))
        self.model_changed.emit()

    def _collect(self, model=None):
        out = {}
        model = model or self._shown
        for key, w in self._fields.items():
            spec = next(s for s in self._catalog[model]["params"] if s["key"] == key)
            if spec["kind"] == "bool":
                out[key] = w.isChecked()
            elif spec["kind"].startswith("choice:"):
                out[key] = w.currentText()
            else:
                txt = w.text().strip()
                if txt:
                    try:
                        out[key] = float(txt)
                    except ValueError:
                        pass                                                               
        return out

    def _parameters_updated(self, *_):
        self._sync_optional_fields()
        self.parameters_changed.emit()

    def _sync_optional_fields(self):
        """Hide unrelated coefficients without removing their stored editors."""
        if self.current_model() != "ReinforcingSteel":
            return
        buckle = self._fields["buckle"].currentText()
        fatigue = self._fields["fatigue"].isChecked()
        iso = self._fields["iso"].isChecked()
        visible = {
            "lsr": buckle != "None", "beta": buckle == "GA", "r": buckle == "GA",
            "gama": buckle == "GA", "alpha": buckle == "DM",
            "Cf": fatigue, "alpha_f": fatigue, "Cd": fatigue,
            "a1": iso, "limit": iso,
        }
        for key, on in visible.items():
            self.form.setRowVisible(self._fields[key], on)

    def _rebuild(self, values=None):
        values = values or {}
                                                             
        while self.form.rowCount():
            self.form.removeRow(0)
        self._fields = {}
        self._shown = self.current_model()
        entry = self._catalog[self.current_model()]
        self.lbl_tip.setText(entry["tip"])
        self.model_details.button.setChecked(False)
        for spec in entry["params"]:
            kind, key = spec["kind"], spec["key"]
            val = values.get(key, None)
            if kind == "bool":
                w = QCheckBox()
                w.setChecked(bool(val if val is not None else spec["default"]))
            elif kind.startswith("choice:"):
                w = QComboBox()
                w.addItems(kind.split(":", 1)[1].split(","))
                cur = val if val is not None else spec["default"]
                w.setCurrentIndex(max(0, w.findText(str(cur))))
            else:
                w = QLineEdit()
                if spec["default"] is None:
                    w.setPlaceholderText("auto")
                else:
                    w.setPlaceholderText(f"{spec['default']:g}  (default)")
                if val is not None:
                    w.setText(f"{val:.17g}")
            w.setToolTip(spec["tip"] or spec["label"])
            self._fields[key] = w
            self.form.addRow(spec["label"], w)
            if kind == "bool":
                w.toggled.connect(self._parameters_updated)
            elif kind.startswith("choice:"):
                w.currentIndexChanged.connect(self._parameters_updated)
            else:
                w.textChanged.connect(self._parameters_updated)
        has_params = bool(entry["params"])
        self.override_toggle.setVisible(has_params)
        has_overrides = any(
            spec["key"] in values and (
                values[spec["key"]] != spec["default"]
                if spec["kind"] == "bool" or spec["kind"].startswith("choice:")
                else values[spec["key"]] is not None)
            for spec in entry["params"])
        self.override_toggle.setChecked(has_overrides)
        self.form_host.setVisible(has_params and self.override_toggle.isChecked())
        self._sync_optional_fields()

