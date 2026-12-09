"""CPU diagnostic fixtures, not reconstruction quality gates."""
from threading import Event
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import unittest

import numpy as np

from human3d.xp.postxp import PostXPSettings
from human3d.xp.postxp_integrity import EDGE_CODES, solve_diagnostic, run_project, A_STAGE, B_STAGE
from human3d.xp.highpoly import HighPolyService, RAW
from human3d.xp.postxp_artifacts import entries_for
from human3d.xp.highpoly_settings import HighPolySettings
from human3d.originals import OriginalStore
from human3d.project import Photo
from PIL import Image
from unittest.mock import patch
from human3d.xp.postxp_replace import solve_chart


class IndependentSurfaceIntegrityTests(unittest.TestCase):
    def test_isolated_native_interval_change_and_baseline_equivalence(self):
        size = 8
        options = PostXPSettings(resolution=size, depth_filter=.001)
        foreground = np.ones((size, size), bool)
        front = np.zeros((size, size), np.float32)
        front[:, size // 2:] = .2
        rear = front - .01
        normals = np.zeros((size, size, 3), np.float32)
        normals[..., 2] = 1
        cancel = Event()
        legacy = replace(options, native_depth_interval_connectivity=True)
        stats_legacy, stats_default = {}, {}
        original = solve_chart(front, rear, foreground, normals, legacy, cancel, diagnostics=stats_legacy)
        corrected = solve_chart(front, rear, foreground, normals, options, cancel, diagnostics=stats_default)
        a, maps_a, stats_a = solve_diagnostic(front, rear, foreground, normals, options, cancel,
                                              use_intervals=True)
        b, maps_b, stats_b = solve_diagnostic(front, rear, foreground, normals, options, cancel,
                                              use_intervals=False)
        np.testing.assert_array_equal(a[0], original[0])
        np.testing.assert_array_equal(a[1], original[1])
        np.testing.assert_array_equal(maps_a["integrated_depth"], original[2])
        np.testing.assert_array_equal(maps_a["absolute"], original[3])
        np.testing.assert_array_equal(b[0], corrected[0])
        np.testing.assert_array_equal(b[1], corrected[1])
        np.testing.assert_array_equal(maps_b["integrated_depth"], corrected[2])
        np.testing.assert_array_equal(maps_b["absolute"], corrected[3])
        self.assertEqual(stats_legacy["native_interval_rejections"], {"horizontal": size, "vertical": 0})
        self.assertIsNone(stats_default["native_interval_rejections"])
        self.assertEqual(stats_legacy["integration_graph_components"], 2)
        self.assertEqual(stats_default["integration_graph_components"], 1)
        self.assertGreater(stats_legacy["triangles_rejected_cardinal"], 0)
        self.assertEqual(stats_default["triangles_rejected_cardinal"], 0)
        # Native depth remains a positional reference, not a zero-weight solve.
        zero = solve_chart(front, rear, foreground, normals, replace(options, weights=(0.,)), cancel)
        self.assertFalse(np.array_equal(corrected[2], zero[2]))
        self.assertEqual(stats_a["graph"]["count"], 2)
        self.assertEqual(stats_b["graph"]["count"], 1)
        self.assertEqual(stats_a["mesh"]["count"], 2)
        self.assertEqual(stats_b["mesh"]["count"], 1)
        self.assertTrue(stats_a["triangle_map_matches_mesh"])
        self.assertTrue(stats_b["triangle_map_matches_mesh"])
        self.assertEqual(int(((maps_a["horizontal_reasons"] & EDGE_CODES["interval_disjoint"]) != 0).sum()), size)
        self.assertEqual(int((~maps_a["horizontal_eligible"] & maps_b["horizontal_eligible"]).sum()), size)
        self.assertGreater(len(b[1]), len(a[1]))

    def test_foreground_and_zero_coupling_are_not_bypassed(self):
        size = 8
        options = PostXPSettings(resolution=size)
        domain = np.ones((size, size), bool)
        domain[:, 3:5] = False
        front = np.zeros((size, size), np.float32)
        rear = np.full_like(front, -np.inf)
        normals = np.zeros((size, size, 3), np.float32)
        normals[..., 2] = 1
        normals[0, 0] = 0
        _, maps, stats = solve_diagnostic(front, rear, domain, normals, options, Event(), use_intervals=False)
        self.assertEqual(stats["graph"]["count"], 2)
        self.assertEqual(stats["mesh"]["count"], 2)
        self.assertFalse(maps["active"][0, 0])
        self.assertFalse(maps["active"][:, 3:5].any())
        self.assertEqual(stats["edges"]["horizontal"]["interval_disjoint"], 0)
        self.assertGreater(stats["edges"]["horizontal"]["missing_secondary"], 0)

    def test_existing_chart_audit_publishes_two_catalog_entries_without_inference(self):
        size = 8
        cancel = Event()
        options = PostXPSettings(resolution=size)
        fg = np.ones((size, size), bool)
        front = np.zeros((size, size), np.float32)
        front[:, size // 2:] = .2
        rear = front - .01
        normals = np.zeros((size, size, 3), np.float32)
        normals[..., 2] = 1
        verts, faces, field, absolute = solve_chart(front, rear, fg, normals,
                                                   replace(options, native_depth_interval_connectivity=True), cancel)
        with TemporaryDirectory() as work:
            folder = Path(work)
            source = folder / "source.png"
            Image.new("RGB", (64, 64)).save(source)
            target = Photo(str(uuid4()), OriginalStore(folder).put(source), source.name)
            service = HighPolyService(folder, None, "fixture", HighPolySettings(grid=128))
            service.results_directory.mkdir()
            attempt = uuid4().hex
            raw = service.publish(target, attempt, RAW, (verts, faces),
                                  {"backend": {"subject_isolation": {
                                      "crop_xyxy": [0, 0, 64, 64], "mask_threshold": .5}}},
                                  [], None, None, 0, cancel)
            cache = folder / "postxp-cache"
            cache.mkdir()
            np.savez(cache / "normal.npz", normals=normals)
            np.savez(cache / "chart.npz", vertices=verts, faces=faces, field=field, absolute=absolute)
            original = service.publish(target, attempt, "postXP C - fixture", (verts, faces),
                                       {"architecture": "C", "experimental_method": "postXP",
                                        "source_photo": target.name, "source_photo_sha256": target.digest,
                                        "region": "Target visible surface", "registration": "target identity",
                                        "configuration": "S1", "depth_reference_weight": 400.,
                                        "depth_filter": options.depth_filter, "surface_resolution": size,
                                        "normal_prediction": {"cache_asset": "normal.npz"},
                                        "evidence_cache": "chart.npz"},
                                       [], raw.id, None, 0, cancel)
            with patch("human3d.xp.postxp_integrity.layers", return_value=(front, rear)):
                report = run_project(folder, target.name, original.id, cancel=cancel, progress=lambda _: None)
            results = service.results()
            selected = next(r for r in results if r.id == report["A"]["result"])
            rows = entries_for(folder, results, selected)
            self.assertTrue({A_STAGE, B_STAGE}.issubset({row["stage"] for row, _ in rows}))
            self.assertTrue(report["A"]["statistics"]["baseline"]["identical_geometry"])
            self.assertEqual(report["B"]["statistics"]["graph"]["count"], 1)
            self.assertEqual(report["A"]["statistics"]["graph"]["count"], 2)
            self.assertTrue(selected.file("integrity-A.npz").is_file())

    def test_settings_default_and_explicit_regional_policy(self):
        default = PostXPSettings(**{"resolution": 8})
        self.assertFalse(default.native_depth_interval_connectivity)
        settings = PostXPSettings(native_depth_interval_connectivity=True,
                                  regional={"chest": {"resolution": 16},
                                            "neck": {"native_depth_interval_connectivity": False}})
        self.assertTrue(settings.for_region("chest").native_depth_interval_connectivity)
        self.assertFalse(settings.for_region("neck").native_depth_interval_connectivity)
        self.assertTrue(settings.for_region("pelvis/gluteal").native_depth_interval_connectivity)
        with self.assertRaises(ValueError):
            PostXPSettings(native_depth_interval_connectivity="false")
