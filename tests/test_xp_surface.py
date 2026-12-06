import unittest

import numpy as np

from human3d.regional_xp.xp_rig import bind_weights
from human3d.regional_xp.xp_surface import quadrangulate


class DirectXPSurfaceTests(unittest.TestCase):
    def test_quads_share_edge_midpoints_and_preserve_the_surface(self):
        points = np.array([[0., 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 1]])
        triangles = np.array([[0, 1, 2], [0, 2, 3]])
        surface, quads = quadrangulate(points, triangles)

        self.assertEqual(quads.shape, (6, 4))
        np.testing.assert_array_equal(surface[:4], points)
        # Both triangles use the same midpoint on their common edge.
        first, second = [set(group.ravel()) for group in np.split(quads, 2)]
        self.assertEqual(len(first & second), 3)
        for t, f in zip(triangles, np.split(quads, 2)):
            a, b, c = points[t]
            normal = np.cross(b - a, c - a)
            patch = surface[f]
            np.testing.assert_allclose((patch - a) @ normal, 0., atol=1e-14)
            signed = np.cross(patch, np.roll(patch, -1, axis=1)).sum(axis=1) @ normal
            self.assertTrue(np.all(signed > 0.))
            np.testing.assert_allclose(signed.sum(), normal @ normal)

    def test_skin_weights_are_calculated_for_every_new_point(self):
        points = np.array([[0., 0, 0], [2, 0, 0], [2, 1, 0], [0, 1, 0]])
        surface, quads = quadrangulate(points, np.array([[0, 1, 2], [0, 2, 3]]))
        bones = {
            "near": (np.array([0., 0, 0]), np.array([0., 1, 0])),
            "far": (np.array([2., 0, 0]), np.array([2., 1, 0])),
        }
        weights = bind_weights(surface, quads, bones)

        self.assertEqual(len(weights), len(surface))
        self.assertTrue(all(weight >= 0. for vertex in weights for weight in vertex.values()))
        np.testing.assert_allclose([sum(vertex.values()) for vertex in weights], 1.)
        self.assertGreater(weights[0]["near"], weights[0]["far"])
        self.assertGreater(weights[1]["far"], weights[1]["near"])


if __name__ == "__main__":
    unittest.main()
