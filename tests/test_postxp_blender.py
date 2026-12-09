"""Native topology transition, dependency and process lifecycle fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
import os

import numpy as np

from human3d.xp.backend import Cancelled
from human3d.xp.postxp_application import PostXPConfiguration, BLENDER_SHRINKWRAP, CUT_REPLACE
from human3d.xp.postxp_blender import BlenderUnavailable, discover_blender, run_blender, visible_candidates
from human3d.xp.postxp_displacement import NativeDisplacement, Proposal, resolve_observations, deformation_diagnostics


class PostXPBlenderTests(unittest.TestCase):
    def test_application_default_and_validation(self):
        self.assertEqual(PostXPConfiguration().surface_application_method, CUT_REPLACE)
        configuration = PostXPConfiguration(surface_application_method=BLENDER_SHRINKWRAP,
                                             regional={"chest": {"resolution": 16}})
        self.assertEqual(configuration.for_region("chest").surface_application_method, BLENDER_SHRINKWRAP)
        with self.assertRaises(ValueError):
            PostXPConfiguration(surface_application_method="unavailable")
        with self.assertRaises(ValueError):
            PostXPConfiguration(regional={"chest": {"surface_application_method": BLENDER_SHRINKWRAP}})

    @staticmethod
    def strip(step):
        n = round(1 / step) + 1
        x = np.linspace(0, 1, n)
        vertices = np.column_stack((np.tile(x, 2), np.repeat([0., step], n), np.zeros(2 * n)))
        faces = []
        for i in range(n - 1):
            faces.extend(((i, i + 1, n + i + 1), (i, n + i + 1, n + i)))
        return vertices, np.asarray(faces, np.int32)

    def test_geometric_transition_is_not_fixed_to_vertex_sampling(self):
        samples = []
        for step in (.01, .025):
            vertices, faces = self.strip(step)
            graph = NativeDisplacement(vertices, faces, Event())
            core = vertices[:, 0] <= .3 + 1e-10
            proposed = np.zeros_like(vertices)
            proposed[core, 2] = .12
            owner = np.where(core, 0, -1)
            applied, transition, weights, seam, inferred, stats = graph.reconcile(
                proposed, owner, np.zeros(len(owner), bool), Event())
            np.testing.assert_array_equal(applied[core], proposed[core])
            self.assertTrue(transition.any())
            np.testing.assert_array_equal(inferred[transition], 0)
            np.testing.assert_array_equal(applied[vertices[:, 0] >= .6], 0)
            self.assertTrue((weights[transition] > 0).all())
            self.assertTrue((weights[transition] < 1).all())
            self.assertFalse(seam.any())
            self.assertAlmostEqual(stats["maximum_transition_radius"], .18)
            # Old two-ring linear taper has a slope inversely proportional to
            # sample spacing. The corrected field spans comparable distances.
            at = np.flatnonzero(np.isclose(vertices[:, 0], .4))[0]
            samples.append(applied[at, 2])
            self.assertGreater(applied[at, 2], 0)
            old = proposed.copy()
            old[:, 2] = .12 * np.clip(1 - (vertices[:, 0] - .3) / (3 * step), 0, 1)
            old_stats = deformation_diagnostics(vertices, vertices + old, faces, Event())
            new_stats = deformation_diagnostics(vertices, vertices + applied, faces, Event())
            self.assertLess(new_stats["maximum_edge_length_ratio"], old_stats["maximum_edge_length_ratio"])
        self.assertAlmostEqual(samples[0], samples[1], places=2)

    def test_adjacent_independent_fields_reconcile_without_flattening_interiors(self):
        vertices, faces = self.strip(.01)
        graph = NativeDisplacement(vertices, faces, Event())
        owner = np.where(vertices[:, 0] < .5, 0, 1)
        proposed = np.zeros_like(vertices)
        proposed[:, 2] = np.where(owner == 0, .08, -.04)
        applied, transition, _, seam, _, stats = graph.reconcile(
            proposed, owner, np.zeros(len(owner), bool), Event())
        self.assertFalse(transition.any())
        self.assertGreater(stats["interface_edges"], 0)
        self.assertTrue((seam > 0).any())
        far = (vertices[:, 0] < .2) | (vertices[:, 0] > .8)
        np.testing.assert_array_equal(applied[far], proposed[far])
        i = np.flatnonzero(np.isclose(vertices[:, 0], .49))[0]
        j = i + 1
        self.assertLess(abs(applied[i, 2] - applied[j, 2]), abs(proposed[i, 2] - proposed[j, 2]))
        frozen = owner == 0
        fixed = proposed.copy()
        fixed[frozen, 2] += .02
        after, *_ = graph.reconcile(proposed, owner, frozen, Event(), fixed_displacement=fixed)
        np.testing.assert_array_equal(after[frozen], fixed[frozen])

    def test_proposal_resolution_is_order_independent_and_target_wins(self):
        def proposal(group, photo, region, target, ids, dz, weight):
            return Proposal(group, photo, region, target, np.array(ids),
                            np.tile([0., 0., dz], (len(ids), 1)), np.full(len(ids), weight, np.float32))
        a = proposal(0, "target", "body", True, [0, 1], .1, 1)
        b = proposal(1, "rear", "chest", False, [1, 2, 3], .2, 2)
        c = proposal(2, "rear", "waist", False, [2, 3, 4], .4, 1)
        d = proposal(3, "side", "body", False, [3, 4], -.2, 3)
        result = resolve_observations([a, b, c, d], 6, Event())
        reverse = resolve_observations([d, c, b, a], 6, Event())
        for first, second in zip(result, reverse):
            np.testing.assert_array_equal(first, second)
        values, owner, target, confidence = result
        np.testing.assert_array_equal(owner, [0, 0, 1, 3, 3, -1])
        np.testing.assert_array_equal(target, [True, True, False, False, False, False])
        self.assertAlmostEqual(values[2, 2], (2 * .2 + .4) / 3)
        self.assertEqual(values[1, 2], .1)

    def test_inferred_transition_can_become_a_later_direct_observation(self):
        vertices, faces = self.strip(.01)
        graph = NativeDisplacement(vertices, faces, Event())
        target = vertices[:, 0] <= .3 + 1e-10
        owner = np.where(target, 0, -1)
        proposed = np.zeros_like(vertices)
        proposed[target, 2] = .12
        before, transition, *_ = graph.reconcile(proposed, owner, np.zeros(len(owner), bool), Event())
        support = transition & (vertices[:, 0] >= .4)
        self.assertTrue(support.any())
        owner[support] = 1
        proposed[support, 2] = .06
        after, inferred, _, _, transition_owner, _ = graph.reconcile(
            proposed, owner, target, Event(), fixed_displacement=before)
        np.testing.assert_array_equal(after[target], before[target])
        self.assertFalse(inferred[support].any())
        self.assertTrue((transition_owner[support] < 0).all())
        self.assertTrue((after[support, 2] > 0).all())

    def test_candidate_visibility_is_not_rejected_by_face_centroid_raster(self):
        points = np.array([[-.2, -.2, .1], [.2, -.2, .1], [0., .2, .1]])
        faces = np.array([[0, 1, 2]])
        front = np.full((8, 8), np.nan)
        candidates = visible_candidates(points, faces, np.ones(1, bool), front, front,
                                        np.array([True, True, False]), Event())
        np.testing.assert_array_equal(candidates, [True, True, False])

    def test_missing_dependency_is_explicit(self):
        with TemporaryDirectory() as work, patch.dict(os.environ, {"BLENDER_EXE": str(Path(work) / "missing.exe")}):
            with self.assertRaisesRegex(BlenderUnavailable, "BLENDER_EXE"):
                discover_blender()

    def test_cancel_terminates_blender_and_removes_temporary_files(self):
        with TemporaryDirectory() as work:
            points = np.zeros((3, 3), np.float32)
            faces = np.array([[0, 1, 2]], np.int32)
            cancel = Event()
            with patch("human3d.xp.postxp_blender.subprocess.Popen") as popen:
                process = popen.return_value.__enter__.return_value
                process.poll.return_value = None
                def cancel_on_poll():
                    cancel.set()
                    return None
                process.poll.side_effect = cancel_on_poll
                with self.assertRaises(Cancelled):
                    run_blender("blender", points, points, faces, points, faces, np.ones(3, bool),
                                cancel, Path(work))
                process.terminate.assert_called_once()
                process.wait.assert_called_once()
            self.assertEqual(list(Path(work).iterdir()), [])
