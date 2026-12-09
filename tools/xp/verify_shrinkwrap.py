"""Actual Blender background integration qualification, CPU fixtures only; no renders."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))

from test_supermesh_desktop import Provider, shell, views, normals
from human3d.session import Session
from human3d.xp.highpoly import HighPolyService
from human3d.xp.highpoly_settings import HighPolySettings
from human3d.xp.postxp_application import BLENDER_SHRINKWRAP, PostXPConfiguration
from human3d.xp.postxp_blender import discover_blender, run_blender
from human3d.xp.postxp_supermesh import PostXPService


class BlenderBackgroundQualification(unittest.TestCase):
    def test_actual_modifier_both_directions_and_occluded_vertices(self):
        executable = discover_blender()
        with TemporaryDirectory() as work:
            native, faces = shell()
            layer = len(native) // 2
            # Single photographic sheet; half of the source must move inward,
            # half outward. A back-facing native layer shares its projection.
            chart = native[:layer].copy()
            chart[:, 2] = np.where(chart[:, 0] < 0, .12, .37)
            chart_faces = faces[(faces < layer).all(axis=1)]
            candidates = np.ones(len(native), bool)
            core, visible, delta, version = run_blender(executable, native, native, faces,
                                                         chart, chart_faces, candidates, Event(), Path(work))
            self.assertTrue(core[:layer].any())
            # Strictly interior posterior vertices must never be selected.
            interior = np.max(np.abs(native[:, :2]), axis=1) < .6
            self.assertFalse(core[(native[:, 2] < 0) & interior].any())
            self.assertTrue((delta < 0).any())
            self.assertTrue((delta > 0).any())
            indices = np.flatnonzero(core)
            front_interior = (indices < layer) & interior[indices]
            np.testing.assert_allclose(native[indices[front_interior], 2] + delta[front_interior],
                                       chart[indices[front_interior], 2], atol=2e-6)
            self.assertTrue(version)
            # Camera-relative projection must also work in the opposite camera.
            reverse = native * np.array([-1., 1., -1.], np.float32)
            rear_chart = reverse[layer:].copy()
            rear_chart[:, 2] += .08
            rear_faces = faces[(faces >= layer).all(axis=1)] - layer
            core, _, delta, _ = run_blender(executable, reverse, reverse, faces, rear_chart, rear_faces,
                                           candidates, Event(), Path(work))
            self.assertTrue(core[layer:].any())
            self.assertFalse(core[(reverse[:, 2] < 0) & interior].any())
            self.assertTrue((delta > 0).any())
            self.assertEqual(list(Path(work).iterdir()), [])

    def test_actual_production_surface_application_and_complementary_ownership(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            session = Session(folder / "project", create=True)
            primary, secondary = folder / "target.png", folder / "rear.png"
            Image.new("RGB", (80, 80), "#828282").save(primary)
            Image.new("RGB", (80, 80), "#848484").save(secondary)
            session.ingest([str(primary), str(secondary)])
            photos = session.store.load().photos
            target, support = photos.photos
            provider = Provider()
            highpoly = HighPolyService(session.store.directory, provider, "fixture", HighPolySettings(grid=128))
            settings = PostXPConfiguration(resolution=32, surface_application_method=BLENDER_SHRINKWRAP)
            with (patch("human3d.xp.postxp_supermesh.view_evidence", side_effect=views),
                  patch("human3d.xp.postxp_supermesh.normal_evidence", side_effect=normals),
                  patch("human3d.xp.postxp_supermesh.clip_and_replace", side_effect=AssertionError("cut in Blender mode"))):
                result = PostXPService(highpoly, settings, (support,)).generate(target, Event(), print)
            details = result.metadata["diagnostics"]
            self.assertEqual(details["surface_application_method"], BLENDER_SHRINKWRAP)
            raw = next(r for r in highpoly.results() if r.id == details["reference_result"])
            before = np.load(raw.file("vertices.npy"))
            after = np.load(result.file("vertices.npy"))
            np.testing.assert_array_equal(np.load(result.file("faces.npy")), np.load(raw.file("faces.npy")))
            self.assertEqual(before.shape, after.shape)
            self.assertTrue(details["replacement_counts"]["target"] > 0)
            self.assertTrue(details["replacement_counts"]["support"] > 0)
            self.assertFalse(np.array_equal(before, after))
            with np.load(result.file("postxp-face-provenance.npz")) as provenance:
                source = provenance["vertex_source"]
                direct = provenance["direct_observation_owner"]
                target_groups = [i for i, g in enumerate(details["replacement_sources"]) if g["source"] == target.digest]
                support_groups = [i for i, g in enumerate(details["replacement_sources"]) if g["source"] == support.digest]
                self.assertTrue(np.isin(direct, target_groups).any())
                self.assertTrue(np.isin(direct, support_groups).any())
                self.assertTrue((provenance["transition_owner"][direct >= 0] < 0).all())
                np.testing.assert_array_equal(after[source < 0], before[source < 0])
                first_support = next(g for g in details["replacement_sources"] if g["source"] == support.digest)
                first_index = details["replacement_sources"].index(first_support)
                previous = details["replacement_sources"][first_index - 1]
                persisted = next(r for r in highpoly.results() if r.id == previous["adapted_mesh_artifact"])
                target_mesh = np.load(persisted.file("vertices.npy"))
                np.testing.assert_array_equal(after[np.isin(direct, target_groups)],
                                              target_mesh[np.isin(direct, target_groups)])
                np.testing.assert_allclose(after - before, provenance["applied_displacement"], atol=1e-7)
                self.assertIn("before_transitions", details["transition_statistics"])
                self.assertIn("after_transitions", details["transition_statistics"])
                for group in details["replacement_sources"]:
                    projection = next(r for r in highpoly.results() if r.id == group["projection_artifact"])
                    self.assertTrue(projection.file("native-vertex-proposal.npz").is_file())
            self.assertEqual(provider.calls, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
