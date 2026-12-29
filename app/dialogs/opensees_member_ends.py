"""Per-member OpenSees integration and anchored-bar connections, stored in SI."""
import copy
import math
from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import (QDialog,QVBoxLayout,QFormLayout,QComboBox,QLineEdit,QDialogButtonBox,
                             QSpinBox,QLabel,QCheckBox,QMessageBox,QScrollArea,QWidget,QGroupBox)
from core.units import unit_registry as units
from core.model import OPENSEES_CASE_DEFAULTS
from core.opensees_port.os_integration import RULES, canonical
from core.opensees_port.os_bond import assigned_ends


class CantileverEndHints:
    """Explain end choices from the same model restraints used by the analysis."""
    def __init__(self, model):
        self.model = model
        self.topology = None
        self.cache = {}

    def describe(self, member_id):
        generic = "Supported follows the fixed support. I is the frame's first node; J is its second."
        if self.model is None or (member_id is None and len(self.model.elements) != 1):
            return None, generic
        if self.topology is None:
            from app.graphic.opensees_section_plan import frame_topology_snapshot
            nodes, elements, dofs = frame_topology_snapshot(self.model)
            self.topology = ({n["id"]:n for n in nodes}, {str(e["id"]):e for e in elements}, dofs)
        nodes, elements, dofs = self.topology
        case_level = member_id is None
        if case_level and len(elements) == 1:
            member_id = next(iter(elements))
        key = str(member_id)
        if key not in elements:
            return None, generic
        if key not in self.cache:
            from core.opensees_port.os_integration import cantilever_support
            e = elements[key]
            description = f"Frame {key}: I = node {e['n1_id']}, J = node {e['n2_id']}. "
            try:
                side, root, _ = cantilever_support(e, nodes, elements, dofs)
                where = "at" if root == e["n1_id" if side == "I" else "n2_id"] else "toward"
                description += f"Fixed support {where} {side} (node {root})."
            except ValueError as exc:
                side = ""
                description += f"Cannot identify a single supported end: {exc}."
            self.cache[key] = side, description
        side, description = self.cache[key]
        return side, (description.split(": ", 1)[1] if case_level else description)

    def show(self, combo, label, active, member_id=None, inherited=None):
        label.setVisible(active)
        if not active:
            return
        side, description = self.describe(member_id)
        for end in ("I", "J"):
            item = combo.model().item(combo.findText(end))
            allowed = side is None or end == side
            if item.isEnabled() != allowed:
                item.setEnabled(allowed)
        selection = combo.currentText()
        if selection == "Use case setting":
            selection = inherited
        if side and selection in ("I", "J") and side != selection:
            description += f" Current setting is {selection}; choose Supported or {side}."
        label.setText(description)


def enable_form_field(form, field, enabled):
    field.setEnabled(enabled)
    label = form.labelForField(field)
    if label is not None:
        label.setEnabled(enabled)


class MemberEndsDialog(QDialog):
    def __init__(self,members,options,parent=None,*,case_rule="Lobatto",case_end="Supported",case_interior=2,
                 end_hints=None,material=None,unassigned_request=False,case_length="0"):
        super().__init__(parent); self.setWindowTitle("OpenSees member and end assignments")
        from app.ui.theme import apply_dialog_style
        apply_dialog_style(self)
        self.options=copy.deepcopy(options or {})
        self.material=dict(material or {})
        self._row=None
        body=QVBoxLayout(self); scroll=QScrollArea(); scroll.setWidgetResizable(True)
        panel=QWidget(); content=QVBoxLayout(panel); form=QFormLayout(); content.addLayout(form)
        scroll.setWidget(panel); body.addWidget(scroll)
        available=self.screen().availableGeometry()
        self.resize(min(690,int(available.width()*.92)),min(850,int(available.height()*.85)))
        self.form=form; self.case_rule=case_rule; self.case_end=case_end
        self.end_hints=end_hints if end_hints is not None else CantileverEndHints(None)
        def combo(label,values):
            w=QComboBox(); w.addItems(values); form.addRow(label,w); return w
        def field(label):
            w=QLineEdit(); form.addRow(label,w); return w
        self.member=combo("Frame",[str(i) for i in sorted(members)])
        self.rule=combo("Member integration",["Use case setting",*RULES])
        self.support=combo("Cantilever hinge end",["Use case setting","Supported","I","J"])
        self.support_hint=QLabel(); self.support_hint.setWordWrap(True); form.addRow(self.support_hint)
        self.interior=QSpinBox(); self.interior.setRange(0,8); self.interior.setSpecialValueText(f"Use case setting ({case_interior})")
        form.addRow("Cantilever interior stations",self.interior)
        self.lp=field("Member hinge length ("+units.length_unit_name+"; blank = case, 0 = auto)")
        self.case_length = str(case_length)
        self.lp.setPlaceholderText("Case default: " + ("automatic" if self.case_length in ("0", "0.0") else
                                                      self.case_length + " " + units.length_unit_name))
        self.lp.setToolTip("Effective Lp per active end. Each Radau pair covers 4 Lp. CantileverRadau needs a positive interior span. HingeRadau reports in-span signed weights.")
        self.signed = QLabel("HingeRadau can produce negative interior weights when the end regions overlap. "
                             "All integration stations must lie on the member.")
        self.signed.setWordWrap(True)
        form.addRow(self.signed)
        self.interior.setToolTip("Gauss stations beyond the support's 4 Lp region. The support always has two Radau stations.")
        self.span=field("Shear span ("+units.length_unit_name+"; blank = clear span)")
        self.length_source=field("Hinge length / span evidence")
        if unassigned_request:
            note=QLabel("This case requested bar slip without specifying a connection. Assign the intended ends, or confirm with OK to leave it off.")
            note.setWordWrap(True); form.addRow(note)
        self.end=combo("Connection at member end",["I","J"])
        self.enable=QCheckBox("Anchored bar slip at this end (Bond_SP01)"); form.addRow(self.enable)
        self.anchor=combo("Full anchorage",["measured","assumed"])
        self.fc_source=combo("Adjoining concrete strength",["missing","measured","assumed"])
        self.fc=field("Footing / joint concrete strength ("+units.pressure_unit+")")
        self.sy=field("Measured yield slip ("+units.length_unit_name+"; optional)")
        self.su=field("Measured ultimate slip ("+units.length_unit_name+"; optional)")
        self.source=field("Anchorage / concrete / slip source or assumption")
        self.material_group=QGroupBox("Bond_SP01 material settings for all assigned ends")
        material_form=QFormLayout(self.material_group); content.addWidget(self.material_group)
        self.concrete=QComboBox()
        for text,key in (("Stiff, no tension (Ec/Lsp)","stiff"),("Full nonlinear member concrete","full"),
                         ("Nonlinear member concrete, strains scaled by Lsp","scaled")):
            self.concrete.addItem(text,key)
        self.concrete.setCurrentIndex(self.concrete.findData(self.material.get("slip_concrete","stiff")))
        material_form.addRow("Slip-section concrete",self.concrete)
        self.material_fields={}
        for key,label in (("slip_R","Pinching factor R"),("slip_b","Hardening ratio b"),
                          ("slip_sy_mult","Calculated yield-slip scale"),("slip_su_mult","Ultimate/yield slip ratio")):
            value=self.material.get(key,OPENSEES_CASE_DEFAULTS[key])
            widget=QLineEdit(str(value)); material_form.addRow(label,widget)
            self.material_fields[key]=widget
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept); buttons.rejected.connect(self.reject)
        body.addWidget(buttons)
        self.rule.currentTextChanged.connect(self.sync_rule); self.support.currentTextChanged.connect(self.sync_rule)
        self.enable.toggled.connect(self.sync_rule)
        self.member.currentTextChanged.connect(self.switch_row); self.end.currentTextChanged.connect(self.switch_row); self.show_row()
    def accept(self):
        if not self.save_row():return
        try:
            for key,field in self.material_fields.items():
                value=float(field.text())
                if not math.isfinite(value) or value<=0:raise ValueError
                self.material[key]=value
        except ValueError:
            QMessageBox.warning(self,"Bond_SP01 material","The material factors must be finite, positive numbers.");return
        self.material["slip_concrete"]=self.concrete.currentData()
        super().accept()
    def switch_row(self,*_):
        if not self.save_row():
            with QSignalBlocker(self.member), QSignalBlocker(self.end):
                self.member.setCurrentText(self._row[0]); self.end.setCurrentText(self._row[1])
            return
        self.show_row()
    def sync_rule(self,*_):
        rule=self.rule.currentText()
        if rule=="Use case setting":rule=self.case_rule
        cantilever=rule=="CantileverRadau"
        self.signed.setVisible(rule == "HingeRadau")
        for field in (self.support,self.interior,self.span):
            enable_form_field(self.form,field,cantilever)
        for field in (self.lp,self.length_source):
            enable_form_field(self.form,field,rule!="Lobatto")
        for field in (self.anchor,self.fc_source,self.fc,self.sy,self.su,self.source):
            enable_form_field(self.form,field,self.enable.isChecked())
        current=self._row
        self.material_group.setEnabled(self.enable.isChecked() or any(
            (member,side)!=current for member,opt in self.options.items() for side in assigned_ends(opt)))
        self.end_hints.show(self.support,self.support_hint,cantilever,self.member.currentText(),self.case_end)
    def show_row(self,*_):
        self._row=(self.member.currentText(),self.end.currentText())
        opt=self.options.get(self.member.currentText(),{}); end=(opt.get("ends") or {}).get(self.end.currentText(),{})
        saved_rule=opt.get("integration")
        try:rule=canonical(saved_rule) if saved_rule is not None else "Use case setting"
        except ValueError:rule=saved_rule
        self.rule.setCurrentIndex(self.rule.findText(rule))
        self.rule.setPlaceholderText(f"Unsupported: {rule}")
        self.support.setCurrentText(opt.get("hinge_end","Use case setting"))
        self.interior.setValue(opt.get("hinge_interior_points",0))
        self.length_source.setText(opt.get("length_source","")); self.enable.setChecked(bool(end) and end.get("enabled",True))
        self.source.setText(end.get("source","")); self.fc_source.setCurrentText(end.get("fc_source","missing"))
        self.anchor.setCurrentText(end.get("anchorage","assumed"))
        for w,v,convert in [(self.lp,opt.get("hinge_length"),units.to_display_length),(self.span,opt.get("shear_span_m"),units.to_display_length),
                (self.fc,end.get("fc_adj_Pa"),units.to_display_pressure),(self.sy,end.get("sy_m"),units.to_display_length),(self.su,end.get("su_m"),units.to_display_length)]:
            w.setText("" if v is None else f"{convert(v):.15g}")
            w.setProperty("originalText",w.text()); w.setProperty("originalSI",v)
        self.sync_rule()
    def save_row(self):
        key,side=self._row
        if not key:return True
        opt=copy.deepcopy(self.options.get(key,{}))
        try:
            def take(w,convert,allow_zero=False):
                if w.text()==w.property("originalText"):return w.property("originalSI")
                if not w.text().strip():return None
                v=convert(float(w.text()))
                if allow_zero and v==0:return 0.
                if not math.isfinite(v) or v<=0:raise ValueError("Lengths and strengths must be positive.")
                return v
            for k,v in (("integration",self.rule.currentText() or opt.get("integration")),("hinge_end",self.support.currentText()),
                    ("hinge_length",take(self.lp,units.from_display_length,allow_zero=True)),("shear_span_m",take(self.span,units.from_display_length)),
                    ("length_source",self.length_source.text().strip())):
                if v in (None,"","Use case setting"):opt.pop(k,None)
                else:opt[k]=v
            if self.interior.value():opt["hinge_interior_points"]=self.interior.value()
            else:opt.pop("hinge_interior_points",None)
            ends=opt.setdefault("ends",{})
            if self.enable.isChecked():
                entry=dict(anchorage=self.anchor.currentText(),source=self.source.text().strip(),fc_source=self.fc_source.currentText(),
                    fc_adj_Pa=take(self.fc,units.from_display_pressure),sy_m=take(self.sy,units.from_display_length),su_m=take(self.su,units.from_display_length))
                if not entry["source"] or (entry["fc_source"]=="missing")!=(entry["fc_adj_Pa"] is None) or (entry["fc_adj_Pa"] is None and entry["sy_m"] is None):
                    raise ValueError("Identify the source and supply adjoining strength or measured yield slip.")
                for optional in ("sy_m","su_m"):
                    if entry[optional] is None: entry.pop(optional)
                ends[side]=entry
            elif side in ends:
                # Keep the recorded connection properties available when switched off.
                ends[side]["enabled"]=False
            if not ends:opt.pop("ends",None)
        except ValueError as exc:
            QMessageBox.warning(self,"Member assignment",str(exc));return False
        if opt:self.options[key]=opt
        else:self.options.pop(key,None)
        return True
