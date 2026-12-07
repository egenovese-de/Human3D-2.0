"""Regression cases for independent topology and orthographic axis conventions."""
from threading import Event
import unittest

import numpy as np

from human3d.xp.postxp import integrate, normal_system, triangulate


class PostXPTests(unittest.TestCase):
    def test_tilted_normals_generate_a_plane_in_native_axes(self):
        size = 8
        rows, cols = np.indices((size, size))
        expected = 0.1 * (cols + .5) * (2 / size) - 0.3 * (rows + .5) * (2 / size)
        active = np.ones_like(expected, dtype=bool)
        active[0, 0] = False
        normal = np.array([-.1, -.3, 1])
        normals = np.broadcast_to(normal / np.linalg.norm(normal), (*expected.shape, 3))
        cancel = Event()
        matrix, rhs, ids = normal_system(normals, active, expected, cancel)
        depths = integrate(matrix, rhs, expected[active], 0, size, cancel)
        np.testing.assert_allclose(depths, expected[active], atol=1e-14)
        vertices, faces = triangulate(ids, depths)
        self.assertEqual(len(vertices), size * size - 1)
        self.assertEqual(len(faces), 2 * (size - 1) ** 2 - 1)
        tri = vertices[faces]
        self.assertTrue(np.all(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])[:, 2] > 0))

    def test_depth_weight_and_free_offsets(self):
        active = np.ones((8, 8), bool)
        active[:, 3:5] = False
        low = np.broadcast_to(np.linspace(-.5, .5, 8), active.shape)
        normals = np.broadcast_to([0., 0., 1.], (*active.shape, 3))
        cancel = Event()
        matrix, rhs, _ = normal_system(normals, active, low, cancel)
        free = integrate(matrix, rhs, low[active], 0, len(active), cancel)
        screened = integrate(matrix, rhs, low[active], 25, len(active), cancel)
        left = np.indices(active.shape)[1][active] < 3
        np.testing.assert_allclose(free[left], np.mean(low[active][left]), atol=1e-14)
        np.testing.assert_allclose(free[~left], np.mean(low[active][~left]), atol=1e-14)
        self.assertLess(np.linalg.norm(screened - low[active]), np.linalg.norm(free - low[active]))
