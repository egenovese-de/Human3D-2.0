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
