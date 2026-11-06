"""Native Tet10 exterior geometry and ordinary canvas integration checks."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np
from numpy.testing import assert_allclose

from app.graphic.solid_render import (build_solid_surface, SolidModelDisplayMixin,
                                      solid_support_scale_limit)


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "validation" / "solid_nonlinear" / "rc_tension_patch.mf"


def native_model():
    data=json.loads(EXAMPLE.read_text(encoding="utf-8"))
    return SimpleNamespace(
        nodes={n["id"]: SimpleNamespace(id=n["id"],x=n["x"],y=n["y"],z=n["z"])
               for n in data["nodes"]},solid_elements=data["solid_elements"])


class SolidCanvasGeometryTests(unittest.TestCase):
    def test_cube_exterior_removes_shared_faces_and_preserves_midsides(self):
        geometry=build_solid_surface(native_model())
        self.assertEqual(geometry.faces.shape,(48,3))
        self.assertEqual(geometry.vertices.shape,(26,3))
        self.assertEqual(geometry.edges.shape,(36,2))
        # Every retained vertex lies on a cube boundary; the internal diagonal
        # midpoint must not appear in the surface mesh.
        self.assertTrue(np.all(np.any(np.isclose(geometry.vertices,0.)|
                                     np.isclose(geometry.vertices,.2),axis=1)))
        triangles=geometry.vertices[geometry.faces].astype(float)
        normals=np.cross(triangles[:,1]-triangles[:,0],triangles[:,2]-triangles[:,0])
        self.assertAlmostEqual(np.linalg.norm(normals,axis=1).sum()/2,.24,places=8)
        self.assertTrue(np.all(np.einsum("ij,ij->i",normals,
                            triangles.mean(axis=1)-np.array((.1,.1,.1)))>0))
        self.assertEqual(len(geometry.triangle_element_ids),48)

    def test_single_tet10_uses_all_ten_nodes(self):
        model=native_model(); model.solid_elements=model.solid_elements[:1]
        geometry=build_solid_surface(model)
        self.assertEqual(geometry.faces.shape,(16,3))
        self.assertEqual(len(geometry.node_ids),10)
        ids=model.solid_elements[0]["node_ids"]
        self.assertEqual(set(geometry.node_ids),set(ids))
        midpoint=model.nodes[ids[4]]
        midpoint.z+=.007
        changed=build_solid_surface(model)
        index=changed.node_ids.index(ids[4])
        self.assertAlmostEqual(changed.vertices[index,2],midpoint.z,places=7)

    def test_plane_visibility_and_ghost_faces(self):
        model=native_model()
        visible=build_solid_surface(model,visibility=lambda n: 2 if n.z==0 else 0)
        self.assertEqual(len(visible.faces),8)
        assert_allclose(visible.vertices[:,2],0.)
        ghost=build_solid_surface(model,visibility=lambda n: 2 if n.z==0 else 1)
        self.assertEqual(np.count_nonzero(ghost.face_states==2),8)
        self.assertEqual(np.count_nonzero(ghost.face_states==1),40)

    def test_deflected_vertices_use_their_actual_node_ids(self):
        model=native_model(); base=build_solid_surface(model)
        displacements={str(nid): [.01*n.x,.02*n.y,.03*n.z,0.,0.,0.]
                       for nid,n in model.nodes.items()}
        deformed=build_solid_surface(model,displacements=displacements,scale=3.)
        self.assertEqual(base.node_ids,deformed.node_ids)
        assert_allclose(deformed.vertices,base.vertices*np.array((1.03,1.06,1.09)),atol=2e-8)

    def test_no_solids_has_empty_geometry(self):
        geometry=build_solid_surface(SimpleNamespace(nodes={},solid_elements=[]))
        self.assertEqual(geometry.vertices.shape,(0,3))
        self.assertEqual(geometry.faces.shape,(0,3))
        self.assertEqual(geometry.edges.shape,(0,2))

    def test_invalid_connectivity_is_not_silently_hidden(self):
        model=native_model(); model.solid_elements=[dict(model.solid_elements[0])]
        model.solid_elements[0]["node_ids"]=[999]+model.solid_elements[0]["node_ids"][1:]
        with self.assertRaisesRegex(ValueError,"missing node"):
            build_solid_surface(model)

    def test_native_support_cap_scales_with_mesh_extent(self):
        model=native_model(); initial=solid_support_scale_limit(model)
        self.assertAlmostEqual(initial,.2*.08/24,places=14)
        for node in model.nodes.values():
            node.x*=100; node.y*=100; node.z*=100
        self.assertAlmostEqual(solid_support_scale_limit(model)/initial,100,places=12)
        self.assertEqual(solid_support_scale_limit(SimpleNamespace(solid_elements=[])),float("inf"))

    def test_actual_native_support_glyph_stays_small_relative_to_cube(self):
        from app.graphic._vbo_supports import build_boundary_visuals
        model=native_model(); scale=solid_support_scale_limit(model)
        # The partial translation restraint produces the orange custom glyph
        # that previously covered almost the entire RC cube.
        node=SimpleNamespace(x=0.,y=0.,z=0.,restraints=[False,True,True,False,False,False])
        mesh,_=build_boundary_visuals({1:node},scale=scale)
        vertices=mesh.opts["meshdata"].vertexes()
        self.assertLessEqual(float(np.linalg.norm(vertices,axis=1).max()),.2*.08)

    def test_native_cap_preserves_small_screen_scale_and_frame_defaults(self):
        class Canvas(SolidModelDisplayMixin):
            def _screen_scale(self): return self.screen
        canvas=Canvas(); canvas.screen=1.
        model=native_model()
        self.assertEqual(canvas._solid_support_scale(model),solid_support_scale_limit(model))
        canvas.screen=1e-5
        self.assertEqual(canvas._solid_support_scale(model),1e-5)
        canvas.screen=.02
        self.assertEqual(canvas._solid_support_scale(SimpleNamespace(solid_elements=[])),.02)


class SolidCanvasIntegrationTests(unittest.TestCase):
    def test_existing_scene_item_pass_draws_and_replaces_solids(self):
        # Real pyqtgraph mesh/line objects are created; no graphics context or
        # frame/shell VBO is needed to verify their submitted geometry.
        import pyqtgraph.opengl as gl
        class Canvas(SolidModelDisplayMixin):
            def __init__(self):
                self.items=[]; self.display_config={}; self.view_deflected=False
            def addItem(self,item): self.items.append(item)
            def removeItem(self,item): self.items.remove(item)
        canvas=Canvas(); model=native_model()
        canvas._draw_solids(model)
        self.assertEqual(len(canvas._solid_items),2)
        self.assertIsInstance(canvas._solid_items[0],gl.GLMeshItem)
        self.assertIsInstance(canvas._solid_items[1],gl.GLLinePlotItem)
        self.assertEqual(canvas._solid_surface_geometry.faces.shape,(48,3))
        previous=tuple(canvas.items)
        canvas._draw_solids(model)
        self.assertEqual(len(canvas.items),2)
        self.assertTrue(all(item not in canvas.items for item in previous))
        model.solid_elements=[]
        canvas._draw_solids(model)
        self.assertEqual(canvas.items,[])

    def test_actual_canvas_draw_model_shows_native_solids_in_both_modes(self):
        source=r'''
import sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/"app"))
from PyQt6.QtWidgets import QApplication
from app.canvas import MCanvas3D
from core.model import StructuralModel
from unittest.mock import patch
from app.canvas import build_boundary_visuals
application=QApplication([])
model=StructuralModel()
model.load_from_file(str(Path.cwd()/"validation"/"solid_nonlinear"/"rc_tension_patch.mf"))
canvas=MCanvas3D()
for extruded in (False,True):
    canvas.view_extruded=extruded
    canvas.draw_model(model)
    assert canvas._solid_surface_geometry.faces.shape==(48,3)
    assert len(canvas._solid_items)==2
    assert all(item in canvas.items for item in canvas._solid_items)
# An unfitted camera must not produce support meshes larger than the cube.
canvas.opts["distance"]=100.
canvas._last_support_rebuild_scale=None
with patch("app.canvas.build_boundary_visuals",wraps=build_boundary_visuals) as builder:
    canvas.draw_model(model)
    assert builder.call_args.kwargs["scale"] <= .2*.08/24
    canvas._rebuild_support_items()
    assert builder.call_args.kwargs["scale"] <= .2*.08/24
# Ordinary models keep exactly the existing screen-scale boundary API.
frame=StructuralModel()
node=frame.add_node(0.,0.,0.)
node.restraints=[True]*6
with patch("app.canvas.build_boundary_visuals",wraps=build_boundary_visuals) as builder:
    canvas.draw_model(frame)
    assert builder.call_args.kwargs["scale"] == canvas._screen_scale()
canvas.close()
'''
        with tempfile.TemporaryDirectory() as directory:
            environment=os.environ.copy()
            environment.update({"QT_QPA_PLATFORM":"offscreen",
                "LOCALAPPDATA":directory,"MPLCONFIGDIR":directory})
            completed=subprocess.run([sys.executable,"-B","-c",source],cwd=ROOT,
                env=environment,capture_output=True,text=True,timeout=90)
        self.assertEqual(completed.returncode,0,completed.stdout+completed.stderr)


if __name__ == "__main__":
    unittest.main()
