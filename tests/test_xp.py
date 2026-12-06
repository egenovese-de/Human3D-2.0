"""Regression controls for XP mesh admission, atomic publication and target input."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

import numpy as np
from PIL import Image

from human3d.session import Session
from human3d.xp.backend import Cancelled
from human3d.xp.mesh import inspect
from human3d.xp.service import XPService, export_obj, prepare


class XPTests(unittest.TestCase):
    def test_exif_orientation_is_recorded_and_applied(self):
        with TemporaryDirectory() as temporary:
            source = Path(temporary) / "photo.jpg"
            output = source.with_suffix(".png")
            exif = Image.Exif()
            exif[274] = 6
            Image.new("RGB", (95, 140)).save(source, exif=exif)
            metadata = prepare(source, output)
            self.assertEqual(metadata["original_wh"], [95, 140])
            self.assertEqual(metadata["oriented_wh"], [140, 95])
            with Image.open(output) as frame:
                self.assertEqual(frame.size, (140, 95))
                self.assertFalse(frame.getexif())

    def test_mesh_drops_only_invalid_geometry(self):
        vertices = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [float("nan"), 0, 0]])
        faces = np.array([[0, 1, 2], [0, 2, 3], [0, 1, 1], [1, 2, 10]])
        clean, triangles, normals, report = inspect(vertices, faces)
        np.testing.assert_array_equal(clean, vertices[:3])
        np.testing.assert_array_equal(triangles, [[0, 1, 2]])
        np.testing.assert_array_equal(normals, [[0, 0, 1]] * 3)
        self.assertEqual(report["boundary_edges"], 3)
        self.assertEqual(report["invalid_index_faces"], 1)
        self.assertEqual(report["degenerate_or_nonfinite_area_faces"], 1)

    def test_single_target_persistence_export_and_cancel(self):
        class FixtureProvider:
            def reconstruct(self, job, cancel, progress):
                with Image.open(job / "input.png") as frame:
                    self_color = frame.getpixel((0, 0))
                if self_color != (255, 0, 0):
                    raise AssertionError("Wrong target supplied.")
                (job / "native.obj").write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="ascii")
                return {"timings_seconds": {}}

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            img, extra = root / "target.png", root / "irrelevant.png"
            Image.new("RGB", (64, 64), "red").save(img)
            Image.new("RGB", (64, 64), "blue").save(extra)
            session = Session(root / "project", create=True)
            session.ingest([extra, img])
            photographs = session.store.load().photos
            target = next(item for item in photographs.photos if item.name == img.name)
            session.select_target(target.id)
            service = XPService(session.store.directory, FixtureProvider(), "test")
            result = service.generate(target, Event(), lambda stage: None)
            assert result.metadata["request"]["photos"]["target"] == target.id
            self.assertEqual(len(result.metadata["request"]["photos"]["photos"]), 1)
            self.assertEqual([entry.id for entry in service.results()], [result.id])
            output = root / "export.obj"
            export_obj(result, output)
            self.assertEqual(output.read_bytes(), result.file("inspection.obj").read_bytes())
            cancel = Event()
            cancel.set()
            with self.assertRaises(Cancelled):
                service.generate(target, cancel, lambda stage: None)
            self.assertEqual(len(service.results()), 1)
            self.assertFalse(list(service.results_directory.glob(".attempt-*")))
