"""Pytest coverage for Ground-Motion Elastic Response Spectrum Calculator & PyQt6 Dialog."""

import csv
import math
import os
import time
from unittest.mock import patch

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QKeyEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

from app.dialogs.ground_motion_spectrum_dialog import (
    GroundMotionSpectrumDialog,
    discover_modal_periods,
    parse_manual_periods,
)
from core.model import StructuralModel
from core.solver.LTHA.newmark_sdof import exact_analytical_sdof
from core.spectrum.ground_motion_spectrum import (
    G,
    _lfilter_piecewise_exact_sd,
    compute_elastic_response_spectrum,
    evaluate_modal_spectrum_lookup,
    evaluate_sdof_peak,
    read_ground_motion_file,
)


def _synthetic_ground_motion(dt=0.005, duration=15.0):
    """Broadband damped synthetic ground motion in m/s^2 with clear PGA."""
    t = np.arange(0.0, duration + 0.5 * dt, dt)
    env = np.exp(-0.22 * t) * (1.0 - np.exp(-1.2 * t))
    sig = env * (
        1.8 * np.sin(2.0 * np.pi * 1.4 * t)
        + 1.3 * np.sin(2.0 * np.pi * 3.1 * t + 0.7)
        + 0.9 * np.sin(2.0 * np.pi * 6.5 * t + 1.3)
    )
    return t, sig


def test_sa_zero_period_and_short_period_limit_equals_pga():
    """Verify Sa(T = 0) == PGA exactly and Sa(T -> 0) converges to PGA in both m/s^2 and g units."""
    dt = 0.005
    _t, accel_ms2 = _synthetic_ground_motion(dt=dt, duration=12.0)
    pga_ms2 = float(np.max(np.abs(accel_ms2)))
    pga_g = pga_ms2 / G

    spec_si = compute_elastic_response_spectrum(
        accel_ms2, dt, T_min=0.01, T_max=2.0, dT=0.01, zeta=0.05, input_unit="m/s2"
    )
    assert spec_si["periods"][0] == pytest.approx(0.0, abs=1e-12)
    assert spec_si["Sa_g"][0] == pytest.approx(pga_g, rel=1e-12)
    assert spec_si["Sd_m"][0] == 0.0
    assert spec_si["Sv_ms"][0] == 0.0

    # Rigid-oscillator limit T -> 0 (e.g. T = 0.005 s, T = 0.01 s) matches PGA closely
    peak_005 = evaluate_sdof_peak(accel_ms2, dt, T=0.005, zeta=0.05)
    assert peak_005["Sa_g"] == pytest.approx(pga_g, rel=0.02)
    assert spec_si["Sa_g"][1] == pytest.approx(pga_g, rel=0.05)  # T = 0.01 s

    # Input in g gives identical spectrum
    spec_g = compute_elastic_response_spectrum(
        accel_ms2 / G, dt, T_min=0.01, T_max=2.0, dT=0.01, zeta=0.05, input_unit="g"
    )
    np.testing.assert_allclose(spec_g["Sa_g"], spec_si["Sa_g"], rtol=1e-12)


def test_rectangular_pulse_shock_spectrum_matches_exact_analytical():
    """Compare Sa(T) against Chopra's exact undamped rectangular pulse shock spectrum.

    For a boxcar ground acceleration pulse of amplitude A0 and duration td (zeta = 0):
        Rd = omega^2 * Sd / A0 = 2 * sin(pi * td / T)  for td / T < 0.5
        Rd = 2.0                                        for td / T >= 0.5
    """
    dt = 0.0005
    td = 0.20
    t_end = 2.0
    A0 = 2.5  # m/s^2
    t = np.arange(0.0, t_end + 0.5 * dt, dt)
    accel = np.where((t >= 0.0) & (t <= td), A0, 0.0)

    test_periods = [0.10, 0.20, 0.30, 0.40, 0.60, 1.00, 1.50]
    lookup = evaluate_modal_spectrum_lookup(accel, dt, test_periods, zeta=0.0, method="exact")
    for row in lookup:
        T = row["T"]
        ratio = td / T
        rd_exact = 2.0 if ratio >= 0.5 else 2.0 * math.sin(math.pi * ratio)
        rd_num = row["Sa_ms2"] / A0
        assert rd_num == pytest.approx(rd_exact, rel=2e-3)


def test_damped_harmonic_excitation_matches_exact_analytical_and_vectorized_parity():
    """Verify harmonic base excitation against closed-form Duhamel peak and scalar/vectorized parity."""
    dt = 0.002
    zeta = 0.05
    A0 = 1.5  # m/s^2
    T_drive = 0.50
    Omega = 2.0 * math.pi / T_drive
    # Long enough for steady-state peak to govern at resonance and off-resonance
    t = np.arange(0.0, 25.0 + 0.5 * dt, dt)
    accel = A0 * np.sin(Omega * t)

    def _exact_harmonic_peak_sd(T_n):
        w = 2.0 * math.pi / T_n
        wd = w * math.sqrt(1.0 - zeta * zeta)
        beta = Omega / w
        denom = (1.0 - beta * beta) ** 2 + (2.0 * zeta * beta) ** 2
        # Steady-state u_p(t) = -(A0/w^2) * [C*sin(Omega t) + D*cos(Omega t)]
        C = (1.0 - beta * beta) / denom
        D = -(2.0 * zeta * beta) / denom
        u_p = -(A0 / (w * w)) * (C * np.sin(Omega * t) + D * np.cos(Omega * t))
        # Homogeneous initial conditions u(0) = 0, u'(0) = 0
        A_h = (A0 / (w * w)) * D
        B_h = ((A0 / (w * w)) * (C * Omega) + zeta * w * A_h) / wd
        u_h = np.exp(-zeta * w * t) * (A_h * np.cos(wd * t) + B_h * np.sin(wd * t))
        return float(np.max(np.abs(u_p + u_h)))

    spec = compute_elastic_response_spectrum(
        accel, dt, T_min=0.25, T_max=1.00, dT=0.25, zeta=zeta, include_zero_period=True, method="exact"
    )
    for idx, T_n in enumerate(spec["periods"]):
        if T_n <= 0.0:
            continue
        sd_exact = _exact_harmonic_peak_sd(T_n)
        sa_exact_g = ((2.0 * math.pi / T_n) ** 2) * sd_exact / G
        assert spec["Sa_g"][idx] == pytest.approx(sa_exact_g, rel=2e-3)

        # Vectorized sweep must match scalar exact_analytical_sdof to machine precision
        scalar = evaluate_sdof_peak(accel, dt, T_n, zeta=zeta, method="exact")
        assert spec["Sa_g"][idx] == pytest.approx(scalar["Sa_g"], rel=1e-11)

    # Also check Newmark method option runs and agrees closely
    spec_nm = compute_elastic_response_spectrum(
        accel, dt, T_min=0.50, T_max=0.50, dT=0.25, zeta=zeta, include_zero_period=False, method="newmark"
    )
    assert spec_nm["Sa_g"][0] == pytest.approx(spec["Sa_g"][2], rel=1e-2)


def test_inp_single_and_whitespace_two_column_file_parsing(tmp_path):
    """Verify .inp ground motion files (1-column and space-delimited 2-column) parse cleanly."""
    dt = 0.005
    t, a_ms2 = _synthetic_ground_motion(dt=dt, duration=1.0)
    a_g = a_ms2 / G

    f_1col = tmp_path / "record_1col.inp"
    f_1col.write_text("\n".join(f"{v:.8f}" for v in a_g), encoding="utf-8")
    vals1, dt1 = read_ground_motion_file(str(f_1col), header_skip=0, accel_col=0, time_col_mode=False, dt_fallback=dt)
    assert dt1 == pytest.approx(dt)
    np.testing.assert_allclose(vals1, a_g, rtol=1e-7, atol=1e-8)

    f_2col = tmp_path / "record_2col.inp"
    lines = ["HEADER LINE: Record in g"] + [f"{ti:10.4f}   {ai:14.8f}" for ti, ai in zip(t, a_g)]
    f_2col.write_text("\n".join(lines), encoding="utf-8")
    vals2, dt2 = read_ground_motion_file(str(f_2col), header_skip=1, accel_col=0, time_col_mode=True, dt_fallback=0.01)
    assert dt2 == pytest.approx(dt, rel=1e-6)
    np.testing.assert_allclose(vals2, a_g, rtol=1e-7, atol=1e-8)


def test_ground_motion_spectrum_dialog_modal_lookup_and_exports(tmp_path):
    """Verify PyQt6 dialog auto-pulls modal periods, plots markers, supports manual periods & exports."""
    app = QApplication.instance() or QApplication([])
    dt = 0.005
    _t, accel_ms2 = _synthetic_ground_motion(dt=dt, duration=8.0)

    model = StructuralModel("SpecTestModel")
    model.th_functions = {
        "ELCENTRO_SYN": {
            "type": "FromFile",
            "name": "ELCENTRO_SYN",
            "dt": dt,
            "values": accel_ms2.tolist(),
        }
    }
    modal_periods = [0.82, 0.27, 0.14, 0.09]
    model.results = {
        "status": "SUCCESS",
        "info": {"type": "Modal Analysis", "case_name": "MODAL"},
        "tables": {
            "periods": [
                {"mode": i + 1, "T": t_i, "f": 1.0 / t_i, "omega": 2.0 * math.pi / t_i}
                for i, t_i in enumerate(modal_periods)
            ]
        },
    }

    pairs, src = discover_modal_periods(model)
    assert src == "MODAL"
    assert [t for _, t in pairs] == modal_periods
    assert parse_manual_periods("0.3, 0.75; 1.2") == [0.3, 0.75, 1.2]

    dlg = GroundMotionSpectrumDialog(model)
    try:
        # Auto-pulled 4 modal periods and computed exact Sa(T_i)
        assert dlg.table_lookup.rowCount() == 4
        assert dlg.table_lookup.horizontalHeaderItem(0).text() == "Mode"
        assert dlg.table_lookup.horizontalHeaderItem(3).text() == "Sa (g)"

        for row_idx, t_i in enumerate(modal_periods):
            expected_peak = evaluate_sdof_peak(accel_ms2, dt, t_i, zeta=0.05)
            assert dlg.table_lookup.item(row_idx, 0).text() == f"Mode {row_idx + 1}"
            assert float(dlg.table_lookup.item(row_idx, 1).text()) == pytest.approx(t_i, abs=1e-4)
            assert float(dlg.table_lookup.item(row_idx, 3).text()) == pytest.approx(expected_peak["Sa_g"], rel=1e-3)

        # Verify clean readable pill labels ("Mode 1".."Mode 4") appear by default and can be toggled off/on
        assert dlg.chk_show_labels.isChecked() is True
        ann_texts = [txt.get_text() for txt in dlg.plot.ax.texts]
        for k in range(1, 5):
            assert f"Mode {k}" in ann_texts
        assert all(txt.get_bbox_patch() is not None for txt in dlg.plot.ax.texts)

        dlg.chk_show_labels.setChecked(False)
        assert len(dlg.plot.ax.texts) == 0
        assert len(dlg._marker_artists) >= 2  # dots + drop-lines remain visible

        dlg.chk_show_labels.setChecked(True)
        assert len(dlg.plot.ax.texts) == 4

        dlg.chk_plot_modes.setChecked(False)
        assert dlg.chk_show_labels.isEnabled() is False
        assert dlg._marker_artists == []
        assert len(dlg.plot.ax.texts) == 0
        dlg.chk_plot_modes.setChecked(True)
        assert dlg.chk_show_labels.isEnabled() is True
        assert len(dlg.plot.ax.texts) == 4

        # Column 0 is editable (custom label updates plot + persists across damping changes); cols 1..3 read-only
        assert bool(dlg.table_lookup.item(0, 0).flags() & Qt.ItemFlag.ItemIsEditable)
        assert not bool(dlg.table_lookup.item(0, 1).flags() & Qt.ItemFlag.ItemIsEditable)
        dlg.table_lookup.item(0, 0).setText("1st Sway")
        assert "1st Sway" in [txt.get_text() for txt in dlg.plot.ax.texts]
        assert "Mode 1" not in [txt.get_text() for txt in dlg.plot.ax.texts]

        # Custom label persists when damping / recompute runs
        dlg.spin_damping_pct.setValue(2.0)
        dlg.compute_and_update()
        assert dlg.table_lookup.item(0, 0).text() == "1st Sway"
        assert "1st Sway" in [txt.get_text() for txt in dlg.plot.ax.texts]
        dlg.spin_damping_pct.setValue(5.0)
        dlg.compute_and_update()

        # Max Modes spinbox controls how many modes are displayed
        dlg.spin_max_modes.setValue(2)
        assert dlg.table_lookup.rowCount() == 2
        dlg.spin_max_modes.setValue(4)
        assert dlg.table_lookup.rowCount() == 4

        # Press Del key on table to delete renamed Mode 1 + Mode 2, then Pull Modal Periods to restore defaults
        dlg.table_lookup.selectRow(1)
        del_evt = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        dlg.table_lookup.keyPressEvent(del_evt)
        assert dlg.table_lookup.rowCount() == 3
        remaining = [dlg.table_lookup.item(r, 0).text() for r in range(dlg.table_lookup.rowCount())]
        assert remaining == ["1st Sway", "Mode 3", "Mode 4"]

        # Export modal lookup CSV reflects custom label "1st Sway"
        custom_csv = tmp_path / "custom_modal_lookup.csv"
        assert dlg.export_modal_lookup_csv(out_path=str(custom_csv)) == str(custom_csv)
        with open(custom_csv, "r", encoding="utf-8") as f:
            crows = list(csv.reader(f))
        assert crows[1][0] == "1st Sway"

        dlg.pull_modal_periods(recompute=True, user_initiated=False)
        assert dlg.table_lookup.rowCount() == 4
        assert dlg.table_lookup.item(0, 0).text() == "Mode 1"

        # Export high-res PNG, full spectrum CSV, and modal lookup CSV
        png_path = tmp_path / "spectrum.png"
        spec_csv = tmp_path / "spectrum.csv"
        modal_csv = tmp_path / "modal_lookup.csv"

        assert dlg.export_plot_png(out_path=str(png_path)) == str(png_path)
        assert png_path.exists() and png_path.stat().st_size > 5000
        loaded_png = QImage(str(png_path))
        assert not loaded_png.isNull() and loaded_png.width() >= 1000

        assert dlg.export_spectrum_csv(out_path=str(spec_csv)) == str(spec_csv)
        with open(spec_csv, "r", encoding="utf-8") as f:
            rows = list(csv.reader(f))
        assert rows[0] == ["T_s", "Sa_g", "Sv_m_s", "Sd_m"]
        assert float(rows[1][0]) == pytest.approx(0.0)
        assert len(rows) == 1 + len(dlg._last_spectrum["periods"])

        assert dlg.export_modal_lookup_csv(out_path=str(modal_csv)) == str(modal_csv)
        with open(modal_csv, "r", encoding="utf-8") as f:
            mrows = list(csv.reader(f))
        assert mrows[0][:4] == ["Mode", "T_s", "f_Hz", "Sa_g"]
        assert len(mrows) == 5

        # Switch to manual periods and verify recomputation
        dlg.rb_modal_manual.setChecked(True)
        dlg.edit_manual_periods.setText("0.50, 1.20")
        assert dlg.table_lookup.rowCount() == 2
        assert float(dlg.table_lookup.item(0, 1).text()) == pytest.approx(0.50)
        assert float(dlg.table_lookup.item(1, 1).text()) == pytest.approx(1.20)
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()


def test_lfilter_matches_scalar_exact_and_runs_fast():
    """Verify C-level lfilter SDOF matches exact_analytical_sdof to machine precision and stays fast."""
    rng = np.random.default_rng(7)
    accel = rng.standard_normal(12000)
    dt = 0.005

    # Exact parity on damped, undamped, and very short (2- and 3-sample) arrays
    for zeta in (0.0, 0.05):
        for n_len in (2, 3, 250):
            for T in (0.05, 0.5, 2.0):
                u_ref, _, _ = exact_analytical_sdof(accel[:n_len], dt, T, zeta)
                sd_ref = float(np.max(np.abs(u_ref)))
                sd_fast = _lfilter_piecewise_exact_sd(accel[:n_len], dt, T, zeta)
                assert sd_fast == pytest.approx(sd_ref, rel=1e-11, abs=1e-15)

    # Full 401-period sweep + 12-mode lookup on a 12,000-sample record must stay well under 1.5 s
    t0 = time.perf_counter()
    spec = compute_elastic_response_spectrum(accel, dt, T_min=0.01, T_max=4.0, dT=0.01, zeta=0.05)
    lookup = evaluate_modal_spectrum_lookup(
        accel, dt, [0.9, 0.35, 0.2, 0.14, 0.1, 0.08, 0.06, 0.05, 0.04, 0.03, 0.02, 0.015], zeta=0.05
    )
    elapsed = time.perf_counter() - t0
    assert len(spec["periods"]) == 401
    assert len(lookup) == 12
    assert elapsed < 1.5, f"Spectrum + 12-mode lookup took {elapsed:.2f}s (expected < 1.5s)"


def test_dialog_informs_user_when_modal_results_missing():
    """When no modal results exist, instruct user to run Modal once, unlock, and come back."""
    app = QApplication.instance() or QApplication([])
    model = StructuralModel("NoModalYet")
    model.th_functions = {
        "REC1": {"type": "FromFile", "name": "REC1", "dt": 0.005, "values": [0.0, 1.0, -1.0, 0.0]}
    }
    dlg = GroundMotionSpectrumDialog(model)
    try:
        hint = dlg.lbl_modal_source.text().lower()
        assert "modal" in hint and "unlock" in hint
        assert dlg.table_lookup.rowCount() == 0

        with patch.object(QMessageBox, "information") as mock_info:
            dlg.pull_modal_periods(recompute=True, user_initiated=True)
            assert mock_info.call_count == 1
            msg = mock_info.call_args[0][2].lower()
            assert "modal" in msg and "unlock" in msg
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
