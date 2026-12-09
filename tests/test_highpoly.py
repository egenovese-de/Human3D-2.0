from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

import numpy as np
from PIL import Image

from human3d.session import Session
from human3d.xp.backend import Cancelled
from human3d.xp.highpoly import ANATOMICAL, RAW, REFINED, REPAIRED, HighPolyService
from human3d.xp.highpoly_field import evaluate
from human3d.xp.highpoly_mesh import export, stable_step
from human3d.xp.highpoly_photo import rasterize
from human3d.xp.highpoly_repair import self_intersections
from human3d.xp.highpoly_settings import HighPolySettings


POINTS = np.array([[-0.8, -0.8, 0.1], [0.8, -0.8, 0.1], [0, 0.8, 0.1], [0, 0, 0.5]])
TRIANGLES = np.array([[0, 1, 2], [0, 0, 1], [0, 3, 1], [1, 3, 2], [2, 3, 0]], dtype=np.int32)


class Provider:
    def __init__(self):
        self.calls = 0

    def reconstruct(self, job, cancel, progress):
        self.calls += 1
        np.save(job / "native-vertices.npy", POINTS)
        np.save(job / "native-faces.npy", TRIANGLES)
        mask = Image.new("L", (64, 64))
        mask.paste(255, (10, 10, 54, 54))
        mask.save(job / "subject-mask.png")
        return {"subject_isolation": {"crop_xyxy": [0, 0, 64, 64], "subject_xyxy": [10, 10, 54, 54]}}


class HighPolyTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        source = self.root / "source.png"
        Image.new("RGB", (64, 64)).save(source)
        project = Session(self.root / "project", create=True)
        project.ingest([str(source)])
        self.target, = project.store.load().photos.photos
        self.provider = Provider()
        self.service = HighPolyService(project.store.directory, self.provider, "test",
                                       HighPolySettings(grid=128, threads=2))

    def test_completed_stages_are_distinct_cache_reuses_only_exact_raw_request(self):
        stages = {}

        def progress(stage):
            if not isinstance(stage, str):
                stages[stage.metadata["stage"]] = stage

        final = self.service.generate(self.target, Event(), progress)
        self.assertEqual(list(stages), [RAW, REPAIRED, ANATOMICAL, REFINED])
        self.assertEqual(final.id, stages[REFINED].id)
        self.assertEqual(stages[RAW].metadata["diagnostics"]["triangles"], 5)
        self.assertEqual(stages[REPAIRED].metadata["diagnostics"]["triangles"], 4)
        self.assertEqual(stages[ANATOMICAL].metadata["diagnostics"]["outcome"], "partial")
        self.assertEqual(final.metadata["parent"], stages[ANATOMICAL].id)
        path = self.root / "full.obj"
        export(stages[RAW], path)
        self.assertEqual(sum(row.startswith("f ") for row in path.read_text().splitlines()), 5)
        raw_only = replace(self.service, settings=replace(self.service.settings, repair=False,
                                                          anatomy=False, refine=False))
        self.assertEqual(raw_only.generate(self.target, Event(), lambda _: None).id, stages[RAW].id)
        different = replace(raw_only, settings=replace(raw_only.settings, grid=256))
        self.assertNotEqual(different.generate(self.target, Event(), lambda _: None).id, stages[RAW].id)
        self.assertEqual(self.provider.calls, 2)

    def test_cancel_after_raw_keeps_raw_available(self):
        cancel = Event()

        def progress(stage):
            if not isinstance(stage, str):
                cancel.set()

        with self.assertRaises(Cancelled):
            self.service.generate(self.target, cancel, progress)
        result, = self.service.results()
        self.assertEqual(result.metadata["stage"], RAW)
        self.assertTrue(result.file("native-vertices.npy").is_file())

    def test_dense_field_queries_every_grid_point_except_upstream_boundary(self):
        values = np.zeros((16,) * 3, np.float32)

        def query(points):
            return 0.25 + 0.25 * points[0]

        count = evaluate(16, values, query, 15, 8, 0, 0.05, lambda _: None)
        self.assertEqual(count, 15 ** 3)
        self.assertAlmostEqual(float(values[8, 8, 8]), 0.25)
        self.assertFalse(values[-1].any())

    def test_adaptive_field_uses_configured_isovalue(self):
        def query(points):
            return .25 + .02 * points[0]

        dense = np.zeros((16,) * 3, np.float32)
        sampled = np.zeros_like(dense)
        evaluate(16, dense, query, 32, 4, 0, 0, lambda _: None, isovalue=.25)
        evaluate(16, sampled, query, 32, 4, .05, 0, lambda _: None, isovalue=.25)
        np.testing.assert_array_equal(sampled[7:10, 4, 4], dense[7:10, 4, 4])

    def test_raster_depth_uses_nearer_surface_and_handles_large_triangles(self):
        vertices = np.vstack([POINTS[:3], POINTS[:3] + [0, 0, 0.1]])
        depth = rasterize(vertices, np.array([[0, 1, 2], [3, 4, 5]]), 64, Event())
        self.assertAlmostEqual(float(depth[32, 32]), 0.2)
        self.assertFalse(np.isfinite(depth[0, 0]))

    def test_local_step_damps_a_triangle_inversion(self):
        points = POINTS[:3].copy()
        proposed = points.copy()
        proposed[2, 1] = -1.5
        updated, details = stable_step(points, TRIANGLES[:1], proposed, Event(), 8)
        self.assertEqual(details["proposed_face_orientation_reversals"], 1)
        self.assertEqual(details["remaining_face_orientation_reversals"], 0)
        self.assertLess(updated[2, 1], points[2, 1])


    def test_self_contact_scan_reports_crossings_without_changing_triangles(self):
        points = np.array([[-1., -1., 0.], [1., -1., 0.], [0., 1., 0.],
                           [0., -0.5, -1.], [0., -0.5, 1.], [0., 0.75, 0.]])
        faces = np.array([[0, 1, 2], [3, 4, 5]])
        actual = self_intersections(points, faces, Event())
        self.assertEqual(actual["crossing"], 1)
        self.assertEqual(actual["skipped_numerically_degenerate_faces"], 0)


class HighPolyViewportTests(unittest.TestCase):
    def test_snapshot_worker_uses_plain_camera_state_and_returns_raster(self):
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        from PIL import Image
        from human3d.xp.highpoly_canvas import draw_snapshot

        state = SimpleNamespace(points=POINTS, faces=TRIANGLES, angle=0, elevation=0,
                                zoom=1, pan=(0., 0.), mode="Clay", stop=Event())
        with ThreadPoolExecutor(max_workers=1) as pool:
            image, seconds = pool.submit(draw_snapshot, state, 220, 190, 1.5).result()
        self.assertIsInstance(image, Image.Image)
        self.assertEqual(image.size, (330, 285))
        self.assertGreater(len(image.getcolors()), 1)
        self.assertGreaterEqual(seconds, 0)

    def test_async_snapshot_paints_without_widget_access(self):
        import os
        from time import monotonic, sleep

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from human3d.xp.highpoly_canvas import HighPolyCanvas

        app = QApplication.instance() or QApplication([])
        canvas = HighPolyCanvas(POINTS, TRIANGLES)
        canvas.show()
        try:
            deadline = monotonic() + 5
            while monotonic() < deadline and canvas.snapshot is None:
                app.processEvents()
                sleep(0.01)
            self.assertIsNotNone(canvas.snapshot, canvas.toolTip())
            self.assertFalse(canvas.snapshot.isNull())
        finally:
            canvas.stop_render()
            canvas.close()

    def test_retiring_viewport_joins_running_snapshot_before_releasing_mesh(self):
        import os
        from concurrent.futures import Future
        from contextlib import ExitStack
        from threading import Thread
        from PySide6.QtWidgets import QApplication
        from human3d.xp.highpoly_canvas import HighPolyCanvas

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        canvas = HighPolyCanvas(POINTS, TRIANGLES)
        with TemporaryDirectory() as work:
            path = Path(work) / "mesh.npy"
            np.save(path, POINTS)
            mapped = np.load(path, mmap_mode="r")
            stack = ExitStack()
            stack.callback(mapped._mmap.close)
            canvas.replace_geometry(mapped, TRIANGLES, stack)
            pending = Future()
            pending.set_running_or_notify_cancel()
            canvas.pending = pending
            observed = []

            def finish():
                if canvas._stop.wait(5):
                    observed.append(not mapped._mmap.closed)
                pending.set_result((None, 0))

            thread = Thread(target=finish)
            thread.start()
            try:
                canvas.stop_render()
                self.assertEqual(observed, [True])
                self.assertTrue(mapped._mmap.closed)
                self.assertIsNone(canvas.pending)
                self.assertFalse(canvas.poll.isActive())
                path.unlink()
            finally:
                thread.join()
                canvas.close()
            app.processEvents()


class HighPolyStartupTests(unittest.TestCase):
    def test_import_and_highpoly_work_during_historical_runtime_check(self):
        import os
        from time import monotonic, sleep
        from unittest.mock import patch

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from human3d.empirical_desktop import EmpiricalWindow
        from human3d.reconstruction import M6Engine

        class ReadyProvider(Provider):
            label = "Test XP"

            def availability(self):
                return None

        def wait_until(predicate):
            deadline = monotonic() + 8
            while not predicate() and monotonic() < deadline:
                app.processEvents()
                sleep(0.01)
            self.assertTrue(predicate())

        def inspect(*_):
            release.wait(10)
            return {"m6": ["MakeHuman assets missing"], "geometry": ["MakeHuman assets missing"]}

        release = Event()
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work, patch("human3d.empirical_desktop.inspect_runtime", side_effect=inspect):
            root = Path(work)
            settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
            settings.setValue("highpoly/options", '{"repair":false,"anatomy":false,"refine":false}')
            window = EmpiricalWindow({"m6": M6Engine(root / "makehuman", root / "pose.task")},
                                     "test", settings=settings, reopen=False, runtime_root=root,
                                     xp_backend=ReadyProvider())
            try:
                self.assertIsNone(window.runtime_worker)
                window.start_runtime_check()
                self.assertIsNotNone(window.runtime_worker)
                self.assertTrue(window.actions["Import Photos"].isEnabled())
                window.attach(root / "project", create=True)
                source = root / "source.png"
                Image.new("RGB", (64, 64)).save(source)
                window.ingest([str(source)])
                self.assertNotIn("Generate 3D", window.actions)
                self.assertTrue(window.actions["Generate HighPoly"].isEnabled())
                window.actions["Generate HighPoly"].trigger()
                wait_until(lambda: window.xp_worker is None)
                self.assertIsNotNone(window.runtime_worker)
                self.assertEqual(window.active_result.metadata["stage"], RAW)
                self.assertTrue(window.actions["Export 3D"].isEnabled())
            finally:
                release.set()
                wait_until(lambda: window.runtime_worker is None)
                window.close()
