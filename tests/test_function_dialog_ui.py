"""Function previews preserve analysis inputs while providing shared plot controls."""

import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtWidgets import QApplication, QAbstractItemView, QDialog, QMessageBox

from app.dialogs.response_spectrum_dialog import ResponseSpectrumDialog
from app.dialogs.time_history_function_dialog import TimeHistoryFunctionDialog
from app.dialogs.time_history_manager import TimeHistoryManagerDialog, record_preview
from app.ui import theme
from app.ui.function_plot import FunctionPlot


class FunctionDialogUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def own(self, widget):
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        return widget

    def record(self, name="Motion", values=None, dt=.02):
        return dict(type="FromFile", name=name, file_path="missing-record.csv",
                    dt=dt, header_skip=0, accel_col=0, time_col_mode=False,
                    values=[0., .4, -.7, .2, 0.] if values is None else values)

    def manager(self, records=None, cases=None):
        records = records or {"Motion": self.record()}
        model = SimpleNamespace(th_functions=records, load_cases=cases or {})
        return model, self.own(TimeHistoryManagerDialog(model))

    def edit(self, manager, name, data):
        manager.refresh_list(select_names=[name])
        with patch("app.dialogs.time_history_manager.TimeHistoryFunctionDialog") as editor:
            editor.return_value.exec.return_value = QDialog.DialogCode.Accepted
            editor.return_value.get_data.return_value = data
            manager.modify_function()

    def test_cached_time_history_reopens_without_source_and_preserves_values(self):
        saved = self.record(values=[0., 1.234567890123, -3.456789012345, .001], dt=.0075)
        original = copy.deepcopy(saved)
        dialog = self.own(TimeHistoryFunctionDialog())
        with patch.object(dialog, "_read_file", return_value=None):
            dialog.populate(saved)
            np.testing.assert_array_equal(dialog.ax.lines[0].get_xdata(),
                                          np.arange(len(saved["values"])) * saved["dt"])
            np.testing.assert_array_equal(dialog.ax.lines[0].get_ydata(), saved["values"])
            dialog.plot._on_mouse_move(SimpleNamespace(inaxes=dialog.ax, xdata=saved["dt"], ydata=0.))
            self.assertIn("t =", dialog.lbl_cursor.text())
            self.assertIn(" s", dialog.lbl_cursor.text())
            self.assertIn("a =", dialog.lbl_cursor.text())
            self.assertNotIn("m/s²", dialog.lbl_cursor.text())
            self.assertEqual(dialog.ax.get_ylabel(), "Acceleration")
            dialog._on_ok()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.get_data(), {**original, "trim_start_s": None, "trim_end_s": None})
        self.assertEqual(saved, original)

    def test_time_history_file_import_retains_column_and_header_behavior(self):
        dialog = self.own(TimeHistoryFunctionDialog())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "record.csv"
            path.write_text("time,acceleration\n0,0.25\n.02,-.75\n.04,0.5\n", encoding="utf-8")
            dialog.input_path.setText(str(path))
            dialog.spin_header.setValue(1)
            dialog.spin_col.setValue(1)
            dialog.input_dt.setText("0.02")
            dialog._reload_and_plot()
            result = dialog.get_data()
        self.assertEqual(result["values"], [.25, -.75, .5])
        self.assertEqual(result["header_skip"], 1)
        self.assertEqual(result["accel_col"], 1)
        self.assertEqual(result["dt"], .02)
        np.testing.assert_array_equal(dialog.ax.lines[0].get_ydata(), result["values"])

    def test_time_window_preview_reopen_and_opensees_resolution(self):
        from core.opensees_port.os_th_input import excitation

        full = [14., 0., 1., -2., 3., -7., .5, 4., 0., 1., -20.]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "record.csv"
            path.write_text("time,acceleration\n" + "".join(
                f"{i / 10},{a}\n" for i, a in enumerate(full)), encoding="utf-8")
            dialog = self.own(TimeHistoryFunctionDialog())
            dialog.populate(dict(self.record(dt=.1, values=[999.]), file_path=str(path),
                                 header_skip=1, time_col_mode=True))
            dialog.input_trim_start.setText("0.3")
            dialog.input_trim_end.setText("0.7")
            np.testing.assert_array_equal(dialog._full_values, full)
            np.testing.assert_array_equal(dialog.ax.lines[0].get_ydata(), full[3:8])
            np.testing.assert_allclose(dialog.ax.lines[0].get_xdata(), [0., .1, .2, .3, .4])
            self.assertEqual(dialog.plot.subtitle.text(), "Acceleration record (trimmed 0.30 s – 0.70 s)")
            self.assertEqual(dialog.lbl_stats.text(), "5 points    Duration: 0.40 s    PGA: 7.0000")

            dialog.input_dt.setText("0.2")
            np.testing.assert_array_equal(dialog.ax.lines[0].get_ydata(), full[2:4])
            np.testing.assert_allclose(dialog.ax.lines[0].get_xdata(), [0., .2])
            dialog.input_dt.setText("0.1")
            dialog.btn_ok.click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            saved = dialog.get_data()
            self.assertEqual((saved["trim_start_s"], saved["trim_end_s"]), (.3, .7))
            self.assertEqual(saved["values"], full[3:8])
            self.assertEqual(record_preview(saved)[1:], (5, 7.))

            for values in (saved["values"], []):
                with self.subTest(from_file=not values):
                    motions, dt, duration = excitation(
                        {"th_functions": [dict(saved, values=values)]},
                        {"th_loads": [("U1", "Motion", 2.)]})
                    self.assertEqual(dt, .1)
                    self.assertAlmostEqual(duration, .4)
                    accelerations = [motions[0].at(i * dt)[0] for i in range(5)]
                    np.testing.assert_allclose(accelerations, 2 * np.array(full[3:8]))
                    self.assertEqual(motions[0].at(duration + dt)[0], 0.)

            reopened = self.own(TimeHistoryFunctionDialog())
            reopened.populate(saved)
            self.assertEqual(reopened.input_trim_start.text(), "0.3")
            self.assertEqual(reopened.input_trim_end.text(), "0.7")
            self.assertEqual(reopened.get_data(), saved)
            reopened.input_trim_start.setText("0.11")
            reopened.input_trim_end.setText("0.89")
            self.assertEqual(reopened.get_data()["values"], full[2:9])
            reopened.input_trim_start.setText("0.8")
            reopened.input_trim_end.setText("20")
            self.assertEqual(reopened.get_data()["values"], full[8:])
            reopened.btn_reset_trim.click()
            self.assertEqual(reopened.plot.subtitle.text(), "Acceleration record")
            self.assertEqual(reopened.get_data()["values"], full)
            self.assertIsNone(reopened.get_data()["trim_start_s"])
            self.assertIsNone(reopened.get_data()["trim_end_s"])

    def test_time_window_missing_file_preserves_cached_sample_coordinates(self):
        dialog = self.own(TimeHistoryFunctionDialog())
        saved = dict(self.record(dt=.1, values=[3., 4., 5.]), trim_start_s=.21, trim_end_s=.59)
        dialog.populate(saved)
        self.assertEqual(dialog.get_data(), saved)
        self.assertEqual(dialog.plot.subtitle.text(), "Acceleration record (trimmed 0.30 s – 0.50 s)")
        self.assertFalse(dialog.btn_reset_trim.isEnabled())
        dialog.input_trim_start.setText("0.4")
        self.assertEqual(dialog.get_data()["values"], [4., 5.])
        dialog.input_trim_start.setText("0")
        dialog.input_trim_end.setText("0")
        available = dialog.get_data()
        self.assertEqual(available["values"], saved["values"])
        self.assertAlmostEqual(available["trim_start_s"], .3)
        self.assertAlmostEqual(available["trim_end_s"], .5)

    def test_short_time_window_in_180_second_record(self):
        values = np.zeros(36_001)
        values[100] = 17.
        values[24_003] = -2.25
        dialog = self.own(TimeHistoryFunctionDialog())
        dialog.populate(self.record(dt=.005, values=values.tolist()))
        dialog.input_trim_start.setText("118.75")
        dialog.input_trim_end.setText("121.25")
        self.assertEqual(dialog.get_data()["values"], values[23_750:24_251].tolist())
        self.assertEqual(dialog.lbl_stats.text(), "501 points    Duration: 2.50 s    PGA: 2.2500")

    def test_time_window_validation_and_open_bounds(self):
        dialog = self.own(TimeHistoryFunctionDialog())
        dialog.populate(self.record(dt=.1))
        dialog.input_trim_start.setText("0.2")
        for end in ("0.2", "0.1", "inf", "bad"):
            with self.subTest(end=end), patch.object(QMessageBox, "warning") as warning:
                dialog.input_trim_end.setText(end)
                dialog.btn_ok.click()
                warning.assert_called_once()
                self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
        dialog.input_trim_end.setText("0.21")
        np.testing.assert_array_equal(dialog.ax.lines[0].get_ydata(), [-.7])
        with patch.object(QMessageBox, "warning") as warning:
            dialog.btn_ok.click()
            self.assertIn("at least two", warning.call_args.args[-1])
        dialog.input_trim_start.setText("0.201")
        self.assertFalse(dialog.ax.lines)
        self.assertEqual(dialog.lbl_stats.text(), "")
        dialog.input_trim_start.setText("0.2")
        dialog.input_trim_end.setText("0")
        self.assertEqual(dialog.get_data()["values"], [-.7, .2, 0.])
        self.assertIsNone(dialog.get_data()["trim_end_s"])
        dialog.input_trim_start.setText("0")
        self.assertEqual(dialog.get_data()["values"], self.record()["values"])
        self.assertIsNone(dialog.get_data()["trim_start_s"])

    def test_spectrum_plot_matches_generator_in_both_directions(self):
        dialog = self.own(ResponseSpectrumDialog())
        dialog.in_ss.setText("0.91")
        dialog.in_s1.setText("0.34")
        dialog.in_R.setText("5.0")
        dialog.in_D.setText("2.5")
        dialog.in_I.setText("1.2")
        dialog.in_tl.setText("7.0")
        dialog.combo_site.setCurrentText("ZD")
        for direction in ("Horizontal", "Vertical"):
            with self.subTest(direction=direction):
                dialog.combo_dir.setCurrentText(direction)
                dialog.update_graph()
                data = dialog.get_data()
                periods, accels, _ = dialog.generator.generate_spectrum_curve(
                    data["Ss"], data["S1"], data["SiteClass"], data["R"],
                    data["D"], data["I"], data["TL"], direction=direction)
                np.testing.assert_array_equal(dialog.ax.lines[0].get_xdata(), periods)
                from core.units import unit_registry
                from core.spectrum.spectra import G
                np.testing.assert_array_equal(dialog.ax.lines[0].get_ydata(),
                                              unit_registry.to_display_acceleration(np.asarray(accels)*G))
                self.assertEqual(dialog.table.rowCount(), len(periods))

    def test_both_function_plots_follow_theme_without_changing_zoom_or_inputs(self):
        history = self.own(TimeHistoryFunctionDialog())
        history.populate(self.record())
        spectrum = self.own(ResponseSpectrumDialog())
        before_theme = theme.current_theme()
        try:
            for dialog in (history, spectrum):
                before = copy.deepcopy(dialog.get_data())
                dialog.ax.set_xlim(.01, .04)
                dialog.ax.set_ylim(-.3, .5)
                dialog.nav.user_zoomed = True
                for name in ("Light", "Dark"):
                    theme.set_theme(name, self.app)
                    np.testing.assert_allclose(dialog.ax.get_xlim(), (.01, .04))
                    np.testing.assert_allclose(dialog.ax.get_ylim(), (-.3, .5))
                    self.assertTrue(dialog.nav.user_zoomed)
                    self.assertEqual(dialog.get_data(), before)
                    self.assertEqual(dialog.ax.lines[0].get_color(), theme.COLORS["accent"])
        finally:
            theme.set_theme(before_theme, self.app)

    def test_function_dialog_completion_removes_theme_callbacks(self):
        for dialog_type in (TimeHistoryFunctionDialog, ResponseSpectrumDialog):
            for result in (QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected):
                with self.subTest(dialog=dialog_type.__name__, result=result):
                    dialog = self.own(dialog_type())
                    self.assertIn(dialog._on_theme_changed, theme._listeners)
                    self.assertIn(dialog.plot._theme_callback, theme._listeners)
                    dialog.done(result)
                    self.assertNotIn(dialog._on_theme_changed, theme._listeners)
                    self.assertNotIn(dialog.plot._theme_callback, theme._listeners)

    def test_spectrum_manager_can_reopen_and_collect_closed_plot_dialogs(self):
        # Run native object finalization in a child: the original regression was
        # an access violation during cyclic GC, which would kill a test runner.
        script = textwrap.dedent("""
            import copy
            import gc
            import weakref
            from types import SimpleNamespace
            from PyQt6.QtCore import QCoreApplication, QEvent, QTimer
            from PyQt6.QtWidgets import QApplication
            from app.dialogs.response_spectrum_dialog import ResponseSpectrumDialog
            from app.dialogs.response_spectrum_manager import ResponseSpectrumManagerDialog
            from app.ui import theme

            app = QApplication([])
            record = dict(type='TSC-2018', name='Saved spectrum', Ss=.91,
                          S1=.34, TL=6., R=8., D=3., I=1., SiteClass='ZD',
                          Direction='Horizontal', Damping=.05, Interpolation='Linear')
            model = SimpleNamespace(functions={record['name']: record})
            original = copy.deepcopy(model.functions)
            before_manager = list(theme._listeners)
            manager = ResponseSpectrumManagerDialog(model)
            manager.show()
            app.processEvents()
            baseline = list(theme._listeners)
            opened = []

            def draw_and_close():
                dialog = app.activeModalWidget()
                assert isinstance(dialog, ResponseSpectrumDialog), type(dialog)
                opened.append(weakref.ref(dialog))
                dialog.canvas.draw()
                dialog.btn_values.click()
                assert dialog.values_dialog.isVisible()
                dialog.values_dialog.close()
                dialog.reject()

            for cycle in range(8):
                print('Opening saved spectrum', cycle, flush=True)
                QTimer.singleShot(0, draw_and_close)
                manager.btn_mod.click()
                app.processEvents()
                gc.collect()
                assert len(opened) == cycle + 1
                assert theme._listeners == baseline
                assert model.functions == original

            manager.close()
            manager.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            del manager
            gc.collect()
            assert all(ref() is None for ref in opened)
            assert theme._listeners == before_manager
            print('Repeated spectrum dialogs and final collection passed', flush=True)
        """)
        environment = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        result = subprocess.run(
            [sys.executable, "-X", "faulthandler", "-B", "-c", script],
            cwd=Path(__file__).resolve().parents[1], env=environment,
            capture_output=True, text=True, timeout=40,
        )
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-6000:])
        self.assertIn("Repeated spectrum dialogs and final collection passed", result.stdout)

    def test_shared_plot_cursor_uses_nearest_sample_and_fit_restores_full_record(self):
        plot = self.own(FunctionPlot())
        plot.prepare("Time (s)", "Acceleration (m/s²)")
        plot.finish([0., .2, .4], [1., -3., 2.], title="Motion", zero_line=True)
        home = (plot.ax.get_xlim(), plot.ax.get_ylim())
        plot._on_mouse_move(SimpleNamespace(inaxes=plot.ax, xdata=.19, ydata=0.))
        self.assertIn("0.2", plot.lbl_cursor.text())
        self.assertIn("-3", plot.lbl_cursor.text())
        plot.ax.set_xlim(.1, .3)
        plot.ax.set_ylim(-1., 1.)
        plot.nav.user_zoomed = True
        plot.nav.reset_view()
        self.assertEqual((plot.ax.get_xlim(), plot.ax.get_ylim()), home)
        self.assertFalse(plot.nav.user_zoomed)
        plot._on_mouse_move(SimpleNamespace(inaxes=None, xdata=None, ydata=None))
        self.assertEqual(plot.lbl_cursor.text(), "")

    def test_saved_plot_image_keeps_curve_and_screen_view_unchanged(self):
        plot = self.own(FunctionPlot())
        plot.prepare("Time (s)", "Acceleration (m/s²)")
        plot.finish([0., .2, .4], [1., -3., 2.], title="Motion")
        plot.ax.set_xlim(.1, .3)
        plot.ax.set_ylim(-2., .5)
        plot.nav.user_zoomed = True
        view = (plot.ax.get_xlim(), plot.ax.get_ylim())
        series = tuple(np.array(v, copy=True) for v in plot.ax.lines[0].get_data())
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "motion.png"
            with patch("app.ui.function_plot.QFileDialog.getSaveFileName",
                       return_value=(str(destination), "PNG Image (*.png)")):
                plot.save_image()
            self.assertGreater(destination.stat().st_size, 1000)
            self.assertEqual(destination.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual((plot.ax.get_xlim(), plot.ax.get_ylim()), view)
        self.assertTrue(plot.nav.user_zoomed)
        for actual, expected in zip(plot.ax.lines[0].get_data(), series):
            np.testing.assert_array_equal(actual, expected)
        self.assertEqual(plot.ax.get_title(loc="left"), "")

    def test_manager_displays_cached_statistics_without_loading_external_files(self):
        values = [0., .3, -2., 1., 0., .5]
        record = self.record(values=values)
        with patch("builtins.open", side_effect=AssertionError("Preview must use saved samples")):
            model, manager = self.manager({"Motion": record})
        self.assertEqual(manager.table.rowCount(), 1)
        self.assertEqual(manager.table.horizontalHeaderItem(4).text(), "PGA")
        self.assertEqual(manager.table.item(0, 0).text(), "Motion")
        self.assertAlmostEqual(float(manager.table.item(0, 2).text()), .02)
        self.assertAlmostEqual(float(manager.table.item(0, 3).text()), .10)
        self.assertAlmostEqual(float(manager.table.item(0, 4).text()), 2.)
        self.assertEqual(manager.table.selectionMode(), QAbstractItemView.SelectionMode.ExtendedSelection)
        self.assertIs(model.th_functions["Motion"]["values"], values)

    def test_waveform_reduction_retains_short_peaks_and_original_samples(self):
        values = np.zeros(50_000)
        values[113] = 13.
        values[47_891] = -21.
        record = self.record(values=values.tolist())
        original = list(record["values"])
        envelope, count, pga = record_preview(record, buckets=160)
        self.assertLessEqual(len(envelope), 160)
        self.assertEqual(count, 50_000)
        self.assertEqual(max(pair[1] for pair in envelope), 13.)
        self.assertEqual(min(pair[0] for pair in envelope), -21.)
        self.assertEqual(pga, 21.)
        self.assertEqual(record["values"], original)

    def test_manager_cancel_discards_edit_and_multi_delete(self):
        records = {name: self.record(name) for name in ("A", "B", "C")}
        original = copy.deepcopy(records)
        model, manager = self.manager(records)
        updated = self.record("Renamed", values=[.1, .2])
        self.edit(manager, "A", updated)
        manager.refresh_list(select_names=["B", "C"])
        self.assertEqual(set(manager.selected_names()), {"B", "C"})
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            manager.delete_function()
        self.assertEqual(manager.table.rowCount(), 1)
        self.assertEqual(manager.table.horizontalHeaderItem(4).text(), "PGA")
        manager.reject()
        self.assertIs(model.th_functions, records)
        self.assertEqual(model.th_functions, original)

    def test_manager_accept_keeps_dict_and_case_list_identity_when_renaming(self):
        records = {"A": self.record("A"), "B": self.record("B")}
        records["A"]["import_provenance"] = {"station": "Preserve saved metadata"}
        loads = [("X", "A", 2.5), ("Y", "B", .75)]
        case = SimpleNamespace(case_type="LTHA", ltha_loads=loads)
        model, manager = self.manager(records, {"History": case})
        updated = self.record("Renamed", values=[.1, .2])
        self.edit(manager, "A", updated)
        self.assertEqual(loads[0], ("X", "A", 2.5))
        manager.accept()
        self.assertIs(model.th_functions, records)
        self.assertIs(case.ltha_loads, loads)
        self.assertEqual(case.ltha_loads, [("X", "Renamed", 2.5), ("Y", "B", .75)])
        self.assertEqual(records["Renamed"], {
            **updated, "import_provenance": {"station": "Preserve saved metadata"}})
        self.assertNotIn("A", records)

    def test_duplicate_function_rename_does_not_overwrite_saved_record(self):
        records = {"A": self.record("A"), "B": self.record("B", values=[9., 8.])}
        original = copy.deepcopy(records)
        _, manager = self.manager(records)
        with patch.object(QMessageBox, "warning") as warning:
            self.edit(manager, "A", self.record("B", values=[1., 2.]))
        warning.assert_called_once()
        manager.accept()
        self.assertEqual(records, original)

    def test_function_used_by_case_cannot_be_deleted(self):
        records = {"Motion": self.record()}
        case = SimpleNamespace(case_type="LTHA", ltha_loads=[("Z", "Motion", 1.3)])
        _, manager = self.manager(records, {"History": case})
        manager.refresh_list(select_names=["Motion"])
        with patch.object(QMessageBox, "warning") as warning, \
                patch.object(QMessageBox, "question") as question:
            manager.delete_function()
        warning.assert_called_once()
        question.assert_not_called()
        self.assertEqual(manager.table.rowCount(), 1)
        self.assertEqual(manager.table.horizontalHeaderItem(4).text(), "PGA")
        manager.accept()
        self.assertIn("Motion", records)
        self.assertEqual(case.ltha_loads, [("Z", "Motion", 1.3)])


if __name__ == "__main__":
    unittest.main()
