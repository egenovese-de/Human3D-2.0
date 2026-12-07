import unittest
from collections import defaultdict

import numpy as np

from human3d.regional_xp.xp_rig import bind_weights
from human3d.regional_xp.xp_sections import build_lofts, extract_sections


class ProceduralXPSurfaceTests(unittest.TestCase):
    def test_loft_preserves_oriented_seams_on_an_asymmetric_tube(self):
        angles = np.arange(16) * np.pi / 8
        bottom = np.column_stack((2 * np.cos(angles), np.zeros(16), np.sin(angles)))
        top = bottom * [0.7, 1, 1.3] + [.6, 2, 0]
        vertices = np.vstack((bottom, top, [0, 0, 0], [.6, 2, 0]))
        triangles = []
        for i in range(16):
            j = (i + 1) % 16
            triangles.extend(((i, i + 16, j), (j, i + 16, j + 16), (32, i, j), (33, j + 16, i + 16)))
        points, patches, sections = extract_sections(vertices, np.array(triangles), None, lambda: None, slices=5)
        mesh, faces, lofts, components = build_lofts(points, patches, lambda: None, ring_vertices=12)

        self.assertEqual(len(sections), 5)
        self.assertGreater(lofts, 0)
        self.assertEqual(components, 1)
        self.assertTrue(any(len(set(f)) == 4 for f in faces))
        uses = defaultdict(list)
        for padded in faces:
            corners = tuple(dict.fromkeys(padded))
            for a, b in zip(corners, corners[1:] + corners[:1]):
                uses[min(a, b), max(a, b)].append((a, b))
        self.assertTrue(all(len(e) == 2 and e[0] == e[1][::-1] for e in uses.values()))
        np.testing.assert_allclose(mesh.min(axis=0), vertices.min(axis=0))
        np.testing.assert_allclose(mesh.max(axis=0), vertices.max(axis=0))

    def test_skin_weights_support_mixed_polygons(self):
        vertices = np.array([[0., 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, .5, 0]])
        faces = np.array([[0, 1, 2, 3], [1, 4, 2, 2]])
        bones = {
            "near": (np.array([0., 0, 0]), np.array([0., 1, 0])),
            "far": (np.array([2., 0, 0]), np.array([2., 1, 0])),
        }
        weights = bind_weights(vertices, faces, bones)

        self.assertEqual(len(weights), len(vertices))
        self.assertTrue(all(weight >= 0. for vertex in weights for weight in vertex.values()))
        np.testing.assert_allclose([sum(vertex.values()) for vertex in weights], 1.)
        self.assertGreater(weights[0]["near"], weights[0]["far"])
        self.assertGreater(weights[4]["far"], weights[0]["far"])


if __name__ == "__main__":
    unittest.main()
