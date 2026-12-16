"""Direct integration controls in the OpenSees load case editor."""
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox,
                             QHBoxLayout, QHeaderView, QPushButton, QSpinBox, QTableWidget,
                             QTableWidgetItem, QVBoxLayout)
from core.model import normalize_th_loads
from core.units import unit_registry


class TimeHistoryPanel(QGroupBox):
    def __init__(self, model, case):
        super().__init__("OpenSees direct integration")
        self.model = model
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        def combo(label, options, selected):
            w = QComboBox()
            w.addItems(options)
            w.setCurrentText(str(selected))
            form.addRow(label,w)
            return w
        def number(label, value, maximum=1e7, auto=False, minimum=0.):
            w=QDoubleSpinBox()
            w.setDecimals(8); w.setRange(minimum,maximum); w.setValue(float(value or 0))
            if auto:
                w.setSpecialValueText("Auto")
            form.addRow(label,w)
            return w
        self.subtype=combo("Analysis subtype",["Nonlinear","Linear"],case.th_subtype)
        self.mass=combo("Mass source",list(getattr(model,"mass_sources",{})) or ["Default"],case.mass_source)
        self.table=QTableWidget(0,3)
        self.table.setHorizontalHeaderLabels(["Direction","Acceleration function",f"Scale factor ({unit_registry.acceleration_unit})"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setMaximumHeight(145)
        layout.addWidget(self.table)
        row=QHBoxLayout(); layout.addLayout(row)
        add=QPushButton("Add motion"); delete=QPushButton("Remove motion")
        row.addStretch(); row.addWidget(add); row.addWidget(delete)
        add.clicked.connect(lambda:self.add())
        delete.clicked.connect(lambda:self.table.removeRow(self.table.currentRow()))
        for d,f,s in normalize_th_loads(case.th_loads):
            self.add(d,f,s)
        form=QFormLayout(); layout.addLayout(form)
        self.dt=number("Analysis time step (s)",case.th_dt,auto=True)
        self.duration=number("Shaking duration (s)",case.th_duration,auto=True)
        self.tail=number("Free vibration tail (s)",case.th_free_vib_tail)
        self.settle=number("Pre-shaking settle buffer (s)",getattr(case,"th_settle_buffer_s",0.0))
        self.settle.setToolTip("Optional zero-acceleration interval integrated before this record when continuing from another Time History case.")
        self.integrator=combo("Integrator",["Newmark","HHT"],case.th_integrator)
        self.gamma=number("Newmark γ",case.th_gamma,2.,minimum=.000001)
        self.beta=number("Newmark β",case.th_beta,2.,minimum=.000001)
        self.alpha=number("HHT α",case.th_alpha,1.,minimum=2/3)
        self.damping=combo("Damping",["Rayleigh","Modal"],case.th_damping_mode)
        self.zeta=number("Damping ratio",case.th_zeta,1.)
        self.stiffness=combo("Rayleigh stiffness",["Subtype default","Committed","Initial"],case._th_stiffness)
        self.t1=number("First period (s)",case.th_t1,auto=True)
        self.t2=number("Second period (s)",case.th_t2,auto=True)
        self.raw=QCheckBox("Use Rayleigh coefficients"); self.raw.setChecked(case.th_rayleigh_override); form.addRow(self.raw)
        self.am=number("Mass coefficient αM (1/s)",case.th_alpha_m)
        self.bk=number("Stiffness coefficient βK (s)",case.th_beta_k)
        self.modes=QSpinBox(); self.modes.setRange(1,999); self.modes.setValue(case.num_modes)
        form.addRow("Modal damping modes",self.modes)
        self.node=combo("Monitored joint",["None",*map(str,getattr(model,"nodes",{}))],case.disp_control_node_id)
        self.dof=combo("Monitored DOF",["U1","U2","U3","R1","R2","R3"],case.disp_control_dof)
        self.collapse=QCheckBox("Stop at monitored or interstory drift limit"); form.addRow(self.collapse)
        self.collapse.setChecked(case.th_collapse_drift_limit is not None)
        self.limit=number("Drift ratio (0.10 = 10%)",case.th_collapse_drift_limit or .1,10.,minimum=1e-8)
        self.stride=QSpinBox(); self.stride.setRange(1,1000000); self.stride.setValue(case.th_output_stride)
        form.addRow("Record time series every N steps",self.stride)
        for w in (self.subtype,self.damping,self.integrator):
            w.currentTextChanged.connect(self.sync)
        self.raw.toggled.connect(self.sync); self.collapse.toggled.connect(self.sync)
        self.sync()

    def add(self,d=None,f=None,s=1.):
        t=self.table; r=t.rowCount()
        if r>=3:
            return
        dirs=["U1","U2","U3"]
        used={t.cellWidget(i,0).currentText() for i in range(r)}
        direction=QComboBox(); direction.addItems(dirs)
        direction.setCurrentText(d or next(i for i in dirs if i not in used))
        function=QComboBox(); function.addItems(list(getattr(self.model,"th_functions",{})))
        if f: function.setCurrentText(f)
        t.insertRow(r); t.setCellWidget(r,0,direction); t.setCellWidget(r,1,function)
        t.setItem(r,2,QTableWidgetItem(str(unit_registry.to_display_acceleration(s))))

    def sync(self,*_):
        linear=self.subtype.currentText()=="Linear"
        if not linear: self.damping.setCurrentText("Rayleigh")
        self.damping.model().item(1).setEnabled(linear)
        ray=self.damping.currentText()=="Rayleigh"
        self.modes.setEnabled(not ray)
        self.stiffness.setEnabled(ray); self.raw.setEnabled(ray)
        for w in (self.t1,self.t2): w.setEnabled(ray and not self.raw.isChecked())
        for w in (self.am,self.bk): w.setEnabled(ray and self.raw.isChecked())
        self.zeta.setEnabled(not ray or not self.raw.isChecked())
        newmark=self.integrator.currentText()=="Newmark"
        self.gamma.setEnabled(newmark); self.beta.setEnabled(newmark); self.alpha.setEnabled(not newmark)
        self.settle.setEnabled(not linear)
        self.limit.setEnabled(self.collapse.isChecked())

    def save(self,case):
        rows=[]
        for i in range(self.table.rowCount()):
            rows.append((self.table.cellWidget(i,0).currentText(),self.table.cellWidget(i,1).currentText(),
                         unit_registry.from_display_acceleration(float(self.table.item(i,2).text()))))
        if not rows: raise ValueError("Add at least one ground motion.")
        case.th_loads=normalize_th_loads(rows)
        case.th_subtype=self.subtype.currentText(); case.mass_source=self.mass.currentText()
        if case.th_subtype=="Linear": case.continue_from_case=None
        case.th_integrator=self.integrator.currentText(); case.th_damping_mode=self.damping.currentText()
        case.th_rayleigh_stiffness=self.stiffness.currentText() if self.stiffness.currentIndex() else None
        for key,w in (("dt",self.dt),("duration",self.duration),("free_vib_tail",self.tail),
                      ("settle_buffer_s",self.settle),("gamma",self.gamma),
                      ("beta",self.beta),("alpha",self.alpha),("zeta",self.zeta),("t1",self.t1),("t2",self.t2),
                      ("alpha_m",self.am),("beta_k",self.bk),("output_stride",self.stride)):
            setattr(case,"th_"+key,w.value())
        case.th_rayleigh_override=self.raw.isChecked()
        case.th_collapse_drift_limit=self.limit.value() if self.collapse.isChecked() else None
        case.num_modes=self.modes.value()
        case.disp_control_node_id=int(self.node.currentText()) if self.node.currentIndex()>0 else None
        case.disp_control_dof=self.dof.currentText()

