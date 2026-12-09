"""Small CPU fixtures for the real one-click desktop and mesh export paths."""
from collections import Counter
from contextlib import redirect_stderr
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QFormLayout, QWidget

from human3d.empirical_desktop import EmpiricalWindow
from human3d.xp.backend import LocalPIFuHD
from human3d.xp.highpoly import HighPolyService, PRE_ISOVALUE_SAMPLER, PRE_RUNTIME_FIX_HASHES
from human3d.xp.highpoly_field import evaluate
from human3d.xp.pifuhd import timed
from human3d.xp.postxp_replace import boundary_edges, stitch_boundaries, solve_chart, layers
from human3d.xp.postxp_application import BLENDER_SHRINKWRAP, CUT_REPLACE
from human3d.xp.postxp_evidence import cached
from human3d.xp.postxp_artifacts import INDEPENDENT
from human3d.xp.highpoly_photo import project
from human3d.xp.postxp_trim import Vertices, clip_and_replace, split_triangle
from human3d.xp.postxp_views import AXES, View


def shell():
    side = 9
    axis = np.linspace(-.68, .68, side)
    x, y = np.meshgrid(axis, axis)
    xy = np.column_stack((x.ravel(), y.ravel()))
    layer = len(xy)
    xyz = np.concatenate((np.column_stack((xy, np.full(layer, .22))),
                          np.column_stack((xy, np.full(layer, -.22))))).astype(np.float32)
    faces = []
    for row in range(side - 1):
        for col in range(side - 1):
            a = row * side + col
            b, c, d = a + 1, a + side, a + side + 1
            faces += [(a, b, d), (a, d, c), (a + layer, d + layer, b + layer), (a + layer, c + layer, d + layer)]
    border = (list(range(side)) + list(range(2 * side - 1, side ** 2, side)) +
              list(range(side ** 2 - 2, side ** 2 - side - 1, -1)) + list(range(side ** 2 - 2 * side, 0, -side)))
    for a, b in zip(border, border[1:] + border[:1]):
        faces.extend(((b, a, a + layer), (b, a + layer, b + layer)))
    return xyz, np.asarray(faces, np.int32)


class Provider:
    label = "CPU fixture"

    def __init__(self):
        self.calls = 0

    def availability(self):
        return None

    def reconstruct(self, job, cancel, progress):
        self.calls += 1
        vertices, faces = shell()
        np.save(job / "native-vertices.npy", vertices)
        np.save(job / "native-faces.npy", faces)
        Image.new("L", (80, 80), 255).save(job / "subject-mask.png")
        return {"subject_isolation": {"crop_xyxy": [0, 0, 80, 80], "source_wh": [80, 80],
                                     "subject_xyxy": [0, 0, 80, 80], "mask_threshold": .5}}


def views(directory, source, photo, settings, pose_model, cancel, *, isolation=None, mask=None):
    world = np.full((33, 3), np.nan)
    world[[11, 12, 23, 24]] = [[-.44, .54, 0], [.44, .54, 0], [-.40, -.50, 0], [.40, -.50, 0]]
    if isolation is None:
        # A partial rear photo can establish the trunk without distal anchors.
        world *= [-1, 1, -1]
        isolation = {"crop_xyxy": [0, 0, 80, 80], "source_wh": [80, 80], "mask_threshold": .5}
        from io import BytesIO
        image = BytesIO()
        Image.new("L", (80, 80), 255).save(image, format="PNG")
        mask = image.getvalue()
    points = (world[:, :2] * AXES[:2] + 1) / 2
    return View(photo, source, isolation, mask, points, world * AXES)


def normals(directory, source, photo, isolation, mask, job, name, highpoly, cancel, progress):
    if name != "S1":
        raise RuntimeError("Optional predictor unavailable")
    array = np.broadcast_to(np.array([.32, .12, 1], np.float32), (32, 32, 3)).copy()
    array[..., 0] += np.linspace(-.3, .3, 32)
    path = directory / f"{photo.digest}-{name}.npz"
    np.savez(path, normals=array)
    return array, {"cache_asset": path.name}


class SuperMeshDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def complete(self, window, worker):
        # Actual Qt publication and Windows temporary-file scans can take
        # longer on loaded CI workers. On a timeout, stop the worker before
        # its project directory is torn down (no racing mmap/file handles).
        deadline = monotonic() + 30
        while getattr(window, worker) is not None and monotonic() < deadline:
            self.app.processEvents()
            sleep(.01)
        active=getattr(window,worker)
        if active is not None:
            active.cancel.set()
            active.wait()
            self.app.processEvents()
            self.fail("Desktop fixture timed out: "+window.status.text())

    def exercise(self, multi, *, cached=False):
        with TemporaryDirectory() as work:
            folder = Path(work)
            settings = QSettings(str(folder / "fixture.ini"), QSettings.Format.IniFormat)
            settings.setValue("highpoly/grid", 128)
            settings.setValue("postxp/options", json.dumps({"sources": ["S1"], "resolution": 32}))
            provider = Provider()
            window = EmpiricalWindow({}, "fixture", settings=settings, reopen=False, xp_backend=provider)
            self.addCleanup(window.close)
            window.attach(folder / "project", create=True)
            primary = folder / "target.png"
            Image.new("RGB", (80, 80), "#828282").save(primary)
            secondary = folder / "partial-rear.png"
            Image.new("RGB", (80, 80), "#848484").save(secondary)
            window.ingest([secondary, primary] if multi else [primary])
            if multi:
                window.photos.setCurrentRow(1)
            if cached:
                photos = window.service.session.store.load().photos
                service = replace(window.highpoly_service, settings=window.highpoly_configuration())
                raw = service.generate(photos.photos[0], Event(), lambda event: None, raw_only=True)
                crlf = dict(PRE_RUNTIME_FIX_HASHES, **PRE_ISOVALUE_SAMPLER)
                raw.metadata["raw_cache_key"] = service.raw_key(
                    raw.metadata["request"]["photos"]["photos"][0]["digest"],
                    None, {name: pair[1] for name, pair in crlf.items()})
                (raw.directory / "result.json").write_text(json.dumps(raw.metadata), encoding="utf-8")
            with (patch("human3d.xp.postxp_supermesh.view_evidence", side_effect=views),
                  patch("human3d.xp.postxp_supermesh.normal_evidence", side_effect=normals),
                  patch("human3d.empirical_desktop.QFileDialog.getOpenFileName", side_effect=AssertionError)):
                window.actions["Experimental postXP"].trigger()
                self.complete(window, "xp_worker")
            self.assertEqual(provider.calls, 1)
            self.assertIn("SuperMesh", window.active_result.metadata["stage"], window.status.text())
            result = window.active_result
            details = result.metadata["diagnostics"]
            self.assertEqual(result.metadata["request"]["photos"]["photos"][0]["name"], primary.name)
            self.assertTrue(details["regional_results"])
            self.assertEqual(details["architecture"], "C")
            self.assertFalse(details["native_depth_interval_connectivity"])
            self.assertFalse(details["postxp_settings"]["native_depth_interval_connectivity"])
            self.assertTrue(all(not entry["native_depth_interval_connectivity"]
                                for entry in details["replacement_sources"]))
            self.assertGreater(details["replacement_counts"]["target"], 0)
            if multi:
                self.assertGreater(details["replacement_counts"]["support"], 0)
                with np.load(result.file("postxp-face-provenance.npz")) as provenance:
                    source = provenance["replacement_source"]
                    secondary_groups = [i for i, entry in enumerate(details["replacement_sources"])
                                        if entry["source"] != details["target_frame"]]
                    self.assertFalse(np.any(np.isin(source, secondary_groups)
                                            & np.isin(provenance["native_observation"], (2, 4))))
            counts = Counter()
            faces = np.load(result.file("faces.npy"))
            for a, b, c in faces:
                counts.update(tuple(sorted(edge)) for edge in ((a, b), (b, c), (c, a)))
            self.assertLessEqual(max(counts.values()), 2)
            self.assertTrue(any(g["independent_faces"] > 0 for g in details["replacement_sources"]))
            self.assertEqual(window.artifact_stage.currentText(), "Final SuperMesh")
            attempts = list((folder / "project" / "postxp-artifacts").glob("*.json"))
            self.assertEqual(len(attempts), 1)
            catalog = json.loads(attempts[0].read_text())
            stages = {row["stage"] for row in catalog["artifacts"]}
            self.assertTrue({"Raw HighPoly reference", "Independent photographic surface",
                             "Registered surface", "Native geometry before trimming",
                             "Retained native geometry", "Removed native geometry",
                             "Regional replacement result", "Final SuperMesh"} <= stages)
            self.assertEqual(len({row["photo_digest"] for row in catalog["artifacts"]}), 2 if multi else 1)
            by_id = {r.id: r for r in window.highpoly_service.results()}
            independent = [by_id[row["result"]] for row in catalog["artifacts"]
                           if row["stage"] == "Independent photographic surface"]
            self.assertTrue(independent)
            self.assertTrue(all(r.metadata["diagnostics"]["native_depth_interval_connectivity"] is False
                                and r.metadata["diagnostics"]["chart_statistics"]["native_interval_rejections"] is None
                                for r in independent))
            self.assertEqual(len({r.metadata["diagnostics"]["source_photo_sha256"] for r in independent}),
                             2 if multi else 1)
            original = result.id
            raw_row = next(row for row in catalog["artifacts"] if row["stage"] == "Raw HighPoly reference")
            window.artifact_photo.setCurrentIndex(window.artifact_photo.findData(raw_row["photo_digest"]))
            window.artifact_region.setCurrentIndex(window.artifact_region.findData(raw_row["region"]))
            window.artifact_stage.setCurrentIndex(window.artifact_stage.findData(
                window.artifact_key(raw_row["stage"], raw_row["result"])))
            self.assertEqual(window.active_result.id, raw_row["result"])
            self.assertEqual(provider.calls, 1)
            window.refresh_results(original)
            self.assertEqual(window.active_result.id, original)
            region = next(i for i in range(window.results.count())
                          if (item := window.results.itemData(i)) is not None and item.id == details["regional_results"][0])
            window.results.setCurrentIndex(region)
            self.assertTrue(window.actions["Export 3D"].isEnabled())
            for stem, selected in (("region", window.active_result), ("body", result)):
                window.refresh_results(selected.id)
                destination = folder / f"{stem}.obj"
                with patch("human3d.empirical_desktop.QFileDialog.getSaveFileName",
                           return_value=(str(destination), "Wavefront OBJ")):
                    window.actions["Export 3D"].trigger()
                    self.complete(window, "export_worker")
                self.assertEqual(sum(row.startswith("f ") for row in destination.read_text().splitlines()),
                                 selected.metadata["diagnostics"]["triangles"])
            window.close()
            reopened = EmpiricalWindow({}, "fixture", settings=settings, reopen=False, xp_backend=provider)
            self.addCleanup(reopened.close)
            reopened.attach(folder / "project")
            reopened.refresh_results(original)
            self.assertEqual(reopened.artifact_stage.currentText(), "Final SuperMesh")
            self.assertEqual(reopened.active_result.id, original)
            self.assertEqual(provider.calls, 1)
            if not multi and not cached:
                from human3d.xp.backend import check_cancel

                mappings = []

                def interrupt(*args, artifact):
                    mappings.extend(array._mmap for array in args[:2] if isinstance(array, np.memmap))
                    def capture(stage, vertices, faces):
                        artifact(stage, vertices, faces)
                        if stage == "Retained native geometry":
                            args[-1].set()
                            check_cancel(args[-1])
                    return clip_and_replace(*args, artifact=capture)

                with (patch("human3d.xp.postxp_supermesh.view_evidence", side_effect=views),
                      patch("human3d.xp.postxp_supermesh.normal_evidence", side_effect=normals),
                      patch("human3d.xp.postxp_supermesh.clip_and_replace", side_effect=interrupt)):
                    reopened.actions["Experimental postXP"].trigger()
                    self.complete(reopened, "xp_worker")
                self.assertIn("cancelled", reopened.status.text())
                self.assertEqual(len(mappings), 2)
                self.assertTrue(all(mapping.closed for mapping in mappings))
                self.assertEqual(provider.calls, 1)
                partial = next(json.loads(path.read_text()) for path in
                               (folder / "project" / "postxp-artifacts").glob("*.json")
                               if path != attempts[0])
                partial_stages = {row["stage"] for row in partial["artifacts"]}
                self.assertIn("Independent photographic surface", partial_stages)
                self.assertIn("Retained native geometry", partial_stages)
                self.assertNotIn("Final SuperMesh", partial_stages)
                self.assertEqual(next(row["result"] for row in partial["artifacts"]
                                      if row["stage"] == "Raw HighPoly reference"), raw_row["result"])
            reopened.close()

    def test_connectivity_checkbox_and_cache_switch_reach_replacement(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            settings = QSettings(str(folder / "fixture.ini"), QSettings.Format.IniFormat)
            settings.setValue("highpoly/grid", 128)
            settings.setValue("postxp/options", json.dumps({"sources": ["S1"], "resolution": 32}))
            provider = Provider()
            window = EmpiricalWindow({}, "fixture", settings=settings, reopen=False, xp_backend=provider)
            self.addCleanup(window.close)
            window.attach(folder / "project", create=True)
            primary = folder / "target.png"
            Image.new("RGB", (80, 80)).save(primary)
            window.ingest([primary])
            self.assertFalse(window.postxp_configuration().native_depth_interval_connectivity)
            normal_builds = []

            def cached_normals(directory, source, photo, isolation, mask, job, name, highpoly, cancel, progress):
                def build():
                    normal_builds.append(photo.digest)
                    array, _ = normals(directory, source, photo, isolation, mask, job, name, highpoly, cancel, progress)
                    return {"normals": array}
                path, data = cached(directory, "fixture-normal", [photo.digest, name], ("normals",), build, cancel)
                return data["normals"], {"cache_asset": path.name}

            def toggle_policy(enabled):
                def dialog(parent, title, reader, build):
                    widget = QWidget()
                    form = QFormLayout(widget)
                    build(form)
                    check = widget.findChild(QCheckBox, "native_depth_interval_connectivity")
                    self.assertIsNotNone(check)
                    self.assertEqual(check.isChecked(), not enabled)
                    check.setChecked(enabled)
                    return reader()
                with patch("human3d.xp.postxp_controls.edit_dialog", side_effect=dialog):
                    window.configure_postxp()
                self.assertEqual(window.postxp_configuration().native_depth_interval_connectivity, enabled)
                settings.sync()

            def run():
                window.actions["Experimental postXP"].trigger()
                self.complete(window, "xp_worker")
                final = window.active_result.metadata["diagnostics"]
                self.assertTrue(final["replacement_sources"])
                target_chart = next(e for e in final["replacement_sources"] if e["region"] == "Target visible surface")
                result = next(r for r in window.highpoly_service.results() if r.id == target_chart["surface_artifact"])
                return final, result, target_chart

            try:
                with (patch("human3d.xp.postxp_supermesh.view_evidence", side_effect=views),
                      patch("human3d.xp.postxp_supermesh.normal_evidence", side_effect=cached_normals),
                      patch("human3d.xp.postxp_supermesh.layers", wraps=layers) as raster,
                      patch("human3d.xp.postxp_supermesh.solve_chart", wraps=solve_chart) as solve,
                      patch("human3d.xp.postxp_supermesh.clip_and_replace", wraps=clip_and_replace) as clip):
                    first, chart_b, info_b = run()
                    self.assertFalse(info_b["native_depth_interval_connectivity"])
                    self.assertEqual(info_b["chart_cache"], "miss")
                    # The exact corrected chart is what the downstream clipping call receives.
                    args = clip.call_args.args
                    np.testing.assert_array_equal(args[3], np.load(chart_b.file("vertices.npy")))
                    np.testing.assert_array_equal(args[4], args[3])
                    with np.load(folder / "project" / "postxp-cache" / info_b["evidence_cache"]) as data:
                        xy = np.rint(project(args[4], len(data["absolute"]))).astype(int)
                        keep = data["absolute"][xy[:, 1], xy[:, 0]][data["faces"]].all(axis=1)
                        np.testing.assert_array_equal(args[5], data["faces"][keep])
                    toggle_policy(True)
                    second, chart_a, info_a = run()
                    self.assertTrue(info_a["native_depth_interval_connectivity"])
                    self.assertEqual(info_a["chart_cache"], "miss")
                    self.assertIsNotNone(info_a["chart_statistics"]["native_interval_rejections"])
                    self.assertNotEqual(info_a["evidence_cache"], info_b["evidence_cache"])
                    toggle_policy(False)
                    third, chart_again, info_again = run()
                    self.assertEqual(info_again["chart_cache"], "hit")
                    self.assertEqual(info_again["evidence_cache"], info_b["evidence_cache"])
                    self.assertEqual(solve.call_count, 2)
                    self.assertEqual(raster.call_count, 1)
                    self.assertEqual(len(normal_builds), 1)
                    self.assertEqual(provider.calls, 1)
                    self.assertEqual(first["reference_result"], second["reference_result"])
                    self.assertEqual(first["reference_result"], third["reference_result"])
                    self.assertEqual(info_a["normal_prediction"]["cache_asset"],
                                     info_b["normal_prediction"]["cache_asset"])
                    for name in ("vertices.npy", "faces.npy"):
                        np.testing.assert_array_equal(np.load(chart_b.file(name)), np.load(chart_again.file(name)))
                    window.refresh_results(chart_again.id)
                    self.assertTrue(window.actions["Export 3D"].isEnabled())
                    self.assertIn(INDEPENDENT, [window.artifact_stage.itemText(i)
                                                for i in range(window.artifact_stage.count())])
            finally:
                window.close()

    def test_regional_connectivity_checkbox_preserves_inheritance(self):
        from human3d.xp.postxp import PostXPSettings
        from human3d.xp.postxp_controls import edit_postxp
        initial = PostXPSettings(native_depth_interval_connectivity=True,
                                 regional={"chest": {"resolution": 32}})

        def dialog(parent, title, reader, build):
            widget = QWidget()
            form = QFormLayout(widget)
            build(form)
            policy = widget.findChild(QCheckBox, "native_depth_interval_connectivity")
            region = widget.findChild(QComboBox, "postxp-region")
            self.assertEqual(policy.checkState(), Qt.CheckState.Checked)
            region.setCurrentText("chest")
            self.assertEqual(policy.checkState(), Qt.CheckState.PartiallyChecked)
            policy.setCheckState(Qt.CheckState.Unchecked)
            return reader()

        with patch("human3d.xp.postxp_controls.edit_dialog", side_effect=dialog):
            result = edit_postxp(None, initial)
        self.assertTrue(result.native_depth_interval_connectivity)
        self.assertFalse(result.for_region("chest").native_depth_interval_connectivity)
        self.assertTrue(result.for_region("neck").native_depth_interval_connectivity)

    def test_regional_settings_noop_does_not_freeze_inherited_values(self):
        from human3d.xp.postxp_application import PostXPConfiguration
        from human3d.xp.postxp_controls import edit_postxp
        initial = PostXPConfiguration(sources=("S1","S2"), weights=(400.,800.),
                                     regional={"chest":{"resolution":32}})
        def dialog(parent,title,reader,build):
            widget=QWidget()
            form=QFormLayout(widget)
            build(form)
            region=widget.findChild(QComboBox,"postxp-region")
            region.setCurrentText("chest")
            region.setCurrentText("Global defaults")
            return reader()
        with patch("human3d.xp.postxp_controls.edit_dialog",side_effect=dialog):
            result=edit_postxp(None,initial)
        self.assertEqual(result.regional,initial.regional)
        self.assertEqual(result.sources,initial.sources)
        self.assertEqual(result.weights,initial.weights)

    def test_application_method_switch_reuses_chart_and_preserves_native_connectivity(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            settings = QSettings(str(folder / "fixture.ini"), QSettings.Format.IniFormat)
            settings.setValue("highpoly/grid", 128)
            settings.setValue("postxp/options", json.dumps({"sources": ["S1"], "resolution": 32}))
            provider = Provider()
            window = EmpiricalWindow({}, "fixture", settings=settings, reopen=False, xp_backend=provider)
            self.addCleanup(window.close)
            window.attach(folder / "project", create=True)
            primary = folder / "target.png"
            Image.new("RGB", (80, 80)).save(primary)
            window.ingest([primary])
            self.assertEqual(window.postxp_configuration().surface_application_method, CUT_REPLACE)
            builds = []

            def cached_normals(directory, source, photo, isolation, mask, job, name, highpoly, cancel, progress):
                def build():
                    builds.append(photo.digest)
                    array, _ = normals(directory, source, photo, isolation, mask, job, name, highpoly, cancel, progress)
                    return {"normals": array}
                path, data = cached(directory, "fixture-normal", [photo.digest, name], ("normals",), build, cancel)
                return data["normals"], {"cache_asset": path.name}

            def dialog(parent, title, reader, build):
                widget = QWidget()
                form = QFormLayout(widget)
                build(form)
                selector = widget.findChild(QComboBox, "surface_application_method")
                self.assertEqual(selector.currentData(), CUT_REPLACE)
                selector.setCurrentIndex(selector.findData(BLENDER_SHRINKWRAP))
                return reader()

            def backend(executable, camera, raw, faces, points, triangles, candidates, cancel, root):
                # Test orchestration independently of optional executable.
                # Actual Blender projection is qualified by verify_shrinkwrap.py.
                visible = candidates & (raw[:, 2] > 0)
                core = visible & (np.abs(raw[:, 0]) < .4)
                return core, visible, np.full(int(core.sum()), .05), "fixture"

            try:
                with (patch("human3d.xp.postxp_supermesh.view_evidence", side_effect=views),
                      patch("human3d.xp.postxp_supermesh.normal_evidence", side_effect=cached_normals),
                      patch("human3d.xp.postxp_supermesh.solve_chart", wraps=solve_chart) as solve,
                      patch("human3d.xp.postxp_supermesh.layers", wraps=layers) as raster):
                    window.actions["Experimental postXP"].trigger()
                    self.complete(window, "xp_worker")
                    cut = window.active_result.metadata["diagnostics"]
                    self.assertEqual(cut["surface_application_method"], CUT_REPLACE)
                    with patch("human3d.xp.postxp_controls.edit_dialog", side_effect=dialog):
                        window.configure_postxp()
                    self.assertEqual(window.postxp_configuration().surface_application_method, BLENDER_SHRINKWRAP)
                    settings.sync()
                    with (patch("human3d.xp.postxp_supermesh.discover_blender", return_value=Path("fixture-blender")),
                          patch("human3d.xp.postxp_supermesh.run_blender", side_effect=backend) as apply,
                          patch("human3d.xp.postxp_supermesh.clip_and_replace", side_effect=AssertionError("cut in Blender mode"))):
                        window.actions["Experimental postXP"].trigger()
                        self.complete(window, "xp_worker")
                    self.assertEqual(apply.call_count, 1)
                    final = window.active_result
                    details = final.metadata["diagnostics"]
                    self.assertEqual(details["surface_application_method"], BLENDER_SHRINKWRAP)
                    self.assertTrue(details["native_connectivity_preserved"])
                    self.assertEqual(details["reference_result"], cut["reference_result"])
                    self.assertEqual(details["replacement_sources"][0]["evidence_cache"],
                                     cut["replacement_sources"][0]["evidence_cache"])
                    self.assertEqual(details["replacement_sources"][0]["chart_cache"], "hit")
                    self.assertEqual(solve.call_count, 1)
                    self.assertEqual(raster.call_count, 1)
                    self.assertEqual(len(builds), 1)
                    self.assertEqual(provider.calls, 1)
                    raw = next(r for r in window.highpoly_service.results() if r.id == details["reference_result"])
                    raw_vertices = np.load(raw.file("vertices.npy"))
                    vertices = np.load(final.file("vertices.npy"))
                    np.testing.assert_array_equal(np.load(final.file("faces.npy")), np.load(raw.file("faces.npy")))
                    self.assertEqual(vertices.shape, raw_vertices.shape)
                    with np.load(final.file("postxp-face-provenance.npz")) as provenance:
                        owners = provenance["vertex_source"]
                        self.assertTrue((owners >= 0).any())
                        np.testing.assert_array_equal(vertices[owners < 0], raw_vertices[owners < 0])
                        direct = provenance["direct_observation_owner"]
                        self.assertFalse((direct[raw_vertices[:, 2] < 0] >= 0).any())
                        self.assertTrue(np.all(provenance["transition_owner"][direct >= 0] < 0))
                        np.testing.assert_allclose(vertices - raw_vertices, provenance["applied_displacement"], atol=1e-7)
                    self.assertFalse(np.array_equal(vertices, raw_vertices))
                    self.assertTrue(window.actions["Export 3D"].isEnabled())
                    stages = {window.artifact_stage.itemText(i) for i in range(window.artifact_stage.count())}
                    self.assertTrue({"Native mesh before surface application", "Native mesh after surface application",
                                     "Selected native surface region", "Adapted native surface region",
                                     "Native surface after Shrinkwrap (before transitions)",
                                     "Selected native region after Shrinkwrap (before transitions)",
                                     "Native mesh after transition reconciliation",
                                     "Final SuperMesh"}.issubset(stages))
                    proposal = next(r for r in window.highpoly_service.results()
                                    if r.id == details["replacement_sources"][0]["projection_artifact"])
                    with np.load(proposal.file("native-vertex-proposal.npz")) as data:
                        self.assertTrue(len(data["native_vertex_ids"]) > 0)
                        self.assertTrue(np.isin(data["native_vertex_ids"], data["visible_vertex_ids"]).all())
                        self.assertTrue(np.isin(data["visible_vertex_ids"], data["candidate_vertex_ids"]).all())
                    destination = folder / "adapted.obj"
                    with patch("human3d.empirical_desktop.QFileDialog.getSaveFileName",
                               return_value=(str(destination), "Wavefront OBJ")):
                        window.actions["Export 3D"].trigger()
                        self.complete(window, "export_worker")
                    self.assertEqual(sum(row.startswith("f ") for row in destination.read_text().splitlines()),
                                     len(np.load(raw.file("faces.npy"))))
                    # The configuration is read from persisted QSettings, not a transient control.
                    window.close()
                    reopened = EmpiricalWindow({}, "fixture", settings=settings, reopen=False, xp_backend=provider)
                    try:
                        reopened.attach(folder / "project")
                        self.assertEqual(reopened.postxp_configuration().surface_application_method, BLENDER_SHRINKWRAP)
                        reopened.refresh_results(final.id)
                        self.assertEqual(reopened.artifact_stage.currentText(), "Final SuperMesh")
                    finally:
                        reopened.close()
            finally:
                window.close()

    def test_single_photo_replaces_native_geometry(self):
        self.exercise(False)

    def test_partial_support_registration_preserves_target_priority(self):
        self.exercise(True)

    def test_previous_windows_raw_cache_reaches_architecture_c(self):
        self.exercise(False, cached=True)

    def test_seam_stitches_local_arcs_without_bridging_negative_space(self):
        xy = np.array([[1.5, 2], [1.5, 2.4], [1.5, 3], [9.5, 2], [9.5, 3],
                       [5, 2], [5, 3], [2, 2], [3, 2], [2, 3], [3, 3],
                       [8, 2], [9, 2], [8, 3], [9, 3]])
        native = np.array([[2, 1], [1, 0], [3, 4], [5, 6]])
        chart = np.array([[7, 9, 10], [7, 10, 8], [11, 13, 14], [11, 14, 12]])
        patch = boundary_edges(chart)
        support = np.zeros((12, 12), dtype=bool)
        support[:, :4] = support[:, 8:] = True

        seam = stitch_boundaries(xy, native, patch, chart, support, Event())

        self.assertEqual(len(seam), 5)
        self.assertTrue(((xy[seam, 0] < 4).all(axis=1) | (xy[seam, 0] >= 8).all(axis=1)).all())
        edges = {tuple(edge) for face in seam for edge in zip(face, np.roll(face, -1))}
        for edge in ([2, 1], [1, 0], [3, 4], [7, 9], [14, 12]):
            self.assertIn(tuple(reversed(edge)), edges)
            self.assertNotIn(tuple(edge), edges)
        self.assertFalse(np.isin(seam, [5, 6]).any())

    def test_clip_preserves_outside_triangles_and_the_posterior_sheet(self):
        def positions(xy, z):
            uv = (np.array(xy) + .5) / 4 - 1
            return np.column_stack((uv[:, 0], -uv[:, 1], np.broadcast_to(z, len(uv))))

        front = positions([[1, 1.2], [5, 1.2], [1, 5.2], [5, 5.2]], .4)
        back = front.copy()
        back[:, 2] = -.4
        points = np.concatenate((front, back))
        faces = np.array([[0, 2, 3], [0, 3, 1], [4, 7, 6], [4, 5, 7]])
        chart = positions([[2, 2], [3, 2], [2, 3], [3, 3]], [.2, .6, .2, .6])
        chart_faces = np.array([[0, 2, 3], [0, 3, 1]])
        result = clip_and_replace(points, faces, points, chart, chart, chart_faces,
                                  np.ones(len(faces), bool), np.full((8, 8), .4),
                                  np.full((8, 8), -.4), Event())

        self.assertIsNotNone(result)
        np.testing.assert_array_equal(result.affected, [True, True, False, False])
        self.assertFalse(result.removed.any())
        self.assertEqual(result.unmatched, 0)
        self.assertGreater(result.transitions, 0)
        retained = result.faces[:len(result.owners)]
        np.testing.assert_array_equal(retained[result.owners >= 2], faces[2:])
        exterior = result.vertices[retained[result.owners < 2], :2]
        area = sum(abs(np.linalg.det(t[1:] - t[0])) / 2 for t in exterior)
        self.assertAlmostEqual(area, 15 / 16)
        np.testing.assert_array_equal(result.vertices[len(points):len(points) + len(chart)], chart)
        edges = boundary_edges(result.faces)
        exterior = result.vertices[edges, :2]
        bounds = [front[:, :2].min(axis=0), front[:, :2].max(axis=0)]
        self.assertTrue(np.logical_or.reduce([np.isclose(exterior, bound).all(axis=1)
                                              for bound in bounds]).any(axis=1).all())
        all_edges = np.concatenate((result.faces[:, [0, 1]], result.faces[:, [1, 2]], result.faces[:, [2, 0]]))
        _, incidence = np.unique(np.sort(all_edges, axis=1), axis=0, return_counts=True)
        self.assertEqual(incidence.max(), 2)

    def test_chart_boundary_subdivision_preserves_parent_area_and_winding(self):
        points = np.array([[0., 0., 0.], [1., 0., .1], [0., 1., .3]])
        vertices = Vertices(points, points[:, :2])
        for a, b, t in [(0, 1, .2), (0, 1, .7), (1, 2, .37), (2, 0, .5)]:
            vertices.along(a, b, t)
        faces = split_triangle([0, 1, 2], vertices)
        corners = np.asarray(vertices.xyz)[faces]
        areas = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        self.assertEqual(len(faces), 5)
        self.assertTrue((areas[:, 2] > 0).all())
        np.testing.assert_allclose(areas.sum(axis=0), np.cross(points[1], points[2]))

    def test_native_sampling_timing_forwards_configured_isovalue(self):
        def query(points):
            return np.where(points[0] < -0.5, 0.18, 0.22).astype(np.float32)

        field = np.zeros((8, 8, 8), dtype=np.float32)
        metrics = {}
        timed(metrics, "Reconstructing volume", evaluate, 8, field, query,
              256, 2, 0.05, 0.01, lambda stage: None, isovalue=0.2)
        direct = np.zeros_like(field)
        evaluate(8, direct, query, 256, 2, 0.05, 0.01, lambda stage: None, isovalue=0.2)
        np.testing.assert_array_equal(field, direct)
        self.assertIn("Reconstructing volume", metrics)

    def test_failed_raw_publication_closes_owned_mappings(self):
        opened = []

        def fail_publication(target, attempt, stage, mesh, *args):
            opened.extend(array._mmap for array in mesh)
            raise OSError("fixture: cannot publish Raw HighPoly")

        with TemporaryDirectory() as work:
            folder = Path(work)
            settings = QSettings(str(folder / "fixture.ini"), QSettings.Format.IniFormat)
            window = EmpiricalWindow({}, "fixture", settings=settings, reopen=False, xp_backend=Provider())
            self.addCleanup(window.close)
            window.attach(folder / "project", create=True)
            primary = folder / "target.png"
            Image.new("RGB", (80, 80)).save(primary)
            window.ingest([primary])
            target = window.service.session.store.load().photos.photos[0]
            with patch.object(HighPolyService, "publish", side_effect=fail_publication):
                with self.assertRaisesRegex(OSError, "fixture: cannot publish"):
                    window.highpoly_service.generate(target, Event(), lambda event: None, raw_only=True)
            self.assertEqual(len(opened), 2)
            self.assertTrue(all(mapping.closed for mapping in opened))
            self.assertEqual(list(window.highpoly_service.results_directory.glob(".attempt-*")), [])
            window.close()

    def test_raw_subprocess_traceback_is_written_to_desktop_debug_log(self):
        class FailingWorker(LocalPIFuHD):
            @property
            def python(self):
                return Path(sys.executable)

            def availability(self):
                return None

            def reconstruct(self, job, cancel, progress):
                (job / "highpoly.json").write_text("{broken", encoding="utf-8")
                return super().reconstruct(job, cancel, progress)

        with TemporaryDirectory() as work:
            folder = Path(work)
            settings = QSettings(str(folder / "fixture.ini"), QSettings.Format.IniFormat)
            window = EmpiricalWindow({}, "fixture", settings=settings, reopen=False,
                                     xp_backend=FailingWorker(folder), runtime_root=folder)
            self.addCleanup(window.close)
            window.attach(folder / "project", create=True)
            primary = folder / "target.png"
            Image.new("RGB", (80, 80)).save(primary)
            window.ingest([primary])
            with (patch("human3d.xp.backend.ASSETS", {}),
                  patch("human3d.xp.postxp_supermesh.view_evidence") as view_evidence,
                  redirect_stderr(StringIO()) as stderr):
                window.actions["Experimental postXP"].trigger()
                self.complete(window, "xp_worker")
            view_evidence.assert_not_called()
            self.assertIn("JSONDecodeError", window.status.text())
            log = (folder / "local-data" / "experimental-debug.log").read_text(encoding="utf-8")
            for marker in ("target.png", "pifuhd.py", "JSONDecodeError", "postxp_supermesh.py", "backend.py"):
                self.assertIn(marker, log)
                self.assertIn(marker, stderr.getvalue())
            self.assertGreaterEqual(log.count("Traceback (most recent call last):"), 2)
            window.close()

    def test_age_desktop_method_and_persisted_scaffold(self):
        from human3d.xp.postxp_application import ANATOMICAL_GUIDANCE
        with TemporaryDirectory() as work:
            folder=Path(work)
            settings=QSettings(str(folder/"fixture.ini"),QSettings.Format.IniFormat)
            settings.setValue("highpoly/grid",128)
            settings.setValue("postxp/options",json.dumps({"sources":["S1"],"resolution":32}))
            provider=Provider()
            window=EmpiricalWindow({},"fixture",settings=settings,reopen=False,xp_backend=provider)
            self.addCleanup(window.close)
            window.attach(folder/"project",create=True)
            primary=folder/"target.png"
            Image.new("RGB",(80,80),"#828282").save(primary)
            window.ingest([primary])
            def dialog(parent,title,reader,build):
                widget=QWidget()
                form=QFormLayout(widget)
                build(form)
                selector=widget.findChild(QComboBox,"surface_application_method")
                selector.setCurrentIndex(selector.findData(ANATOMICAL_GUIDANCE))
                return reader()
            try:
                with patch("human3d.xp.postxp_controls.edit_dialog",side_effect=dialog):
                    window.configure_postxp()
                self.assertEqual(window.postxp_configuration().surface_application_method,ANATOMICAL_GUIDANCE)
                with (patch("human3d.xp.postxp_supermesh.view_evidence",side_effect=views),
                      patch("human3d.xp.postxp_supermesh.normal_evidence",side_effect=normals),
                      patch("human3d.xp.postxp_supermesh.clip_and_replace",side_effect=AssertionError("Cut used in AGE")),
                      patch("human3d.xp.postxp_supermesh.run_blender",side_effect=AssertionError("Blender used in AGE"))):
                    window.actions["Experimental postXP"].trigger()
                    self.complete(window,"xp_worker")
                result=window.active_result
                details=result.metadata["diagnostics"]
                self.assertEqual(details["surface_application_method"],ANATOMICAL_GUIDANCE)
                self.assertTrue(details["age_statistics"]["adaptive_profiles"])
                self.assertGreater(details["age_statistics"]["observed_vertices"],0)
                self.assertTrue(window.actions["Export 3D"].isEnabled())
                lookup={r.id:r for r in window.highpoly_service.results()}
                raw=lookup[details["reference_result"]]
                np.testing.assert_array_equal(np.load(result.file("faces.npy")),np.load(raw.file("faces.npy")))
                self.assertFalse(np.array_equal(np.load(result.file("vertices.npy")),np.load(raw.file("vertices.npy"))))
                stages={window.artifact_stage.itemText(i) for i in range(window.artifact_stage.count())}
                self.assertTrue({"AGE initial anatomical scaffold","AGE adapted anatomical scaffold",
                                 "AGE volumetric field surface","Final SuperMesh"}.issubset(stages))
                for label in ("AGE initial anatomical scaffold","AGE adapted anatomical scaffold","AGE volumetric field surface"):
                    window.artifact_stage.setCurrentText(label)
                    self.app.processEvents()
                    self.assertEqual(window.active_result.metadata["diagnostics"]["processing_stage"],label)
                self.assertEqual(provider.calls,1)
            finally:
                window.close()

    def test_unavailable_selected_predictor_never_invokes_native_normals(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            settings = QSettings(str(folder / "fixture.ini"), QSettings.Format.IniFormat)
            settings.setValue("highpoly/grid", 128)
            settings.setValue("postxp/options", json.dumps({"sources": ["S3"], "resolution": 32}))
            window = EmpiricalWindow({}, "fixture", settings=settings, reopen=False, xp_backend=Provider())
            self.addCleanup(window.close)
            window.attach(folder / "project", create=True)
            primary = folder / "target.png"
            Image.new("RGB", (80, 80), "#828282").save(primary)
            window.ingest([primary])
            with (patch("human3d.xp.postxp_supermesh.view_evidence", side_effect=views),
                  patch("human3d.xp.postxp_supermesh.normal_evidence", side_effect=normals) as prediction):
                window.actions["Experimental postXP"].trigger()
                self.complete(window, "xp_worker")
            self.assertEqual([call.args[6] for call in prediction.call_args_list], ["S3"])
            result = window.active_result.metadata
            self.assertIn("reference only", result["stage"])
            self.assertEqual(result["diagnostics"]["requested_normal_sources"], ["S3"])
            self.assertFalse(result["diagnostics"]["regional_results"])
            window.close()
