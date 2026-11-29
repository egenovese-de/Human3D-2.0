"""Controlled runtime feedback regression tests."""
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from human3d.project import Project
from human3d.reconstruction import Diagnostics, Execution, Result
from human3d.runtime_feedback import result_matches, writable_project, ResourceSampler


class RuntimeFeedbackTests(unittest.TestCase):
    def test_event_identity_and_work_counts(self):
        events = []
        execution = Execution(Diagnostics("rev", "m6"), Event(), events.append, "attempt")
        with execution.stage("analysis"):
            execution.photo("photo", "Analyzed", completed=1, total=2)
        self.assertEqual([e.outcome for e in events], ["running", "photo", "passed"])
        self.assertTrue(all(e.execution_id == "attempt" for e in events))
        self.assertEqual((events[1].completed, events[1].total), (1, 2))
        self.assertGreaterEqual(events[-1].elapsed, events[0].elapsed)

    def test_result_identity_checks_engine_target_and_reference_set(self):
        project = Project.new()
        photos = project.photos.add("0" * 64, "a.jpg").add("1" * 64, "b.jpg")
        project = project.with_photos(photos)
        result = Result(Path("."), {"status": "complete", "request": {
            "project_id": project.id, "photos": asdict(photos), "engine": "m6", "garment": None}})
        self.assertTrue(result_matches(result, project, "m6", None, None))
        self.assertFalse(result_matches(result, project, "geometry", None, None))
        self.assertFalse(result_matches(result, project.with_photos(photos.select(photos.photos[1].id)), "m6", None, None))

    def test_resource_sampling_and_writable_project(self):
        with TemporaryDirectory() as directory:
            self.assertTrue(writable_project(directory))
            self.assertFalse(writable_project(Path(directory) / "absent"))
        self.assertGreaterEqual(ResourceSampler().sample()[0], 0)


class ActivityTests(unittest.TestCase):
    def test_stall_policy_is_conservative(self):
        from human3d.runtime_feedback import processing_activity
        self.assertIn("Processing active", processing_activity(1, 1, 0))
        self.assertIn("checkpoints remain active", processing_activity(200, 1, 0))
        self.assertIn("Not a confirmed stall", processing_activity(200, 200, 80))
        self.assertIn("Not a confirmed stall", processing_activity(200, 200, None))
        self.assertIn("Possible stall", processing_activity(200, 200, .2))
        self.assertIn("safe checkpoint", processing_activity(200, 200, .2, True))

    def test_warning_survives_inclusion(self):
        diagnostics = Diagnostics("rev", "m6")
        execution = Execution(diagnostics, Event(), lambda event: None, "attempt")
        execution.photo("p", "Warning", message="Limited landmarks")
        execution.photo("p", "Included in reconstruction", message="Limited landmarks")
        self.assertEqual(diagnostics.photographs["p"]["warnings"], ["Limited landmarks"])
        self.assertEqual(diagnostics.photographs["p"]["status"], "Included in reconstruction")


class ProvisionRecoveryTests(unittest.TestCase):
    def test_interrupted_download_preserves_previous_asset_and_retries(self):
        from hashlib import sha256
        from io import BytesIO
        from runpy import run_path
        from unittest.mock import patch
        script = Path(__file__).resolve().parents[1] / "tools" / "provision_m7_assets.py"
        download = run_path(str(script))["download"]
        data = b"x" * (2 * 1024 * 1024)
        digest = sha256(data).hexdigest()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "asset"
            path.write_bytes(b"previous")
            cancel = Event()
            with patch.dict(download.__globals__, {"urlopen": lambda *a, **k: BytesIO(data)}):
                with self.assertRaises(InterruptedError):
                    download(path, "fixture", len(data), digest, notify=lambda _: cancel.set(), cancel=cancel.is_set)
                self.assertEqual(path.read_bytes(), b"previous")
                self.assertEqual(list(Path(directory).iterdir()), [path])
                cancel.clear()
                download(path, "fixture", len(data), digest, cancel=cancel.is_set)
            self.assertEqual(path.read_bytes(), data)
            with patch.dict(download.__globals__, {"urlopen": lambda *a, **k: self.fail("Network used for verified asset")}):
                download(path, "fixture", len(data), digest)
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_bad_digest_never_replaces_destination(self):
        from hashlib import sha256
        from io import BytesIO
        from runpy import run_path
        from unittest.mock import patch
        script = Path(__file__).resolve().parents[1] / "tools" / "provision_m7_assets.py"
        download = run_path(str(script))["download"]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "asset"
            path.write_bytes(b"old")
            with patch.dict(download.__globals__, {"urlopen": lambda *a, **k: BytesIO(b"bad")}):
                with self.assertRaises(ValueError):
                    download(path, "fixture", 3, sha256(b"new").hexdigest())
            self.assertEqual(path.read_bytes(), b"old")
            self.assertEqual(list(Path(directory).iterdir()), [path])
