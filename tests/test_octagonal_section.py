"""General octagonal section lifecycle, OS core/caps and metadata importer."""
import contextlib
import copy
import io
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox
from PyQt6.QtGui import QImage, QPainter

from app.dialogs.section_dialog import AddSectionDialog, LENGTH_SCALES
from app.dialogs.hinge_dialog import HingePropertyDialog
from app.dialogs.material_dialog import ManderDataDialog
from app.dialogs.opensees_fiber_mesh import build_fiber_cells
from core.model import StructuralModel
from core.octagonal_geometry import octagon_properties, octagon_vertices
from core.opensees_port.os_nonlinear import ConversionError, NonlinearSectionBuilder
from core.opensees_port.os_hinge_results import OpenSeesHingeRecorder
from core.properties import (Material, ManderConfinementData, NonlinearMaterialData, OctagonalSection, RectangularSection,
                             ReinforcementData, compute_rebar_positions)
from core.reinforcement_geometry import section_tie_geometry


def column_data():
    depth=.5
    props=octagon_properties(depth)
    # These stored properties exercise emission; standalone FEM correctness has
    # an independent test, so no new section FEM is needed for every fixture.
    props.update(J=.006,As2=.18,As3=.18)
    return {"materials":[
        {"name":"C","type":"concrete","E":30e9,"nu":.2,"fy":30e6,"fu":0.,
         "nonlinear":NonlinearMaterialData().to_dict()},
        {"name":"S","type":"rebar","E":200e9,"nu":.3,"fy":420e6,"fu":550e6,
         "nonlinear":NonlinearMaterialData(hysteresis_type="Kinematic",os_steel_model="Steel02").to_dict()}],
        "sections":[{"name":"Oct","type":"octagonal","mat_name":"C","d":depth,"properties":props,
                      "reinforcement":ReinforcementData(config="circular",confinement_type="spiral",
                        long_bar_material="S",tie_bar_material="S",clear_cover=.025,
                        long_bar_size="L",tie_bar_size="T",tie_spacing=.1,num_bars_circ=8).to_dict()}],
        "rebar_sizes":[{"id":"L","diameter":.02,"area":math.pi*.02**2/4},
                       {"id":"T","diameter":.01,"area":math.pi*.01**2/4}],
        "elements":[{"sec_name":"Oct"}]}


class RecordingOps:
    def __init__(self): self.calls=[]
    def __getattr__(self,name):
        def record(*args): self.calls.append((name,args))
        return record


class OctagonalSectionLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])

    def material(self): return Material("C",30e9,.2,0.,"concrete",30e6)

    def dialog(self,model,section=None):
        dlg=AddSectionDialog(model,section_data=section,preselected_index=None if section else 7)
        self.addCleanup(dlg.deleteLater); self.addCleanup(dlg.close)
        return dlg

    def test_general_editor_units_preview_and_circular_reinforcement(self):
        model=StructuralModel("Oct"); model.add_material(self.material())
        model.analysis_engine="opensees"
        model.rebar_sizes=[{"id":"L","diameter":.02},{"id":"T","diameter":.01}]
        dlg=self.dialog(model); dlg.combo_length.setCurrentText("m"); dlg.oct_d_spin.setValue(.5)
        dlg.pending_reinforcement=ReinforcementData(config="circular",confinement_type="spiral",
            clear_cover=.025,num_bars_circ=8,long_bar_size="L",tie_bar_size="T")
        for unit,scale in LENGTH_SCALES.items():
            dlg.combo_length.setCurrentText(unit); dlg.update_preview()
            self.assertAlmostEqual(dlg.oct_d_spin.value(),.5*scale,delta=.5*scale*1e-10)
            self.assertAlmostEqual(dlg._get_si(dlg.oct_d_spin),.5)
            preview=dlg.preview_widget.params
            self.assertEqual(preview["type"],"oct")
            self.assertAlmostEqual(preview["oct_d"],.5)
            self.assertEqual(len(preview["rebars"]),8)
            self.assertEqual(len(preview["tie_geometry"]["paths"]),1)
            np.testing.assert_allclose(np.hypot(*np.array(preview["rebars"])[:,:2].T),.205)
        image=QImage(200,200,QImage.Format.Format_ARGB32); image.fill(0xffffffff)
        painter=QPainter(image); dlg.preview_widget.render(painter); painter.end()
        self.assertFalse(image.isNull())

    def test_editor_save_load_uses_saved_fem_properties_without_recomputation(self):
        material=self.material(); model=StructuralModel("Oct"); model.add_material(material)
        section=OctagonalSection("Oct",material,.5,props={"J":.006,"As2":.18,"As3":.18})
        section.reinforcement=ReinforcementData(config="circular",num_bars_circ=8)
        model.add_section(section)
        dlg=self.dialog(model,section)
        self.assertEqual(dlg.type_combo.currentIndex(),7)
        with patch("core.octagonal_geometry.octagon_fem_properties",side_effect=AssertionError("saved FEM must persist")):
            dlg.save()
            with tempfile.TemporaryDirectory() as folder,contextlib.redirect_stdout(io.StringIO()):
                path=Path(folder)/"oct.mf"; model.save_to_file(str(path))
                raw=json.loads(path.read_text()); self.assertEqual(raw["sections"][0]["type"],"octagonal")
                reloaded=StructuralModel("Again"); reloaded.load_from_file(str(path))
                loaded=reloaded.sections["Oct"]
                self.assertIsInstance(loaded,OctagonalSection)
                self.assertEqual((loaded.d,loaded.J,loaded.Asy,loaded.Asz),(.5,.006,.18,.18))
                self.assertEqual(loaded.get_shape_coords(),section.get_shape_coords())
                self.assertEqual(loaded.reinforcement.to_dict(),section.reinforcement.to_dict())

    def test_fem_failure_shows_one_line_reason_and_leaves_section_unavailable(self):
        model=StructuralModel("Oct"); model.add_material(self.material())
        dlg=self.dialog(model)
        with patch("core.octagonal_geometry.octagon_fem_properties",side_effect=ValueError("Octagonal section FEM unavailable: meshing failed.")):
            dlg.save()
        self.assertEqual(model.sections,{})
        self.assertIn("unavailable",dlg.lbl_oct_reason.text())
        self.assertNotIn("\n",dlg.lbl_oct_reason.text())
        self.assertFalse(dlg.btn_ok.isEnabled())
        self.assertFalse(dlg.btn_props.isEnabled())
        dlg.oct_d_spin.setValue(dlg.oct_d_spin.value()*1.1); dlg.update_preview()
        self.assertTrue(dlg.btn_ok.isEnabled())
        self.assertTrue(dlg.btn_props.isEnabled())

    def test_octagonal_preview_requires_explicit_catalog_diameters(self):
        model=StructuralModel("Oct"); model.add_material(self.material())
        dlg=self.dialog(model)
        dlg.pending_reinforcement=ReinforcementData(config="circular",num_bars_circ=8,
            clear_cover=.025,long_bar_size="L",tie_bar_size="T")
        for value in (None,0.,float("nan")):
            with self.subTest(diameter=value):
                model.rebar_sizes=[] if value is None else [{"id":"L","diameter":value},{"id":"T","diameter":.01}]
                dlg.update_preview(); preview=dlg.preview_widget.params
                self.assertEqual(preview["rebars"],[])
                self.assertEqual(preview["tie_geometry"]["paths"],[])
                self.assertIn("requires explicit",dlg.preview_tie_note.text())

    def test_octagon_shared_preview_never_guesses_missing_bar_or_count_inputs(self):
        data=column_data(); material=self.material()
        section=OctagonalSection("Oct",material,.5,props=data["sections"][0]["properties"])
        section.reinforcement=ReinforcementData.from_dict(data["sections"][0]["reinforcement"])
        section.reinforcement.num_bars_circ=8.
        self.assertEqual(len(compute_rebar_positions(section,data["rebar_sizes"])),8)
        self.assertEqual(compute_rebar_positions(section,[]),[])
        missing_diameter=copy.deepcopy(data["rebar_sizes"]); missing_diameter[0].pop("diameter")
        self.assertEqual(compute_rebar_positions(section,missing_diameter),[])
        for field,value in (("clear_cover",None),("clear_cover",float("nan")),
                            ("num_bars_circ",3.4),("num_bars_circ",True)):
            with self.subTest(field=field):
                section.reinforcement=ReinforcementData.from_dict(data["sections"][0]["reinforcement"])
                setattr(section.reinforcement,field,value)
                self.assertEqual(compute_rebar_positions(section,data["rebar_sizes"]),[])
        model=StructuralModel("Oct"); model.add_material(material); model.rebar_sizes=data["rebar_sizes"]
        dlg=self.dialog(model)
        dlg.pending_reinforcement=ReinforcementData.from_dict(data["sections"][0]["reinforcement"])
        dlg.pending_reinforcement.num_bars_circ=8.; dlg.update_preview()
        self.assertEqual(len(dlg.preview_widget.params["rebars"]),8)
        model.rebar_sizes=missing_diameter; dlg.update_preview()
        self.assertEqual(dlg.preview_widget.params["rebars"],[])
        model.rebar_sizes=data["rebar_sizes"]
        dlg.pending_reinforcement.clear_cover=None; dlg.update_preview()
        self.assertEqual(dlg.preview_widget.params["rebars"],[])
        self.assertIn("nonnegative cover",dlg.preview_tie_note.text())

    def test_native_automatic_fibers_are_disabled_for_octagon_with_visible_reason(self):
        model=StructuralModel("Oct"); material=self.material(); model.add_material(material)
        model.add_section(OctagonalSection("Oct",material,.5,props={"J":.006,"As2":.18,"As3":.18}))
        model.add_section(RectangularSection("Rect",material,.5,.5))
        dlg=HingePropertyDialog(model); self.addCleanup(dlg.deleteLater); self.addCleanup(dlg.close)
        dlg.show(); dlg.section_combo.setCurrentText("Oct"); self.app.processEvents()
        self.assertFalse(dlg.default_radio.isEnabled()); self.assertFalse(dlg.calculate_btn.isEnabled())
        self.assertTrue(dlg.default_unavailable_note.isVisible())
        self.assertIn("unavailable for octagonal",dlg.default_unavailable_note.text())
        self.assertNotIn("\n",dlg.default_unavailable_note.text())
        dlg.section_combo.setCurrentText("Rect")
        self.assertTrue(dlg.default_radio.isEnabled()); self.assertTrue(dlg.calculate_btn.isEnabled())
        self.assertFalse(dlg.default_unavailable_note.isVisible())

    def test_mander_frame_selection_uses_circular_core_at_dialog_units(self):
        data=column_data(); model=StructuralModel("Oct"); material=self.material(); model.add_material(material)
        model.analysis_engine="opensees"; model.rebar_sizes=data["rebar_sizes"]
        model.add_material(Material("S",200e9,.3,0.,"rebar",420e6,550e6))
        section=OctagonalSection("Oct",material,.5,props=data["sections"][0]["properties"])
        section.reinforcement=ReinforcementData.from_dict(data["sections"][0]["reinforcement"]); model.add_section(section)
        for unit,scale in (("mm",1000.),("in",1./.0254)):
            with self.subTest(unit=unit):
                dlg=ManderDataDialog(model,ManderConfinementData(),30e6,"MPa",1e-6,unit,scale)
                self.addCleanup(dlg.deleteLater); self.addCleanup(dlg.close)
                dlg.radio_frame.setChecked(True); dlg.combo_frame_sec.setCurrentText("Oct"); dlg._on_frame_sec_changed()
                self.assertTrue(dlg.radio_circ_spiral.isChecked())
                self.assertAlmostEqual(float(dlg.edit_core_diameter.text())/scale,.44,delta=1e-4)
                self.assertAlmostEqual(float(dlg.edit_tie_spacing.text())/scale,.1,delta=1e-4)
                self.assertEqual(dlg.edit_num_long_bars.text(),"8")

    def test_mander_octagon_frame_calculation_disabled_when_cage_input_is_missing(self):
        data=column_data(); model=StructuralModel("Oct"); material=self.material(); model.add_material(material)
        model.analysis_engine="opensees"; model.rebar_sizes=data["rebar_sizes"]
        model.add_material(Material("S",200e9,.3,0.,"rebar",420e6,550e6))
        section=OctagonalSection("Oct",material,.5,props=data["sections"][0]["properties"])
        section.reinforcement=ReinforcementData.from_dict(data["sections"][0]["reinforcement"]); model.add_section(section)
        dlg=ManderDataDialog(model,ManderConfinementData(),30e6,"MPa",1e-6,"mm",1000.)
        self.addCleanup(dlg.deleteLater); self.addCleanup(dlg.close)
        dlg.show(); dlg.radio_frame.setChecked(True); self.app.processEvents()
        before=dlg.data.to_dict()
        for field,value in (("tie_bar_size","missing"),("long_bar_size","missing"),
                            ("num_bars_circ",3.4),("clear_cover",None),("tie_spacing",0.)):
            with self.subTest(field=field):
                section.reinforcement=ReinforcementData.from_dict(data["sections"][0]["reinforcement"])
                setattr(section.reinforcement,field,value); dlg._on_frame_sec_changed()
                self.assertFalse(dlg.update_plot_btn.isEnabled()); self.assertFalse(dlg.geometry_ok_btn.isEnabled())
                self.assertTrue(dlg.frame_unavailable_note.isVisible())
                self.assertIn("unavailable",dlg.frame_unavailable_note.text())
                with self.assertRaisesRegex(ValueError,"unavailable"): dlg._pull_into_data()
                self.assertEqual(dlg.data.to_dict(),before)
        section.reinforcement=ReinforcementData.from_dict(data["sections"][0]["reinforcement"])
        model.rebar_sizes[1]["diameter"]=0.; dlg._on_frame_sec_changed()
        self.assertFalse(dlg.update_plot_btn.isEnabled())
        model.rebar_sizes[1]["diameter"]=.01; dlg._on_frame_sec_changed()
        self.assertTrue(dlg.update_plot_btn.isEnabled()); self.assertTrue(dlg.geometry_ok_btn.isEnabled())
        self.assertFalse(dlg.frame_unavailable_note.isVisible())
        section.reinforcement.num_bars_circ=8.; dlg._on_frame_sec_changed(); dlg._pull_into_data()
        self.assertEqual(dlg.edit_num_long_bars.text(),"8")
        self.assertEqual(dlg.data.num_long_bars,8)

    def test_longitudinal_bar_preview_and_tie_centrelines_use_same_circle(self):
        data=column_data(); material=self.material()
        section=OctagonalSection("Oct",material,.5,props=data["sections"][0]["properties"])
        section.reinforcement=ReinforcementData.from_dict(data["sections"][0]["reinforcement"])
        bars=compute_rebar_positions(section,data["rebar_sizes"])
        np.testing.assert_allclose(np.hypot(*np.array(bars)[:,:2].T),.205)
        tie=section_tie_geometry(data["sections"][0],section.reinforcement,{"L":.02,"T":.01})
        np.testing.assert_allclose(np.hypot(*np.array(tie["paths"][0]).T),.22)


class OctagonalOpenSeesTests(unittest.TestCase):
    def test_core_diameter_and_cap_area_bar_ring_and_material_roles(self):
        data=column_data(); protected=copy.deepcopy(data)
        builder=NonlinearSectionBuilder(data,fiber_size_ratio=16)
        plan=builder.plan_section("Oct")
        self.assertIsNotNone(plan)
        self.assertEqual(plan.shape,"oct")
        self.assertEqual(plan.patches[0]["role"],"core")
        self.assertAlmostEqual(plan.patches[0]["geom"][1]*2.,.5-2.*(.025+.01/2.))
        self.assertEqual(len(plan.bars),8)
        np.testing.assert_allclose(np.hypot(*np.array(plan.bars)[:,:2].T),.205)
        gross=math.pi*.25**2+sum(c["area"] for c in plan.cap_cells)
        self.assertAlmostEqual(gross,octagon_properties(.5)["A"])
        self.assertEqual(data,protected)

    def test_member_and_slip_sections_emit_all_caps_as_cover_concrete(self):
        ops=RecordingOps(); builder=NonlinearSectionBuilder(column_data(),ops=ops,fiber_size_ratio=16)
        built=builder.build_section("Oct"); plan=built["plan"]
        emitted=[args for name,args in ops.calls if name=="fiber"]
        self.assertEqual(len(emitted),len(plan.cap_cells)+8)
        np.testing.assert_allclose([v[2] for v in emitted[:len(plan.cap_cells)]],[c["area"] for c in plan.cap_cells])
        self.assertTrue(all(v[3]==builder._mat_cache[plan.concrete["cover"]["key"]] for v in emitted[:len(plan.cap_cells)]))
        ops.calls.clear()
        builder.build_slip_section("Oct")
        slipped=[args for name,args in ops.calls if name=="fiber"]
        self.assertEqual(len(slipped),len(plan.cap_cells)+8)
        np.testing.assert_allclose([v[:3] for v in slipped],[v[:3] for v in emitted])

    def test_missing_cage_or_fem_or_wrong_config_is_rejected_without_elastic_fallback(self):
        for transform in (lambda s:s.pop("reinforcement"), lambda s:s["properties"].pop("J"),
                          lambda s:s["reinforcement"].update(config="rectangular"),
                          lambda s:s["reinforcement"].update(num_bars_circ=0),
                          lambda s:s["reinforcement"].update(clear_cover=.3)):
            data=column_data(); transform(data["sections"][0])
            with self.assertRaises(ConversionError): NonlinearSectionBuilder(data).plan_section("Oct")

    def test_every_octagon_required_input_missing_is_rejected(self):
        fields=("design_type","config","confinement_type","clear_cover","tie_spacing","num_bars_circ",
                "long_bar_size","tie_bar_size","long_bar_material","tie_bar_material")
        for field in ("d",)+fields:
            with self.subTest(field=field):
                data=column_data(); section=data["sections"][0]
                (section if field=="d" else section["reinforcement"]).pop(field)
                with self.assertRaises(ConversionError): NonlinearSectionBuilder(data).preflight_confinement()
        for field in ("J","As2","As3"):
            with self.subTest(property=field):
                data=column_data(); data["sections"][0]["properties"].pop(field)
                with self.assertRaises(ConversionError): NonlinearSectionBuilder(data).preflight_confinement()

    def test_invalid_octagonal_numeric_and_choice_inputs_are_rejected(self):
        cases={"d":(None,True,0.,-1.,float("nan"),float("inf"),".5"),
               "clear_cover":(True,-.001,float("nan"),".025"),
               "tie_spacing":(True,0.,-.1,float("inf"),".1"),
               "num_bars_circ":(True,0,1,3.4,float("nan"),"8"),
               "design_type":("beam",),"config":("rectangular",),"confinement_type":("", "unknown"),
               "long_bar_size":("","unknown"),"tie_bar_size":("","unknown"),
               "long_bar_material":("","unknown"),"tie_bar_material":("","unknown")}
        for field,values in cases.items():
            for value in values:
                with self.subTest(field=field,value=value):
                    data=column_data(); section=data["sections"][0]
                    (section if field=="d" else section["reinforcement"])[field]=value
                    with self.assertRaises(ConversionError): NonlinearSectionBuilder(data).preflight_confinement()
        for field in ("J","As2","As3"):
            for value in (None,True,0.,float("nan"),".1"):
                with self.subTest(property=field,value=value):
                    data=column_data(); data["sections"][0]["properties"][field]=value
                    with self.assertRaises(ConversionError): NonlinearSectionBuilder(data).preflight_confinement()

    def test_octagonal_bar_catalog_cannot_guess_or_use_invalid_size_values(self):
        for field in ("area","diameter"):
            for index in (0,1):
                for value in (None,True,0.,-.01,float("nan"),".01"):
                    with self.subTest(field=field,index=index,value=value):
                        data=column_data(); data["rebar_sizes"][index][field]=value
                        with self.assertRaises(ConversionError): NonlinearSectionBuilder(data).preflight_confinement()
                data=column_data(); data["rebar_sizes"][index].pop(field)
                with self.assertRaises(ConversionError): NonlinearSectionBuilder(data).preflight_confinement()
        data=column_data(); data["rebar_sizes"]=[]
        with self.assertRaises(ConversionError): NonlinearSectionBuilder(data).preflight_confinement()

    def test_integer_valued_float_bar_count_works_without_mutating_saved_model(self):
        data=column_data(); data["sections"][0]["reinforcement"]["num_bars_circ"]=8.
        protected=copy.deepcopy(data)
        plan=NonlinearSectionBuilder(data).plan_section("Oct")
        self.assertEqual(len(plan.bars),8); self.assertEqual(data,protected)

    def test_saved_octagon_planning_and_emission_do_not_import_gui_or_mesh_modules(self):
        import builtins
        real_import=builtins.__import__
        def reject_gui(name,*args,**kwargs):
            if name.startswith(("PyQt6","gmsh","app.section_designer")):
                raise AssertionError("Saved octagonal solver must not load "+name)
            return real_import(name,*args,**kwargs)
        with patch.object(builtins,"__import__",side_effect=reject_gui):
            builder=NonlinearSectionBuilder(column_data(),ops=RecordingOps())
            builder.build_section("Oct"); builder.build_slip_section("Oct")

    def test_real_opensees_domain_build_has_exact_gross_concrete_area_without_solve(self):
        import openseespy.opensees as ops
        ops.wipe(); self.addCleanup(ops.wipe)
        ops.model("basic","-ndm",3,"-ndf",6)
        ops.node(1,0.,0.,0.); ops.node(2,0.,0.,2.)
        ops.geomTransf("Linear",1,0.,1.,0.)
        builder=NonlinearSectionBuilder(column_data(),ops=ops)
        self.assertTrue(builder.add_element(1,1,2,1,"Oct"))
        plan=builder.plan_section("Oct")
        response=ops.eleResponse(1,"section",1,"fiberData2")
        self.assertEqual(len(response)%6,0)
        rows=[response[i:i+6] for i in range(0,len(response),6)]
        concrete_tags={builder._mat_cache[plan.concrete[role]["key"]] for role in ("cover","core")}
        concrete=[row for row in rows if int(row[3]) in concrete_tags]
        steel=[row for row in rows if int(row[3]) not in concrete_tags]
        self.assertAlmostEqual(sum(row[2] for row in concrete),octagon_properties(.5)["A"],places=14)
        self.assertEqual(len(steel),8)
        self.assertAlmostEqual(sum(row[2] for row in steel),8.*math.pi*.02**2/4.,places=14)
        np.testing.assert_allclose(np.hypot(*np.array(steel)[:,:2].T),.205)
        for cap in plan.cap_cells:
            y,z=builder._to_os(cap["y"],cap["z"])
            matches=[row for row in concrete if abs(row[0]-y)<1e-12 and abs(row[1]-z)<1e-12]
            self.assertEqual(len(matches),1)
            self.assertAlmostEqual(matches[0][2],cap["area"],places=14)

    def test_saved_cap_polygons_recover_true_cells_without_confusing_circular_rings(self):
        data=column_data(); builder=NonlinearSectionBuilder(data,ops=RecordingOps())
        builder.build_section("Oct"); plan=builder._built["Oct"]["plan"]
        cell=plan.cap_cells[0]; y,z=builder._to_os(cell["y"],cell["z"])
        row={"y":y,"z":z,"area":cell["area"],"material_tag":1,
             "polygon":[list(builder._to_os(*p)) for p in cell["polygon"]]}
        polygon=build_fiber_cells([row],["Cover concrete"])[0]
        self.assertIsNotNone(polygon)
        expected=np.array(cell["polygon"])[:,::-1]
        np.testing.assert_allclose(polygon,expected)
        conv=SimpleNamespace(_nl_builder=builder)
        recorder=OpenSeesHingeRecorder.__new__(OpenSeesHingeRecorder)
        recorder.converter=conv; recorder._reinforcement_snapshots={}; recorder.warnings=[]; recorder._warning_set=set()
        snapshot=recorder._reinforcement_snapshot("Oct")
        self.assertEqual(snapshot["outline"],[list(v) for v in octagon_vertices(.5)])
        self.assertEqual(len(snapshot["rebars"]),8)
        self.assertEqual(len(snapshot["ties"]["paths"]),1)

    def test_recorder_preserves_cap_polygon_on_first_fiber_response(self):
        data=column_data(); builder=NonlinearSectionBuilder(data,ops=RecordingOps())
        builder.build_section("Oct"); plan=builder._built["Oct"]["plan"]
        cell=plan.cap_cells[0]; y,z=builder._to_os(cell["y"],cell["z"])
        recorder=OpenSeesHingeRecorder.__new__(OpenSeesHingeRecorder)
        recorder.converter=SimpleNamespace(_nl_builder=builder)
        recorder.sections={"key":{"section_name":"Oct","fibers":[]}}
        recorder._fiber_response={}
        recorder.ops=SimpleNamespace(eleResponse=lambda *args:[y,z,cell["area"],1,-20e6,-.002])
        fibers,stresses,strains=recorder._fibers("key",1,1)
        self.assertEqual(fibers[0]["role"],"cover")
        self.assertEqual(fibers[0]["polygon"],[list(builder._to_os(*p)) for p in cell["polygon"]])
        self.assertEqual(stresses,[-20e6]); self.assertEqual(strains,[-.002])

    def test_runtime_source_closure_includes_octagon_and_existing_section_fem(self):
        from core.opensees_port.python_export import collect_runtime_source_files
        root=Path(__file__).resolve().parents[1]
        if not (root/"core/opensees_port/python_export_runner.py").is_file():
            self.skipTest("Staged overlay has only changed files; full export closure runs after application.")
        files={str(p.relative_to(root)).replace("\\","/") for p in collect_runtime_source_files(root)}
        self.assertIn("core/octagonal_geometry.py",files)
        self.assertIn("app/section_designer/section_worker.py",files)


class OctagonalImporterTests(unittest.TestCase):
    def importer(self,root):
        sys.path.insert(0,str(root))
        import build_peer_models_v2
        return build_peer_models_v2

    def fixture(self,folder):
        folder.mkdir()
        text="""Specimen Information
Name: Synthetic octagon
Type: Spiral
Comments:
Material Properties
Concrete Strength: 30 (MPa)
Transverse Steel: Yield Stress: 400 (MPa) Strength: 500 (MPa)
Longitudinal Steel: Yield Stress: 420 (MPa) Strength: 550 (MPa)
Geometry
Depth: 500 (mm) Cross-Section: Octagonal
Length: L-Inflection: 2000 (mm) L-Measured: 2000 (mm)
Test Configuration: Cantilever
Loading
Axial Load: 180 (kN)
P-D: Shear provided
Longitudinal Reinforcement
Diameter: 20 (mm)
Number of Bars: 8
Transverse Reinforcement
Diameter Spiral: 10 (mm)
Hoop Spacing, Sv: 100 (mm)
Cover to Center of Hoop Bar: 30 (mm)
Record Information
Source specimen URL: https://example.test/?id=900
"""
        (folder/"metadata.txt").write_text(text)
        (folder/"force_displacement.txt").write_text("Synthetic\n3\n-10 -20\n0 0\n10 20\n")

    def test_importer_maps_regular_octagon_preserves_required_inputs_and_assumptions(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); folder=root/"Synthetic"; self.fixture(folder)
            repository=Path(__file__).resolve().parents[1]
            importer=self.importer(repository/"validation/peer")
            with patch.object(importer,"PEER_ROOT",root):
                spec=importer.load_specimen(folder); model=importer.build_model(folder)
            self.assertEqual(spec["shape"],"octagonal"); self.assertEqual(spec["d"],.5)
            self.assertAlmostEqual(spec["cover"],.025)
            section=model["sections"][0]; self.assertEqual(section["type"],"octagonal")
            self.assertEqual(section["reinforcement"]["config"],"circular")
            self.assertEqual(section["reinforcement"]["num_bars_circ"],8)
            assumptions=" ".join(model["peer_validation"]["section_shape_assumptions"])
            self.assertIn("regularity assumed",assumptions); self.assertIn("flat-to-flat",assumptions)
            self.assertIn("flat-to-flat",model["reference_curves"][0]["configuration"])
            self.assertEqual(model["reference_curves"][0]["raw_x"],[-10.,0.,10.])

    def test_missing_no_cage_input_remains_rejected(self):
        for line in ("Cover to Center of Hoop Bar: 30 (mm)","Diameter Spiral: 10 (mm)",
                     "Hoop Spacing, Sv: 100 (mm)","Number of Bars: 8","Depth: 500 (mm)"):
            with self.subTest(line=line),tempfile.TemporaryDirectory() as directory:
                root=Path(directory); folder=root/"Synthetic"; self.fixture(folder)
                path=folder/"metadata.txt"; path.write_text(path.read_text().replace(line,""))
                importer=self.importer(Path(__file__).resolve().parents[1]/"validation/peer")
                with patch.object(importer,"PEER_ROOT",root),self.assertRaises(importer.MeasuredInputError):
                    importer.load_specimen(folder)


if __name__ == "__main__": unittest.main()
