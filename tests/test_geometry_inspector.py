"""Controlled geometry conditions; no anatomy quality gates."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic,sleep
from unittest.mock import patch
import unittest
from uuid import uuid4

import numpy as np

from human3d.xp.geometry_inspector import (structural,self_intersections,compare_native,
                                          inspect_artifact,phase_location,load_phase)
from human3d.xp.highpoly import HighPolyService, RAW
from human3d.xp.highpoly_settings import HighPolySettings
from human3d.project import Photo
from human3d.xp.postxp_views import Similarity, register, ANCHORS
from human3d.xp.highpoly_photo import project, rasterize


class GeometryInspectorTests(unittest.TestCase):
    def setUp(self):
        self.cancel = Event()

    def test_structure_disconnected_nonmanifold_degenerate_and_invalid(self):
        v = np.array([[0,0,0],[1,0,0],[0,1,0],[0,-1,0],[0,0,1],
                      [3,0,0],[4,0,0],[3,1,0],[8,8,8],[np.nan,0,0]],float)
        f = np.array([[0,1,2],[1,0,3],[0,1,4],[5,6,7],[7,6,5],[0,0,1],[0,1,20],[0,1,9]],int)
        a,s = structural(v,f,self.cancel)
        self.assertEqual(s["components"],2)
        self.assertEqual(s["nonmanifold_edges"],1)
        self.assertEqual(s["duplicate_faces"],2)
        self.assertEqual(s["degenerate_triangles"],1)
        self.assertEqual(s["invalid_coordinates"],1)
        self.assertEqual(s["invalid_vertex_references"],1)
        self.assertEqual(s["unreferenced_vertices"],1)
        self.assertFalse(s["closed_oriented_edge_topology"])
        np.testing.assert_array_equal(np.flatnonzero(a["duplicate"]),[3,4])
        np.testing.assert_array_equal(np.flatnonzero(a["invalid_faces"]),[6,7])

    def test_intersection_narrow_phase_and_adjacent_overlap(self):
        v = np.array([[0,0,0],[2,0,0],[0,2,0],
                      [.5,.2,-1],[.5,.2,1],[.5,1.5,0],
                      [2,2,0],[.5,.5,0],
                      [1.8,1.8,0],[2.5,1.8,0],[1.8,2.5,0]],float)
        f = np.array([[0,1,2],[3,4,5],[1,6,2],[0,1,7],[8,9,10]],int)
        a,_ = structural(v,f,self.cancel)
        contacts,report = self_intersections(v,f,a,self.cancel)
        classified = {tuple(p):int(k) for p,k in zip(contacts["contact_pairs"],contacts["contact_kind"])}
        self.assertEqual(classified[(0,1)],1)
        self.assertEqual(classified[(0,3)],2)
        self.assertNotIn((0,2),classified)
        self.assertNotIn((0,4),classified)
        self.assertEqual(report["status"],"complete")
        self.assertTrue(contacts["self_intersections"][0])

    def test_shared_vertex_crossing_is_not_discarded(self):
        v = np.array([[0,0,0],[2,0,0],[0,2,0],[1,1,-1],[1,1,1]],float)
        f = np.array([[0,1,2],[0,3,4]])
        a,_ = structural(v,f,self.cancel)
        contacts,report = self_intersections(v,f,a,self.cancel)
        self.assertEqual(report["crossing_pairs"],1)

    def test_rigid_transform_and_known_anisotropic_deformation(self):
        before = np.array([[0,0,0],[1,0,0],[0,1,0]],float)
        faces = np.array([[0,1,2]])
        after = before @ np.diag([1,-1,-1]) + [1,2,3]
        a,_ = structural(after,faces,self.cancel)
        c,s = compare_native(before,after,faces,a,self.cancel)
        np.testing.assert_allclose(c["principal_stretches"],[[1,1]])
        np.testing.assert_allclose(c["area_ratio"],1)
        np.testing.assert_allclose(c["normal_rotation_degrees"],180)
        self.assertIn("not a triangle inversion",s["orientation_note"])
        after = before * [2,.5,1]
        a,_ = structural(after,faces,self.cancel)
        c,_ = compare_native(before,after,faces,a,self.cancel)
        np.testing.assert_allclose(c["principal_stretches"],[[2,.5]])
        np.testing.assert_allclose(c["area_ratio"],1)

    def test_camera_transform_and_pixel_center_roundtrip(self):
        rng = np.random.default_rng(7)
        target = rng.normal(size=(33,3))
        angle = .7
        r = np.array([[np.cos(angle),0,np.sin(angle)],[0,1,0],[-np.sin(angle),0,np.cos(angle)]])
        actual = Similarity(r,1.7,np.array([.2,-.4,.8]),0,4)
        support = actual.apply(target)
        region = next(name for name,ids in ANCHORS.items() if len(ids)>=3)
        fit = register(region,target,support)
        self.assertIsNotNone(fit)
        np.testing.assert_allclose(fit.apply(target),support,atol=1e-12)
        np.testing.assert_allclose(fit.inverse(support),target,atol=1e-12)
        delta = np.array([0,0,.2])
        np.testing.assert_allclose(fit.inverse(support+delta)-fit.inverse(support),
                                   np.broadcast_to(delta @ fit.rotation / fit.scale,target.shape),atol=1e-12)
        size=16
        points=np.array([[(-1+(i+.5)*2/size),1-(j+.5)*2/size,0] for i,j in [(0,0),(15,15),(3,7)]])
        np.testing.assert_allclose(project(points,size),[[0,0],[15,15],[3,7]])

    def test_persistence_reference_identity_stage_and_cancellation(self):
        with TemporaryDirectory() as work:
            folder=Path(work)
            service=HighPolyService(folder,None,"fixture",HighPolySettings(grid=128))
            service.results_directory.mkdir()
            photo=Photo(str(uuid4()),"a"*64,"test.png")
            v=np.array([[0,0,0],[1,0,0],[0,1,0]],np.float32)
            f=np.array([[0,1,2]],np.int32)
            raw=service.publish(photo,"raw",RAW,(v,f),{},[],None,None,0,self.cancel)
            after=v.copy()
            after[2]=after[1]
            result=service.publish(photo,"attempt","Final SuperMesh",(after,f),
                       dict(surface_application_method="blender_shrinkwrap",processing_stage="Final SuperMesh",
                            reference_result=raw.id),[],raw.id,None,0,self.cancel)
            all_results=service.results()
            inspect_artifact(raw,None,all_results,self.cancel)
            a,s,cache=inspect_artifact(result,raw,all_results,self.cancel)
            self.assertEqual(s["comparison"]["comparison"],"verified native identity")
            self.assertEqual(s["comparison"]["introduced_events"]["degenerate"],1)
            self.assertTrue(s["stage_trace"]["complete_analyzed_chain"])
            self.assertEqual(a["first_observed_degenerate"][0],1)
            self.assertTrue((cache/"structural.npz").is_file())
            with patch("human3d.xp.geometry_inspector.structural",side_effect=AssertionError("cache recomputed")):
                again,report,_=inspect_artifact(result,raw,service.results(),self.cancel)
            np.testing.assert_array_equal(a["displacement"],again["displacement"])
            cancelled=Event()
            cancelled.set()
            _,report,_=inspect_artifact(result,None,all_results,cancelled)
            self.assertEqual(report["status"],"cancelled")
            self.assertTrue((cache/"structural.npz").is_file())
            # Unrelated artifacts with identical face rows are not native correspondence.
            other=service.publish(photo,"another",RAW,(v,f),{},[],None,None,0,self.cancel)
            _,report,_=inspect_artifact(result,other,service.results(),self.cancel)
            self.assertEqual(report["comparison"]["comparison"],"unavailable")

    def test_dialog_native_colors_persistence_and_cleanup(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        from PySide6.QtWidgets import QApplication
        from human3d.xp.geometry_inspector_dialog import GeometryInspectorDialog
        app=QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            service=HighPolyService(Path(work),None,"fixture",HighPolySettings(grid=128))
            service.results_directory.mkdir()
            photo=Photo(str(uuid4()),"a"*64,"test.png")
            v=np.array([[0,0,0],[1,0,0],[0,1,0],[3,0,0],[4,0,0],[3,1,0]],np.float32)
            f=np.array([[0,1,2],[3,4,5]],np.int32)
            result=service.publish(photo,"attempt",RAW,(v,f),{},[],None,None,0,self.cancel)
            dialog=GeometryInspectorDialog(None,result,service.results())
            dialog.show()
            try:
                dialog.start_analysis()
                deadline=monotonic()+10
                while dialog.future is not None and monotonic()<deadline:
                    app.processEvents()
                    sleep(.01)
                self.assertIsNone(dialog.future)
                self.assertIsNotNone(dialog.canvas,dialog.report.toPlainText())
                dialog.mode.setCurrentText("Connected components")
                self.assertNotEqual(dialog.canvas.diagnostic_colors[0].tolist(),dialog.canvas.diagnostic_colors[1].tolist())
                dialog.mode.setCurrentText("Open boundaries")
                dialog.isolate.setChecked(True)
                self.assertEqual(len(dialog.canvas.faces),2)
                self.assertTrue((dialog.canvas.diagnostic_colors==[238,70,53]).all())
                dialog.mode.setCurrentText("Non-manifold geometry")
                self.assertEqual(len(dialog.canvas.faces),0)
            finally:
                dialog.close()
                app.processEvents()
            self.assertIsNone(dialog.canvas.pending)
            self.assertTrue((phase_location(result)[1]/"structural.npz").is_file())
