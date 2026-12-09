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
from human3d.xp.postxp_blender import (BlenderUnavailable, discover_blender, native_adjacency,
                                      transition_displacement, run_blender)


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

    def test_topological_transition_preserves_core_and_protected_vertices(self):
        faces = np.array([[0, 1, 2], [1, 2, 3], [3, 4, 5], [6, 7, 8]])
        adjacency = native_adjacency(faces, 9)
        core = np.arange(9) == 0
        free = np.ones(9, bool)
        free[2] = False
        delta, transition, weights = transition_displacement(adjacency, core, free,
                                                             np.array([[0., 0., 3.]]), Event())
        np.testing.assert_array_equal(delta[0], [0, 0, 3])
        self.assertEqual(weights[0], 1)
        self.assertTrue(transition[1])
        self.assertTrue(transition[3])
        self.assertFalse(transition[2])
        self.assertFalse(transition[4:].any())
        np.testing.assert_array_equal(delta[~(core | transition)], 0)
        self.assertGreater(delta[1, 2], delta[3, 2])
        self.assertGreater(delta[3, 2], 0)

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
