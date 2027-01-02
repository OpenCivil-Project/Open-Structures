"""Exercise the real Windows Qt/OpenGL canvas without showing a window or running a history."""
import copy
import json
import math
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QImage, QVector3D, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from validation.peerV3.runtime import ROOT, digest


def verify(output, source, build, ops):
    sys.path.insert(0, str(ROOT / "app"))
    from app.canvas import MCanvas3D
    from app.graphic.opensees_section_overlay import OVERLAY_COLORS, frame_overlay_geometry
    from core.model import StructuralModel
    from core.opensees_port.os_integration import MechanismError

    original_hash = digest(source)
    original = json.loads(source.read_text(encoding="utf-8-sig"))
    report = {"model": str(source.relative_to(ROOT)), "sha256": original_hash, "analysis_increments": 0,
              "physical_PEER_rig": "Double Ended", "cantilever_settings": "diagnostic copies only"}
    application = QApplication.instance() or QApplication([])
    canvas = MCanvas3D()
    canvas.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    canvas.view_extruded = canvas.show_loads = False
    canvas.show_opensees_sections = True
    canvas.opensees_section_case = "Cyclic"
    canvas.opts.update(center=QVector3D(.7, .5, .8), distance=3.2, azimuth=-56, elevation=20)
    canvas.resize(960, 640)
    canvas.show()
    application.processEvents()
    assert canvas.isValid(), "This check needs the Windows Qt platform and a valid OpenGL context."

    def render(file=None):
        application.processEvents()
        image = canvas.grabFramebuffer()
        assert not image.isNull()
        if file:
            assert image.save(str(output / file))
        return image

    def pixel_array(image):
        rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
        raw = rgba.constBits().asstring(rgba.sizeInBytes())
        return np.frombuffer(raw, np.uint8).reshape(rgba.height(), rgba.bytesPerLine()//4, 4)[:, :rgba.width()]

    def wheel(pos, *, angle=0, pixels=0):
        event = QWheelEvent(QPointF(pos), QPointF(canvas.mapToGlobal(pos)), QPoint(0, pixels), QPoint(0, angle),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        return QApplication.sendEvent(canvas, event)

    def inspect(model, directory):
        path = directory / "copy.mf"
        path.write_text(json.dumps(model), encoding="utf8")
        live = StructuralModel()
        live.load_from_file(str(path))
        canvas.draw_model(live, [])
        render()
        return canvas._opensees_overlay_plan["frames"][0]

    def cantilever(reverse=False, lp=0.):
        model = copy.deepcopy(original)
        for case in model["load_cases"]:
            case["opensees"].update(integration="CantileverRadau", hinge_end="Supported",
                                    hinge_interior_points=5, hinge_length=lp)
        if reverse:
            model["elements"][0].update(n1_id=2, n2_id=1)
        return model

    def assert_wrapped(legend):
        block = legend.doc.begin()
        while block.isValid():
            layout = block.layout()
            for i in range(layout.lineCount()):
                assert layout.lineAt(i).naturalTextWidth() <= legend.body.width()+1
            block = block.next()

    try:
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            rejected = inspect(original, folder)
            issue = rejected["integration_error"]
            try:
                build(original)
            except MechanismError as exc:
                assert exc.record["element_emitted"] is False and exc.record["reason"] == issue["reason"]
            else:
                raise AssertionError("The invalid two-end request emitted an element")
            finally:
                ops.wipe()
            assert not rejected["hinge_regions"] and not rejected["stations"]
            assert "Section mesh only" in [label["text"] for label in canvas._opensees_overlay_labels]
            assert math.isclose(issue["hinge_region_total_m"], 2.69248)
            assert math.isclose(issue["segment_length_m"], 1.6)
            render("tanaka18_overlap.png")
            leg = canvas._section_warning_legend
            full = leg.doc.toPlainText()
            assert full.count(issue["reason"]) == 1 and "midspan section for inspection" in full
            assert leg.doc.size().height() <= leg.body.height()
            assert_wrapped(leg)
            report["invalid_two_end"] = {**issue, "rendered_reason_occurrences": 1, "stations_drawn": 0}

            canvas.resize(276, 190)
            upper = render("legend_narrow_top.png")
            assert canvas.rect().contains(leg.panel) and leg.bar.isVisible() and leg.bar.maximum() > 0
            assert leg.bar.value() == 0
            assert_wrapped(leg)
            with patch.object(canvas.camera, "zoom") as zoom:
                wheel(leg.body.center(), angle=-120)
                assert 0 < leg.bar.value() <= leg.bar.maximum()
                wheel(leg.body.center(), pixels=-10000)
                assert leg.bar.value() == leg.bar.maximum() and not zoom.called
                previous = leg.bar.value()
                wheel(QPoint(1, 1), angle=120)
                assert zoom.call_count == 1 and leg.bar.value() == previous
            lower = render("legend_narrow_bottom.png")
            assert leg.doc.documentLayout().blockBoundingRect(leg.doc.lastBlock()).bottom()-leg.bar.value() <= leg.body.height()+1
            assert not np.array_equal(pixel_array(upper), pixel_array(lower))
            QTest.keyClick(leg.bar, Qt.Key.Key_Home)
            assert leg.bar.value() == 0
            QTest.keyClick(leg.bar, Qt.Key.Key_End)
            assert leg.bar.value() == leg.bar.maximum()
            report["narrow_276x190"] = {"panel": list(leg.panel.getRect()), "visible_body_height": leg.body.height(),
                "scroll_range": [0, leg.bar.maximum()], "last_line_reachable": True,
                "wheel_over_legend_zooms": False, "wheel_outside_zooms": True, "keyboard_home_end": True}
            old_plan = canvas._opensees_overlay_plan
            literal = "Record <A> & " + "long_identifier_"*14
            canvas._opensees_overlay_plan = dict(old_plan, messages=[*old_plan["messages"], literal, literal, "Last warning."])
            render()
            assert leg.bar.value() == 0 and leg.doc.toPlainText().count(literal) == 1
            assert "Last warning." in leg.doc.toPlainText()
            assert_wrapped(leg)
            canvas.show_opensees_sections = False
            canvas._rebuild_opensees_section_overlay()
            assert leg.bar.isHidden() and leg.panel.isEmpty() and leg.plan is None and leg.doc is None
            canvas.show_opensees_sections = True
            canvas.resize(960, 640)

            report["supported_end"] = {}
            for end, reverse, lp in (("I", False, 0.), ("J", True, 0.), ("I_explicit", False, .1)):
                model = cantilever(reverse, lp)
                frame = inspect(model, folder)
                try:
                    emitted, = build(model)
                finally:
                    ops.wipe()
                length = lp or .33656
                region, = frame["hinge_regions"]
                assert region["member_end"] == emitted["supported_end"] == end[0]
                assert region["length_source"] == ("explicit" if lp else "estimated")
                assert math.isclose(region["length"], length) and math.isclose(region["interior_length"], 1.6-4*length)
                np.testing.assert_allclose(region["root"], [0, 0, 0], atol=1e-12)
                np.testing.assert_allclose(region["quadrature_boundary"], [0, 0, 4*length], atol=1e-12)
                samples = frame["stations"]
                np.testing.assert_allclose([s["distance"] for s in samples], emitted["stations_m"], rtol=0, atol=1e-12)
                np.testing.assert_allclose([s["weight"] for s in samples], emitted["weights_m"], rtol=0, atol=1e-12)
                layers, labels = frame_overlay_geometry(frame)
                points, = [v for v in layers if v["kind"] == "points"]
                root_mask = np.all(np.isclose(points["color"], OVERLAY_COLORS["radau"]), axis=1)
                np.testing.assert_allclose(sorted(points["positions"][root_mask, 2]), [0, 8*length/3], atol=1e-12)
                assert sum(root_mask) == 2 and sum(~root_mask) == 5
                assert np.all(points["positions"][~root_mask, 2] > 4*length)
                assert np.allclose(points["color"][~root_mask], OVERLAY_COLORS["stations"])
                wires, = [v for v in layers if v["kind"] == "lines" and v.get("role") != "mesh"]
                bracket = wires["positions"][np.all(np.isclose(wires["color"], OVERLAY_COLORS["regions"]), axis=1), 2]
                np.testing.assert_allclose([min(bracket), max(bracket)], [0, 4*length], atol=1e-12)
                assert any(v["text"] == "4 Lp span" for v in labels)
                image = render(f"tanaka18_cantilever_{end}.png")
                text = leg.doc.toPlainText()
                assert f"Support {end[0]} (node 1)" in text and "2 end Radau + 5 interior Gauss" in text
                assert not leg.messages and leg.doc.size().height() <= leg.body.height() and leg.bar.isHidden()
                if end == "I":
                    with patch.object(canvas.camera, "zoom") as zoom:
                        wheel(leg.body.center(), angle=-120)
                        zoom.assert_not_called()
                color_pixels = {}
                rgb = pixel_array(image)[:, :round(leg.panel.x()*canvas.devicePixelRatioF()), :3].astype(float)
                for name in ("radau", "stations", "regions"):
                    target = 255*np.array(OVERLAY_COLORS[name][:3])
                    color_pixels[name] = int(np.sum(np.max(np.abs(rgb-target), axis=2) < 45))
                    assert color_pixels[name] > 10, (name, color_pixels)
                report["supported_end"][end] = {k: emitted[k] for k in ("supported_end", "physical_support_node",
                    "stations_m", "weights_m", "hinge_lengths_m")}
                report["supported_end"][end].update(radau_span_m=4*length, gauss_span_m=region["interior_length"],
                    rendered_color_pixels=color_pixels)

            # Load-induced segments must show the single footprint only at the physical support.
            split = cantilever(lp=.1)
            split["loads"].append(dict(type="member_point", dist=.6, is_rel=True, element_id=1, pattern="Axial",
                                       force=1., coord="Global", dir="X", l_type="Force"))
            for reverse in (False, True):
                if reverse:
                    split["elements"][0].update(n1_id=2, n2_id=1)
                frame = inspect(split, folder)
                try:
                    segments = build(split)
                finally:
                    ops.wipe()
                assert len(segments) == 2 and len(frame["hinge_regions"]) == 1
                for i, receipt in enumerate(segments):
                    points = [p for p in frame["stations"] if p["segment_index"] == i]
                    start = frame["segments"][i]["origin"]
                    local = [(np.array(p["origin"])-start) @ frame["axes"][0] for p in points]
                    np.testing.assert_allclose(local, receipt["stations_m"], atol=1e-12, rtol=0)
                    assert sum(s["family"] == "Radau" for s in points) == (2 if receipt["emitted_rule"] == "CantileverRadau" else 0)
            report["split_at_either_orientation"] = "one root bracket; every segment matches engine"
            assert digest(source) == original_hash
            report["platform"] = application.platformName()
            return report
    finally:
        canvas.close()
        sys.path.remove(str(ROOT / "app"))
