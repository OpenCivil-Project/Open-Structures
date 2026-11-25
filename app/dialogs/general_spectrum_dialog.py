"""General (code-template) response spectrum: formulas locked, parameters are yours."""
from PyQt6.QtWidgets import QComboBox, QFormLayout, QGroupBox, QLabel, QLineEdit

from core.units import unit_registry
from core.spectrum import TEMPLATES, template_names, ExprError, G
from app.dialogs.spectrum_dialog_base import (
    SpectrumDialogBase, CorrectionBox, ReductionBox, parse_float, fmt, hint_style)


class GeneralSpectrumDialog(SpectrumDialogBase):
    TYPE = "General"
    TITLE = "General (code template)"

    # ---- unit helpers (accel params are stored in m/s^2) ----
    @staticmethod
    def _to_disp(kind, si):
        return unit_registry.to_display_acceleration(si) if kind == "accel" else si

    @staticmethod
    def _from_disp(kind, disp):
        return unit_registry.from_display_acceleration(disp) if kind == "accel" else disp

    def build_left(self, lay):
        grp_def = QGroupBox("Definition")
        form = QFormLayout(grp_def)
        self.combo_tpl = QComboBox()
        self.combo_tpl.addItems(template_names())
        form.addRow("Code template:", self.combo_tpl)
        form.addRow("Spectrum Direction:", self.combo_dir)
        self.lbl_desc = QLabel("")
        self.lbl_desc.setWordWrap(True)
        hint_style(self.lbl_desc)
        form.addRow(self.lbl_desc)
        lay.addWidget(grp_def)

        self.grp_params = QGroupBox("Parameters (from your code)")
        self.form_params = QFormLayout(self.grp_params)
        lay.addWidget(self.grp_params)

        self.grp_derived = QGroupBox("Derived (locked)")
        self.form_derived = QFormLayout(self.grp_derived)
        lay.addWidget(self.grp_derived)

        self.corr = CorrectionBox()
        self.corr.changed.connect(self.schedule_refresh)
        lay.addWidget(self.corr)

        self.red = ReductionBox(hint="You can use T, the template parameters and the derived "
                                     "values (e.g. TB) in these expressions.")
        self.red.changed.connect(self.schedule_refresh)
        lay.addWidget(self.red)

        self._fields = {}
        self._derived_labels = {}
        self.combo_tpl.currentTextChanged.connect(self._on_template)
        self._rebuild(self.combo_tpl.currentText())

    # ---- template handling ----
    def _on_template(self, key):
        self._rebuild(key)
        self.schedule_refresh()

    def _rebuild(self, key, values_si=None):
        tpl = TEMPLATES[key]
        self.lbl_desc.setText(tpl["description"])
        while self.form_params.rowCount():
            self.form_params.removeRow(0)
        while self.form_derived.rowCount():
            self.form_derived.removeRow(0)
        self._fields, self._derived_labels = {}, {}
        unit = unit_registry.acceleration_unit

        for p in tpl["params"]:
            si = (values_si or {}).get(p["key"])
            if si is None:
                si = p["default"] * G if p["kind"] == "accel" else p["default"]
            le = QLineEdit(fmt(self._to_disp(p["kind"], si)))
            le.textChanged.connect(self.schedule_refresh)
            label = p["label"] + (f"  [{unit}]" if p["kind"] == "accel" else "")
            self.form_params.addRow(label, le)
            self._fields[p["key"]] = (p["kind"], le)

        self.grp_derived.setVisible(bool(tpl["derived"]))
        for d in tpl["derived"]:
            lbl = QLabel("-")
            self.form_derived.addRow(d["label"], lbl)
            self._derived_labels[d["key"]] = (d["kind"], lbl)

    def on_spectrum_built(self, sp):
        for key, (kind, lbl) in self._derived_labels.items():
            v = sp.env.get(key)
            if v is not None:
                lbl.setText(f"{v:.4g}" + (" s" if kind == "time" else ""))

    # ---- data ----
    def get_data(self):
        params = {}
        for key, (kind, le) in self._fields.items():
            params[key] = self._from_disp(kind, parse_float(le.text(), key))
        d = self.common_data()
        d["Template"] = self.combo_tpl.currentText()
        d["Params"] = params
        return d

    def load_data(self, data):
        key = data.get("Template")
        if key in TEMPLATES:
            self.combo_tpl.blockSignals(True)
            self.combo_tpl.setCurrentText(key)
            self.combo_tpl.blockSignals(False)
        self._rebuild(self.combo_tpl.currentText(), data.get("Params"))
        self.load_common(data)
        self.refresh()