"""Small regressions for coordinate agreement and a deformation validity guard."""
from unittest import TestCase

import numpy as np

from human3d.alignment import Camera
from human3d.hybrid.ffd import Lattice
from human3d.hybrid.geometry import register_xp


class HybridTests(TestCase):
    def test_registration_respects_crop_camera_and_unknown_depth(self):
        points = np.array([[x, y, z] for x in np.linspace(-1, 1, 8)
                           for y in np.linspace(-1, 1, 8) for z in (-.3, .3)])
        camera = Camera(0, 100 + 0j, 100 + 100j, 1)
        backend = {"subject_isolation": {"crop_xyxy": [0, 0, 200, 200], "source_wh": [200, 200]}}
        prepared = {"processed_wh": [200, 200], "oriented_wh": [200, 200]}
        posed = points + (0, 0, .15)
        result, axes, report = register_xp(points, backend, prepared, camera, posed, np.arange(len(points)))
        np.testing.assert_allclose(axes, np.eye(3))
        np.testing.assert_allclose(result, posed)
        self.assertAlmostEqual(report["relative_units_per_xp_unit"], 1.)
        self.assertAlmostEqual(report["unknown_depth_anchor"], .15)

    def test_lattice_translation_and_fold_detection(self):
        grid = np.stack(np.meshgrid(*[np.linspace(0, 2, 4)] * 3, indexing="ij"), -1).reshape(-1, 3)
        lattice = Lattice(grid, (4, 4, 4))
        controls = np.tile([.1, -.2, .3], (64, 1))
        np.testing.assert_allclose(lattice.basis @ controls, controls)
        self.assertAlmostEqual(lattice.min_determinant(controls), 1.)
        controls[:, 0] = -2 * grid[:, 0]
        self.assertLess(lattice.min_determinant(controls), 0.)

    def test_self_contact_guard_ignores_shared_vertices(self):
        from human3d.hybrid.geometry import transverse_crossings

        points = np.array([[-1., -1, 0], [1, -1, 0], [0, 1, 0], [0, .8, 1],
                           [0, .8, -1], [0, -0.5, 0], [2, -1, 1]])
        triangles = np.array([[0, 1, 2], [3, 4, 5], [0, 1, 6]])
        self.assertEqual(transverse_crossings(points, triangles, lambda: None), {(0, 1)})
