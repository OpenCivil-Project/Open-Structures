from PyQt6.QtWidgets import QApplication, QLabel
from app.dialogs.load_case_dialog import NonlinearParametersDialog
from app.dialogs.opensees_member_ends import MemberEndsDialog
from core.model import StructuralModel, LoadCase


def test_case_default_preserves_explicit_assignments_and_length_inheritance():
    app = QApplication.instance() or QApplication([])
    model=StructuralModel("Overrides")
    model.analysis_engine="opensees"
    case=LoadCase("Case","Nonlinear Static")
    opts={"12":{"integration":"Lobatto","hinge_length":.125},"72":{"hinge_end":"J"}}
    case.opensees["member_options"]=opts
    dialog=NonlinearParametersDialog(case, model=model)
    try:
        assert dialog.override_count.text()=="2 member overrides"
        assert any(w.text()=="Case default" for w in dialog.findChildren(QLabel))
        dialog.cmb_os_integ.setCurrentText("HingeRadau")
        dialog.save_to_case()
        assert case.opensees["member_options"]==opts
    finally:dialog.close()
    member=MemberEndsDialog([12,72],opts,case_length="14")
    try:
        member.member.setCurrentText("72")
        assert member.lp.text()=="" and "14" in member.lp.placeholderText()
    finally:member.close()


def test_rung_limit_is_editable_only_with_ladder_and_is_saved_per_case():
    app=QApplication.instance() or QApplication([])
    model=StructuralModel("Time limit");model.analysis_engine="opensees"
    case=LoadCase("Cyclic","Nonlinear Static");other=LoadCase("Other","Nonlinear Static")
    dialog=NonlinearParametersDialog(case,model=model)
    try:
        assert not dialog.rung_timeout.isEnabled() and dialog.rung_timeout.value()==90
        dialog.chk_recovery.setChecked(True)
        assert dialog.rung_timeout.isEnabled()
        dialog.rung_timeout.setValue(23);dialog.save_to_case()
        assert case.opensees["recovery_rung_timeout_seconds"]==23
        assert other.opensees.get("recovery_rung_timeout_seconds",90)==90
    finally:dialog.close()
    reopened=NonlinearParametersDialog(case,model=model)
    try:assert reopened.rung_timeout.isEnabled() and reopened.rung_timeout.value()==23
    finally:reopened.close()
