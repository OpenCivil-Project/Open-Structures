"""
One place that knows which dialog edits which function type.

A function dict without a "type" key is TSC-2018 (old projects).
"""
ADD_TYPES = ["TSC-2018", "General", "Arbitrary"]


def function_type(data):
    return (data or {}).get("type", "TSC-2018")


def _dialog_class(ftype):
    if ftype == "General":
        from app.dialogs.general_spectrum_dialog import GeneralSpectrumDialog
        return GeneralSpectrumDialog
    if ftype == "Arbitrary":
        from app.dialogs.arbitrary_spectrum_dialog import ArbitrarySpectrumDialog
        return ArbitrarySpectrumDialog
    from app.dialogs.response_spectrum_dialog import ResponseSpectrumDialog
    return ResponseSpectrumDialog


def populate_tsc(dlg, data):
    """Fill the (untouched) TSC dialog from a saved dict. Damping stays 0.05 and greyed."""
    dlg.input_name.setText(data.get('name', ''))
    dlg.in_ss.setText(str(data.get('Ss', 0.55)))
    dlg.in_s1.setText(str(data.get('S1', 0.22)))
    dlg.in_tl.setText(str(data.get('TL', 6.0)))
    dlg.in_R.setText(str(data.get('R', 8.0)))
    dlg.in_D.setText(str(data.get('D', 3.0)))
    dlg.in_I.setText(str(data.get('I', 1.0)))
    dlg.combo_site.setCurrentText(data.get('SiteClass', 'ZB'))
    dlg.combo_dir.setCurrentText(data.get('Direction', 'Horizontal'))
    dlg.combo_interp.setCurrentIndex(0 if data.get('Interpolation', 'Linear') == "Linear" else 1)
    dlg.update_graph()


def make_dialog(ftype, parent=None, data=None, default_name=None):
    """Build the editor for `ftype`, optionally filled from `data`."""
    dlg = _dialog_class(ftype)(parent)
    if data is not None:
        if ftype in ("General", "Arbitrary"):
            dlg.load_data(data)
        else:
            populate_tsc(dlg, data)
    elif default_name:
        dlg.input_name.setText(default_name)
    return dlg


def make_preview(data, parent=None):
    ftype = function_type(data)
    dlg = make_dialog(ftype, parent, data)
    name = data.get('name', '')
    if ftype in ("General", "Arbitrary"):
        dlg.set_preview(f"Preview: {name}")
    else:
        dlg.setWindowTitle(f"Preview: {name}")
        dlg.input_name.setReadOnly(True)
        dlg.btn_ok.setText("Close")
        dlg.btn_cancel.setVisible(False)
    return dlg
