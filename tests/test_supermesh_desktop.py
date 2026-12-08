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
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from human3d.empirical_desktop import EmpiricalWindow
from human3d.xp.backend import LocalPIFuHD
from human3d.xp.highpoly import HighPolyService, PRE_ISOVALUE_SAMPLER, PRE_RUNTIME_FIX_HASHES
from human3d.xp.highpoly_field import evaluate
from human3d.xp.pifuhd import timed
from human3d.xp.postxp_mu import ACTION as POSTXP_MU
from human3d.xp.postxp_supermesh import PostXPService
from human3d.xp.postxp_replace import boundary_edges, stitch_boundaries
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


def neutral_fixture(_):
    from human3d.alignment import TORSO

    vertices = [[x, y, z] for z in (.22, -.22) for x, y in
                ((-.66, -.66), (.66, -.66), (.66, .66), (-.66, .66))]
    quads = [[0, 1, 2, 3], [4, 7, 6, 5], [1, 5, 6, 2],
             [4, 0, 3, 7], [3, 2, 6, 7], [4, 5, 1, 0]]
    markers = dict(zip(TORSO.values(), [[-.44, .54, 0], [.44, .54, 0],
                                      [-.4, -.50, 0], [.4, -.50, 0]]))
    return {"mesh": {"vertices": vertices, "faces": [
        {"group": "body", "corners": [(idx, 0) for idx in row]} for row in quads]},
        "rig": {"skin": [{} for _ in vertices], "joints": markers,
                "bones": {name: {"parent": None, "head": name, "tail": name} for name in markers}}}


class SuperMeshDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def complete(self, window, worker):
        deadline = monotonic() + 10
        while getattr(window, worker) is not None and monotonic() < deadline:
            self.app.processEvents()
            sleep(.01)
        self.assertIsNone(getattr(window, worker), window.status.text())

    def start_architecture_c(self, window):
        highpoly = replace(window.highpoly_service, settings=window.highpoly_configuration())
        window.start_xp_worker(PostXPService(highpoly, window.postxp_configuration()))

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
                self.start_architecture_c(window)
                self.complete(window, "xp_worker")
            self.assertEqual(provider.calls, 1)
            self.assertIn("SuperMesh", window.active_result.metadata["stage"], window.status.text())
            result = window.active_result
            details = result.metadata["diagnostics"]
            self.assertEqual(result.metadata["request"]["photos"]["photos"][0]["name"], primary.name)
            self.assertTrue(details["regional_results"])
            self.assertEqual(details["architecture"], "C")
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

    def test_postxp_mu_desktop_transfers_a_target_and_complementary_chart(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            settings = QSettings(str(folder / "fixture.ini"), QSettings.Format.IniFormat)
            settings.setValue("highpoly/grid", 128)
            settings.setValue("postxp/options", json.dumps({"sources": ["S1"], "resolution": 32}))
            provider = Provider()
            window = EmpiricalWindow({}, "fixture", settings=settings, reopen=False, xp_backend=provider)
            self.addCleanup(window.close)
            window.attach(folder / "project", create=True)
            primary, secondary = folder / "target.png", folder / "partial-rear.png"
            Image.new("RGB", (80, 80), "#828282").save(primary)
            Image.new("RGB", (80, 80), "#848484").save(secondary)
            window.ingest([secondary, primary])
            window.photos.setCurrentRow(1)
            self.assertNotIn("Generate HighPoly", window.actions)
            self.assertNotIn("Experimental postXP", window.actions)
            with (patch("human3d.xp.postxp_mu.load_neutral", side_effect=neutral_fixture),
                  patch("human3d.xp.postxp_supermesh.view_evidence", side_effect=views),
                  patch("human3d.xp.postxp_supermesh.normal_evidence", side_effect=normals)):
                window.actions[POSTXP_MU].trigger()
                self.complete(window, "xp_worker")
            self.assertEqual(provider.calls, 1)
            final = window.active_result.metadata
            self.assertEqual(final["stage"], POSTXP_MU, window.status.text())
            stats = final["diagnostics"]["geometry"]
            self.assertEqual(stats["components"], 1)
            self.assertGreater(stats["working_vertices"], stats["makehuman_body_vertices"])
            self.assertGreater(stats["direct_displacement_rms"], 0)
            self.assertGreater(stats["target_vertices"], 0)
            self.assertGreater(stats["support_vertices"], 0)
            with np.load(window.active_result.file("postxp-mu-provenance.npz")) as provenance:
                self.assertEqual(int((provenance["vertex_kind"] == 0).sum()), stats["target_vertices"])
                self.assertEqual(int((provenance["vertex_kind"] == 1).sum()), stats["support_vertices"])
            mesh = np.load(window.active_result.file("faces.npy"))
            self.assertFalse(len(boundary_edges(mesh)))
            self.assertTrue(window.actions["Export 3D"].isEnabled())
            destination = folder / "postxp-mu.obj"
            with patch("human3d.empirical_desktop.QFileDialog.getSaveFileName",
                       return_value=(str(destination), "Wavefront OBJ")):
                window.actions["Export 3D"].trigger()
                self.complete(window, "export_worker")
            self.assertEqual(sum(row.startswith("f ") for row in destination.read_text().splitlines()),
                             final["diagnostics"]["triangles"])
            self.assertTrue(any("continuous transitions" in message for message in window.xp_steps))
            original = window.active_result.id
            from human3d.xp.backend import check_cancel
            ready = Event()

            def interrupted_setup(_):
                ready.set()
                window.xp_worker.cancel.wait(3)
                check_cancel(window.xp_worker.cancel)
                return neutral_fixture(None)

            with (patch("human3d.xp.postxp_mu.load_neutral", side_effect=interrupted_setup),
                  patch("human3d.xp.postxp_supermesh.view_evidence", side_effect=views),
                  patch("human3d.xp.postxp_supermesh.normal_evidence", side_effect=normals)):
                window.actions[POSTXP_MU].trigger()
                self.assertTrue(ready.wait(3))
                window.actions["Cancel"].trigger()
                self.complete(window, "xp_worker")
            self.assertIn("cancelled", window.status.text())
            self.assertTrue(any(row.id == original for row in window.highpoly_service.results()))
            window.close()

    def test_observed_positions_lie_on_actual_chart_triangles(self):
        from human3d.xp.postxp_mu_mesh import ChartSurface

        chart = np.array([[-.125, .125, 0.], [.125, .125, .1],
                          [-.125, -.125, 0.], [.125, -.125, .1]])
        surface = ChartSurface(chart, np.array([[0, 2, 3], [0, 3, 1]]), 8)
        points = np.array([[0, -.05, 0.], [1., 1., 0.]])
        indices, matches = surface.correspond(points, np.array([[-.2, 0, 1], [0, 0, 1]]))
        np.testing.assert_array_equal(indices, [0])
        self.assertNotEqual(matches[0, 0], points[0, 0])
        self.assertAlmostEqual(matches[0, 2], .4 * (matches[0, 0] + .125))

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
                self.start_architecture_c(window)
                self.complete(window, "xp_worker")
            view_evidence.assert_not_called()
            self.assertIn("JSONDecodeError", window.status.text())
            log = (folder / "local-data" / "experimental-debug.log").read_text(encoding="utf-8")
            for marker in ("target.png", "pifuhd.py", "JSONDecodeError", "postxp_supermesh.py", "backend.py"):
                self.assertIn(marker, log)
                self.assertIn(marker, stderr.getvalue())
            self.assertGreaterEqual(log.count("Traceback (most recent call last):"), 2)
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
                self.start_architecture_c(window)
                self.complete(window, "xp_worker")
            self.assertEqual([call.args[6] for call in prediction.call_args_list], ["S3"])
            result = window.active_result.metadata
            self.assertIn("reference only", result["stage"])
            self.assertEqual(result["diagnostics"]["requested_normal_sources"], ["S3"])
            self.assertFalse(result["diagnostics"]["regional_results"])
            window.close()
