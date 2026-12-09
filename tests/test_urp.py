"""Controlled URP0 tests. No claims about real-photo reconstruction quality."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest

import numpy as np
from PIL import Image

from human3d.session import Session
from human3d.urp.pipeline import NATIVE_STAGE, URPService, resolve_device
from human3d.urp.device import choose_device
from human3d.urp.worker import capture_normals, initial_batch
from human3d.xp.highpoly_settings import HighPolySettings
from human3d.xp.backend import Cancelled
from human3d.xp.highpoly import HighPolyService
from human3d.xp.highpoly_mesh import export


class Provider:
    label = "Controlled native fixture"

    def __init__(self):
        self.calls = 0

    def availability(self):
        return None

    def reconstruct(self, job, cancel, progress):
        self.calls += 1
        np.save(job / "native-vertices.npy", np.array(
            [[-.8, -.8, .1], [.8, -.8, .1], [0, .8, .1], [0, 0, .5]]))
        np.save(job / "native-faces.npy", np.array(
            [[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]], dtype=np.int32))
        Image.new("L", (64, 64), 255).save(job / "subject-mask.png")
        np.save(job / "native-normal-front.npy", np.zeros((1, 3, 8, 8), dtype=np.float32))
        return {"subject_isolation": {"crop_xyxy": [0, 0, 64, 64], "subject_xyxy": [0, 0, 64, 64]},
                "native_normals": {"front": {"artifact": "native-normal-front.npy",
                                             "shape": [1, 3, 8, 8]}}}


class URPTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        source = self.root / "source.png"
        Image.new("RGB", (64, 64)).save(source)
        project = Session(self.root / "project", create=True)
        project.ingest([str(source)])
        self.target, = project.store.load().photos.photos
        self.provider = Provider()
        self.base = HighPolyService(project.store.directory, self.provider, "test")
        self.service = URPService.from_highpoly(self.base, grid=128)

    def manifests(self):
        return [json.loads(p.read_text(encoding="utf-8"))
                for p in (self.base.directory / "urp-runs").glob("*/run.json")]

    def test_isolated_native_checkpoint_and_cache(self):
        first = self.service.generate(self.target, Event(), lambda _: None)
        second = self.service.generate(self.target, Event(), lambda _: None)
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.provider.calls, 1)
        self.assertEqual(first.metadata["stage"], NATIVE_STAGE)
        self.assertEqual(first.metadata["diagnostics"]["outcome"], "partial")
        self.assertEqual(self.base.results(), [])
        self.assertEqual(len(self.service.native.results()), 1)
        self.assertTrue(first.file("native-vertices.npy").is_file())
        self.assertTrue(first.file("subject-mask.png").is_file())
        self.assertTrue(first.file("native-normal-front.npy").is_file())
        out = self.root / "native.obj"
        export(first, out)
        self.assertEqual(sum(l.startswith("f ") for l in out.read_text().splitlines()), 4)
        records = self.manifests()
        self.assertEqual(len(records), 2)
        for record in records:
            self.assertEqual(record["status"], "partial_native_only")
            self.assertEqual(record["native_result"], first.id)
            self.assertEqual(record["context"]["effective_device"], "cpu")
            self.assertEqual(record["stages"][1]["status"], "inventory_only")
            self.assertEqual(record["unimplemented"], [4, 5, 6, 7, 8])

    def test_explicit_gpu_never_silently_falls_back(self):
        self.assertEqual(resolve_device("AUTO"), "cpu")
        self.assertEqual(resolve_device("CPU"), "cpu")
        with self.assertRaises(RuntimeError):
            URPService.from_highpoly(self.base, requested_device="GPU").generate(
                self.target, Event(), lambda _: None)
        self.assertEqual(self.provider.calls, 0)
        record, = self.manifests()
        self.assertEqual(record["status"], "failed")

    def test_cancel_after_native_publication_keeps_native(self):
        cancel = Event()

        def progress(stage):
            if not isinstance(stage, str):
                cancel.set()

        with self.assertRaises(Cancelled):
            self.service.generate(self.target, cancel, progress)
        self.assertEqual(len(self.service.native.results()), 1)
        record, = self.manifests()
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["native_result"], self.service.native.results()[0].id)


class URPDesktopTests(unittest.TestCase):
    def test_cta_publishes_selectable_native_checkpoint(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from human3d.empirical_desktop import EmpiricalWindow
        from human3d.reconstruction import M6Engine

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
            settings.setValue("urp/grid", 128)
            provider = Provider()
            window = EmpiricalWindow({"m6": M6Engine(root / "makehuman", root / "pose.task")},
                                     "test", settings=settings, reopen=False, runtime_root=root,
                                     xp_backend=provider)
            try:
                window.attach(root / "project", create=True)
                source = root / "source.png"
                Image.new("RGB", (64, 64)).save(source)
                window.ingest([str(source)])
                self.assertTrue(window.actions["Generate Unified 3D"].isEnabled())
                window.actions["Generate Unified 3D"].trigger()
                deadline = monotonic() + 10
                while window.xp_worker is not None and monotonic() < deadline:
                    app.processEvents()
                    sleep(.01)
                self.assertIsNone(window.xp_worker)
                self.assertIsNotNone(window.active_result)
                self.assertEqual(window.active_result.metadata["stage"], NATIVE_STAGE)
                self.assertTrue(window.actions["Export 3D"].isEnabled())
                self.assertTrue(window.geometry_inspector.isEnabled())
                self.assertEqual(window.highpoly_service.results(), [])
                self.assertEqual(provider.calls, 1)
            finally:
                window.close()
                app.processEvents()


class URPDeviceTests(unittest.TestCase):
    def test_device_policy(self):
        for available in (False, True):
            self.assertEqual(choose_device("CPU", available), "cpu")
        self.assertEqual(choose_device("AUTO", False), "cpu")
        self.assertEqual(choose_device("AUTO", True), "cuda:0")
        self.assertEqual(choose_device("GPU", True), "cuda:0")
        with self.assertRaises(RuntimeError):
            choose_device("GPU", False)

    def test_initial_batch_does_not_change_requested_grid(self):
        settings = HighPolySettings(grid=1024)
        self.assertEqual(initial_batch(settings, 3 * 2**30), 4096)
        self.assertEqual(initial_batch(settings, 16 * 2**30, 2 * 2**30), 4096)
        self.assertEqual(initial_batch(settings, 16 * 2**30, 8 * 2**30), 8192)
        self.assertEqual(settings.grid, 1024)

    def test_native_normals_are_persisted_without_new_inference(self):
        from types import SimpleNamespace
        class Tensor:
            def __init__(self, value):
                self.value = value
            def detach(self):
                return self
            def cpu(self):
                return self
            def numpy(self):
                return self.value
        array = np.arange(48, dtype=np.float32).reshape(1, 3, 4, 4)
        model = SimpleNamespace(net=SimpleNamespace(netG=SimpleNamespace(nmlF=Tensor(array), nmlB=None)))
        with TemporaryDirectory() as work:
            folder = Path(work)
            records = capture_normals(model, folder)
            self.assertEqual(set(records), {"front"})
            np.testing.assert_array_equal(np.load(folder / records["front"]["artifact"]), array)
            self.assertEqual(records["front"]["correlation_group"], "PIFuHD target inference")
