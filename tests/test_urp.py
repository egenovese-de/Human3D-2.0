"""Controlled URP0 tests. No claims about real-photo reconstruction quality."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest

import numpy as np
from PIL import Image

from human3d.session import Session
from human3d.urp.pipeline import NATIVE_STAGE, FINAL_STAGE, URPService, resolve_device
from human3d.urp.device import choose_device
from human3d.urp.worker import capture_normals, initial_batch
from human3d.xp.highpoly_settings import HighPolySettings
from human3d.xp.backend import Cancelled
from human3d.xp.highpoly import HighPolyService
from human3d.xp.highpoly_mesh import export


class Provider:
    label = "Controlled native fixture"

    def __init__(self):
        self.calls = 0

    def availability(self):
        return None

    def reconstruct(self, job, cancel, progress):
        self.calls += 1
        np.save(job / "native-vertices.npy", np.array(
            [[-.8, -.8, .1], [.8, -.8, .1], [0, .8, .1], [0, 0, .5]]))
        np.save(job / "native-faces.npy", np.array(
            [[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]], dtype=np.int32))
        Image.new("L", (64, 64), 255).save(job / "subject-mask.png")
        np.save(job / "native-normal-front.npy", np.zeros((1, 3, 8, 8), dtype=np.float32))
        return {"subject_isolation": {"crop_xyxy": [0, 0, 64, 64], "subject_xyxy": [0, 0, 64, 64]},
                "native_normals": {"front": {"artifact": "native-normal-front.npy",
                                             "shape": [1, 3, 8, 8]}}}


class URPTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        source = self.root / "source.png"
        Image.new("RGB", (64, 64)).save(source)
        project = Session(self.root / "project", create=True)
        project.ingest([str(source)])
        self.target, = project.store.load().photos.photos
        self.provider = Provider()
        self.base = HighPolyService(project.store.directory, self.provider, "test")
        self.service = URPService.from_highpoly(self.base, grid=128)

    def manifests(self):
        return [json.loads(p.read_text(encoding="utf-8"))
                for p in (self.base.directory / "urp-runs").glob("*/run.json")]

    def test_isolated_native_checkpoint_and_cache(self):
        first = self.service.generate(self.target, Event(), lambda _: None, native_only=True)
        second = self.service.generate(self.target, Event(), lambda _: None, native_only=True)
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.provider.calls, 1)
        self.assertEqual(first.metadata["stage"], NATIVE_STAGE)
        self.assertEqual(first.metadata["diagnostics"]["outcome"], "partial")
        self.assertEqual(self.base.results(), [])
        self.assertEqual(len(self.service.native.results()), 1)
        self.assertTrue(first.file("native-vertices.npy").is_file())
        self.assertTrue(first.file("subject-mask.png").is_file())
        self.assertTrue(first.file("native-normal-front.npy").is_file())
        out = self.root / "native.obj"
        export(first, out)
        self.assertEqual(sum(l.startswith("f ") for l in out.read_text().splitlines()), 4)
        records = self.manifests()
        self.assertEqual(len(records), 2)
        for record in records:
            self.assertEqual(record["status"], "partial_native_only")
            self.assertEqual(record["native_result"], first.id)
            self.assertEqual(record["context"]["effective_device"], "cpu")
            self.assertEqual(record["stages"][1]["status"], "partial_source_observations")
            self.assertEqual(record["evidence"]["views"][0]["mask"]["status"], "available")
            self.assertEqual(record["evidence"]["views"][0]["mask"]["foreground_pixels"], 4096)
            self.assertEqual(record["unimplemented"], [5, 6, 7, 8])
            self.assertEqual(record["registration"]["native_depth_gauge"], "unresolved")
            self.assertEqual(record["registration"]["native_to_target_pixel_edges"], [[32, 0, 0, 32], [0, -32, 0, 32]])
            self.assertFalse(record["registration"]["geometry_transfer_ready"])

    def test_explicit_gpu_never_silently_falls_back(self):
        self.assertEqual(resolve_device("AUTO"), "cpu")
        self.assertEqual(resolve_device("CPU"), "cpu")
        with self.assertRaises(RuntimeError):
            URPService.from_highpoly(self.base, requested_device="GPU").generate(
                self.target, Event(), lambda _: None)
        self.assertEqual(self.provider.calls, 0)
        record, = self.manifests()
        self.assertEqual(record["status"], "failed")

    def test_cancel_after_native_publication_keeps_native(self):
        cancel = Event()

        def progress(stage):
            if not isinstance(stage, str):
                cancel.set()

        with self.assertRaises(Cancelled):
            self.service.generate(self.target, cancel, progress)
        self.assertEqual(len(self.service.native.results()), 1)
        record, = self.manifests()
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["native_result"], self.service.native.results()[0].id)


class URPDesktopTests(unittest.TestCase):
    def test_cta_publishes_selectable_native_checkpoint(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from human3d.empirical_desktop import EmpiricalWindow
        from human3d.reconstruction import M6Engine

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as work:
            root = Path(work)
            settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
            settings.setValue("urp/grid", 128)
            provider = Provider()
            window = EmpiricalWindow({"m6": M6Engine(root / "makehuman", root / "pose.task")},
                                     "test", settings=settings, reopen=False, runtime_root=root,
                                     xp_backend=provider)
            try:
                window.attach(root / "project", create=True)
                source = root / "source.png"
                Image.new("RGB", (64, 64)).save(source)
                window.ingest([str(source)])
                self.assertTrue(window.actions["Generate Unified 3D"].isEnabled())
                window.actions["Generate Unified 3D"].trigger()
                deadline = monotonic() + 10
                while window.xp_worker is not None and monotonic() < deadline:
                    app.processEvents()
                    sleep(.01)
                self.assertIsNone(window.xp_worker)
                self.assertIsNotNone(window.active_result)
                self.assertEqual(window.active_result.metadata["stage"], FINAL_STAGE)
                self.assertEqual(len(window.urp_native_store.results()), 2)
                self.assertTrue(window.actions["Export 3D"].isEnabled())
                self.assertTrue(window.geometry_inspector.isEnabled())
                self.assertEqual(window.highpoly_service.results(), [])
                self.assertEqual(provider.calls, 1)
            finally:
                window.close()
                app.processEvents()


class URPDeviceTests(unittest.TestCase):
    def test_device_policy(self):
        for available in (False, True):
            self.assertEqual(choose_device("CPU", available), "cpu")
        self.assertEqual(choose_device("AUTO", False), "cpu")
        self.assertEqual(choose_device("AUTO", True), "cuda:0")
        self.assertEqual(choose_device("GPU", True), "cuda:0")
        with self.assertRaises(RuntimeError):
            choose_device("GPU", False)

    def test_worker_job_path_is_absolute_even_for_relative_project(self):
        from unittest.mock import patch
        from human3d.urp.device import DeviceProvider
        with TemporaryDirectory(dir=Path.cwd()) as work:
            folder = Path(work).resolve()
            job = folder / "project" / "attempt"
            job.mkdir(parents=True)
            relative = job.relative_to(Path.cwd().resolve())
            provider = DeviceProvider(folder, Path("python"), "cpu", {})
            def fake_worker(command, cancel, progress, *, cwd, log):
                self.assertEqual(Path(command[4]), job)
                self.assertEqual(cwd, job)
                self.assertEqual(log, job / "worker.log")
                (job / "backend.json").write_text(json.dumps({
                    "effective_device": "cpu", "timings_seconds": {}}), encoding="utf-8")
            with patch("human3d.urp.device.ASSETS", {}), patch("human3d.urp.device.run_worker", fake_worker):
                result = provider.reconstruct(relative, Event(), lambda _: None)
            self.assertEqual(result["effective_device"], "cpu")

    def test_initial_batch_does_not_change_requested_grid(self):
        settings = HighPolySettings(grid=1024)
        self.assertEqual(initial_batch(settings, 3 * 2**30), 4096)
        self.assertEqual(initial_batch(settings, 16 * 2**30, 2 * 2**30), 4096)
        self.assertEqual(initial_batch(settings, 16 * 2**30, 8 * 2**30), 8192)
        self.assertEqual(settings.grid, 1024)

    def test_native_normals_are_persisted_without_new_inference(self):
        from types import SimpleNamespace
        class Tensor:
            def __init__(self, value):
                self.value = value
            def detach(self):
                return self
            def cpu(self):
                return self
            def numpy(self):
                return self.value
        array = np.arange(48, dtype=np.float32).reshape(1, 3, 4, 4)
        model = SimpleNamespace(net=SimpleNamespace(netG=SimpleNamespace(nmlF=Tensor(array), nmlB=None)))
        with TemporaryDirectory() as work:
            folder = Path(work)
            records = capture_normals(model, folder)
            self.assertEqual(set(records), {"front"})
            np.testing.assert_array_equal(np.load(folder / records["front"]["artifact"]), array)
            self.assertEqual(records["front"]["correlation_group"], "PIFuHD target inference")


class URPEvidenceTests(unittest.TestCase):
    def test_mask_contour_and_negative_space_cache(self):
        from io import BytesIO
        from human3d.urp.evidence import EvidenceStore
        with TemporaryDirectory() as work:
            store = EvidenceStore(Path(work))
            mask = np.zeros((9, 12), dtype=np.uint8)
            mask[2:7, 2:4] = 255
            mask[2:7, 8:10] = 255
            stream = BytesIO()
            Image.fromarray(mask).save(stream, format="PNG")
            first = store.mask_geometry(stream.getvalue(), .5, {"source": "fixture"}, Event())
            self.assertEqual(first["cache"], "miss")
            self.assertEqual(first["foreground_pixels"], 20)
            self.assertEqual(first["negative_space_pixels"], 20)
            self.assertFalse(first["frame_contact"])
            path = store.directory / first["geometry_artifact"]
            with np.load(path, allow_pickle=False) as data:
                self.assertEqual(data["contour"].shape, (9, 12))
                self.assertFalse(data["negative_space"][0].any())
                self.assertTrue(data["negative_space"][3, 5])
            second = store.mask_geometry(stream.getvalue(), .5, {}, Event())
            self.assertEqual(second["cache"], "hit")
            self.assertEqual(first["geometry_sha256"], second["geometry_sha256"])
            path.write_bytes(b"corrupt")
            recovered = store.mask_geometry(stream.getvalue(), .5, {}, Event())
            self.assertEqual(recovered["cache"], "miss")
            self.assertEqual(recovered["negative_space_pixels"], 20)

    def test_pose_cache_and_provisional_support_association(self):
        from hashlib import sha256
        from io import BytesIO
        from types import SimpleNamespace
        from human3d.urp.evidence import EvidenceStore, associate_target_pose
        from human3d.vision import Landmark, SubjectEvidence
        with TemporaryDirectory() as work:
            root = Path(work)
            source = root / "photo.png"
            Image.new("RGB", (20, 10)).save(source)
            digest = sha256(source.read_bytes()).hexdigest()
            photo = SimpleNamespace(id="test", name="photo.png", digest=digest)
            model = root / "pose.task"
            model.write_bytes(b"fixture")
            model_digest = sha256(model.read_bytes()).hexdigest()
            pose = tuple(Landmark(.3, .4, .9, .8) for _ in range(33))
            other = tuple(Landmark(.85, .4, .9, .8) for _ in range(33))
            stream = BytesIO()
            Image.new("L", (20, 10), 255).save(stream, format="PNG")
            class Detector:
                calls = []
                def __init__(self, path, **options):
                    self.options = options
                def detect(self, path, requested):
                    self.calls.append(self.options)
                    return SubjectEvidence(digest, model_digest, (20, 10), (pose,),
                                           (stream.getvalue(),) if self.options["segmentation"] else ())
            store = EvidenceStore(root)
            a, detection = store.pose(photo, source, model, True, Event(), lambda _: None, factory=Detector)
            b, _ = store.pose(photo, source, model, True, Event(), lambda _: None, factory=Detector)
            self.assertEqual(a["pose"]["cache"], "miss")
            self.assertEqual(b["pose"]["cache"], "hit")
            self.assertEqual(len(Detector.calls), 1)
            support = store.support_mask(a, detection, Event())
            self.assertEqual(support["candidate"], 0)
            self.assertIn("unverified", support["association"])
            c, _ = store.pose(photo, source, model, False, Event(), lambda _: None, factory=Detector)
            self.assertEqual(c["pose"]["cache"], "miss")
            self.assertFalse(Detector.calls[-1]["segmentation"])
            multiple = SubjectEvidence(digest, model_digest, (20, 10), (pose, other))
            selection = associate_target_pose(multiple, {"subject_xyxy": [0, 0, 10, 10]})
            self.assertEqual(selection["candidate"], 0)
            self.assertEqual(store.support_mask(a, multiple, Event())["status"], "unassociated")
            ambiguous = associate_target_pose(multiple, {"subject_xyxy": [0, 0, 20, 10]})
            self.assertEqual(ambiguous["status"], "unassociated")


class URPRegistrationTests(unittest.TestCase):
    def test_native_crop_roundtrip(self):
        from human3d.urp.registration import native_projection, to_native_xy
        points = np.array([[-1., -1., 0.], [1., 1., 1.], [0., 0., .5]])
        crop = (-20, 15, 180, 215)
        transform = native_projection(crop)
        pixels = points @ transform[:, :3].T + transform[:, 3]
        np.testing.assert_allclose(to_native_xy(pixels, crop), points[:, :2])

    def test_global_camera_recovery_and_pose_residual(self):
        from scipy.spatial.transform import Rotation
        from human3d.urp.registration import fit_camera
        rng = np.random.default_rng(42)
        points = rng.normal(size=(33, 3)) * [.23, .7, .14]
        for yaw in (0, 35, 90, 150, 180):
            rotation = Rotation.from_euler("yxz", [yaw, 12, -7], degrees=True).as_matrix()
            pixels = 225 * points @ rotation[:2].T + [181, 98]
            result = fit_camera(points, pixels, np.ones(33))
            np.testing.assert_allclose(result["rotation"], rotation, atol=1e-9)
            self.assertAlmostEqual(result["scale"], 225)
            self.assertLess(result["weighted_rms"], 1e-9)
            self.assertIsNone(result["depth_translation"])
            self.assertFalse(result["metric_calibration"])
        pixels[15:17] += [90, -65]
        self.assertGreater(fit_camera(points, pixels, np.ones(33))["weighted_rms"], 10)
        with self.assertRaises(ValueError):
            fit_camera(points * [1, 1, 0], pixels, np.ones(33))


class URPUnifiedGeometryTests(unittest.TestCase):
    def test_shared_objective_recovers_supported_translation(self):
        from human3d.urp.anatomy import REGIONS
        from human3d.urp.geometry import ObjectiveSettings, UnifiedEvidenceModel, solve
        v=np.array([[0.,0.,0.],[1,0,0],[0,1,0],[0,0,1]])
        f=np.array([[0,2,1],[0,1,3],[1,2,3],[2,0,3]])
        n=len(v)
        groups=np.zeros(n,dtype=np.int16)
        membership=np.zeros((n,len(REGIONS)),dtype=np.float32)
        membership[:,0]=1
        direction=np.tile([0.,0.,1.],(n,1))
        evidence=UnifiedEvidenceModel(np.tile([.1,-.05],(n,1)),np.ones(n),
            v+[0,0,.2],direction,np.ones(n),membership,groups,
            np.zeros_like(v),np.zeros(n),np.ones(n,bool),{})
        settings=ObjectiveSettings(native=.25,photo=1,anatomy=1,continuity=.8,detail=0)
        result=solve(v,f,evidence,settings,Event())
        np.testing.assert_allclose(result.final_delta,np.tile([.08,-.04,.16],(n,1)),atol=1e-8)
        np.testing.assert_array_equal(result.faces,f)
        self.assertTrue(result.diagnostics["converged"])
        self.assertLess(sum(result.diagnostics["energies"]["detail"].values()),
                        sum(result.diagnostics["energies"]["native"].values()))

    def test_normal_constraint_is_constructive_not_depth_raster(self):
        from human3d.urp.anatomy import REGIONS
        from human3d.urp.geometry import ObjectiveSettings, UnifiedEvidenceModel, solve
        v=np.array([[0.,0.,.1],[1,0,-.1],[0,1,.1],[1,1,-.1]])
        f=np.array([[0,1,2],[1,3,2]])
        n=len(v)
        membership=np.zeros((n,len(REGIONS)),dtype=np.float32)
        membership[:,-1]=1
        evidence=UnifiedEvidenceModel(np.zeros((n,2)),np.zeros(n),v.copy(),np.zeros_like(v),
            np.zeros(n),membership,np.full(n,len(REGIONS)-1),np.tile([0,0,1.],(n,1)),
            np.ones(n),np.ones(n,bool),{})
        result=solve(v,f,evidence,ObjectiveSettings(native=.1,photo=0,anatomy=0,continuity=.1,detail=1),Event())
        self.assertLess(np.ptp(result.vertices[:,2]),np.ptp(v[:,2]))
        self.assertGreater(result.diagnostics["normal_edge_constraints"],0)
        self.assertTrue(result.diagnostics["converged"])

    def test_topology_removes_only_degenerate_duplicate_and_disconnected_fan(self):
        from human3d.urp.topology import complete
        v=np.array([[0.,0.,0.],[1,0,0],[0,1,0],[0,0,1],[-1,0,0],[0,-1,0],[0,0,-1]])
        f=np.array([[0,2,1],[0,1,3],[1,2,3],[2,0,3],[0,4,5],[0,6,4],[4,6,5],[0,5,6],[0,0,1],[0,2,1]])
        points,faces,source,face_source,report=complete(v,f,Event())
        self.assertEqual(len(faces),8)
        self.assertEqual(report["zero_area_or_repeated_removed"],1)
        self.assertEqual(report["duplicate_faces_removed"],1)
        self.assertEqual(report["disconnected_vertex_fans_split"],1)
        self.assertEqual(len(points),8)
        np.testing.assert_array_equal(points,v[source])
        np.testing.assert_array_equal(source[faces],f[face_source])
        self.assertFalse(set(faces[:4].ravel())&set(faces[4:].ravel()))

    def test_full_run_persists_checkpoint_and_usdz_without_decimation(self):
        from human3d.urp.experiments import load_run
        from human3d.urp.publication import export_urp
        import subprocess, sys
        with TemporaryDirectory() as work:
            root=Path(work)
            source=root/"source.png"
            Image.new("RGB",(64,64)).save(source)
            project=Session(root/"project",create=True)
            project.ingest([str(source)])
            target,=project.store.load().photos.photos
            provider=Provider()
            base=HighPolyService(project.store.directory,provider,"test")
            result=URPService.from_highpoly(base,grid=128).generate(target,Event(),lambda _:None)
            self.assertEqual(result.metadata["stage"],FINAL_STAGE)
            run=result.metadata["diagnostics"]["run_id"]
            manifest,raw,v,f,ev,observation,load=load_run(project.store.directory,run)
            self.assertEqual(manifest["final_result"],result.id)
            self.assertEqual(manifest["stages"][-1]["status"],"published")
            self.assertEqual(manifest["anatomy"]["status"],"unavailable")
            self.assertEqual(load("geometry-checkpoints.npz")["final_delta"].shape,v.shape)
            self.assertEqual(provider.calls,1)
            path=root/"body.usdz"
            export_urp(result,path)
            # OpenUSD can retain an archive file mapping for the lifetime
            # of the interpreter on Windows. Inspect in a disposable process.
            probe = "from pxr import Usd,UsdGeom; import sys; s=Usd.Stage.Open(sys.argv[1]); m=UsdGeom.Mesh(s.GetDefaultPrim()); print(len(m.GetPointsAttr().Get()),len(m.GetFaceVertexCountsAttr().Get()))"
            receipt=subprocess.check_output([sys.executable,"-c",probe,str(path)],text=True)
            self.assertEqual(receipt.strip(),f"{len(v)} {len(f)}")


class URPPriorityRegressionTests(unittest.TestCase):
    def test_surface_membership_does_not_prefer_large_torso(self):
        from human3d.urp.anatomy import REGIONS, AnatomicalRepresentation, correspondence
        # Three nearby but separated surfaces: two smaller limb regions and a
        # large torso. The semantic assignment must follow the actual skin.
        torso=np.array([[-.24,-.3,0],[.24,-.3,0],[.24,.3,0],[-.24,.3,0]])
        arm=np.array([[.32,-.1,0],[.38,-.1,0],[.38,.1,0],[.32,.1,0]])
        hand=arm+[-.7,0,0]
        v=np.vstack((torso,arm,hand))
        f=np.vstack([np.array([[0,1,2],[0,2,3]])+k for k in (0,4,8)])
        m=np.zeros((len(v),len(REGIONS)),np.float32)
        groups=[REGIONS.index(k) for k in ("thorax","left forearm/hand","right forearm/hand")]
        for i,k in enumerate(groups):
            m[i*4:(i+1)*4,k]=1
        prior=AnatomicalRepresentation(v,f,m,(),{})
        _,_,confidence,weights,assigned=correspondence(v+[0,0,.005],f,prior,Event())
        np.testing.assert_array_equal(assigned,np.repeat(groups,4))
        np.testing.assert_allclose(weights.sum(1),1,atol=1e-6)
        self.assertTrue((confidence>0).all())

    def test_radial_constraints_are_independent_of_native_radius(self):
        from human3d.urp.anatomy import REGIONS, AnatomicalRepresentation, volumetric_constraints
        from human3d.urp.geometry import ObjectiveSettings, UnifiedEvidenceModel, solve
        group=REGIONS.index("left thigh")
        a=np.arange(32)*2*np.pi/32
        ring=np.column_stack((.2*np.cos(a),np.zeros(len(a)),.2*np.sin(a)))
        points=np.vstack([ring+[0,y,0] for y in np.linspace(-.4,.4,9)])
        faces=[]
        for k in range(8):
            for i in range(32):
                u=k*32+i;v=k*32+(i+1)%32
                faces.extend(((u,v,v+32),(u,v+32,u+32)))
        f=np.asarray(faces)
        n=len(points)
        m=np.zeros((n,len(REGIONS)),np.float32);m[:,group]=1
        prior=AnatomicalRepresentation(points,f,m,((group,np.array([[0,-.4,0],[0,.4,0]])),),{})
        raw=points*[.6,1,.6]
        groups=np.full(n,group)
        direction,offset,weight,summary=volumetric_constraints(raw,prior,groups,Event())
        np.testing.assert_allclose(offset,.08,atol=1e-8)
        self.assertGreater(summary["left thigh"]["supported_vertices"],0)
        ev=UnifiedEvidenceModel(np.zeros((n,2)),np.zeros(n),raw,np.zeros_like(raw),
            np.zeros(n),m,groups,np.zeros_like(raw),np.zeros(n),np.zeros(n,bool),{},
            direction,offset,weight)
        result=solve(raw,f,ev,ObjectiveSettings(native=.1,photo=0,anatomy=0,continuity=.1,detail=0,volume=1),Event())
        self.assertGreater(np.mean(np.linalg.norm(result.vertices[:,[0,2]],axis=1)),.17)

    def test_area_length_normalization_and_fixed_native_anchor(self):
        from human3d.urp.anatomy import REGIONS
        from human3d.urp.geometry import ObjectiveSettings, UnifiedEvidenceModel, Objective, solve
        v=np.array([[0.,0.,0.],[1,0,0],[0,1,0],[1,1,0]])
        f=np.array([[0,1,2],[1,3,2]])
        n=len(v);m=np.zeros((n,len(REGIONS)),np.float32);m[:,-1]=1
        current=v+[.1,0,0]
        ev=UnifiedEvidenceModel(np.zeros((n,2)),np.zeros(n),current,np.zeros_like(v),
            np.zeros(n),m,np.full(n,len(REGIONS)-1),np.zeros_like(v),np.zeros(n),np.zeros(n,bool),{})
        settings=ObjectiveSettings()
        op=Objective(current,f,ev,settings,Event(),anchor=v)
        self.assertGreater(op.energy(np.zeros_like(v))["native"],0)
        result=solve(current,f,ev,settings,Event(),anchor=v,hierarchy=False)
        np.testing.assert_allclose(result.vertices,v,atol=1e-8)

    def test_posterior_normal_calibration_and_reuse(self):
        from human3d.urp.visibility import TargetEvidence,calibrated_normals
        from human3d.xp.highpoly_photo import rasterize
        size=96
        a=np.linspace(-.7,.7,15)
        x,y=np.meshgrid(a,a)
        xy=np.column_stack((x.ravel(),y.ravel()))
        front=np.column_stack((xy,.3+.15*xy[:,0]+.12*xy[:,1]))
        back=np.column_stack((xy,-.3+.15*xy[:,0]+.12*xy[:,1]))
        n=len(xy)
        f=[]
        for i in range(14):
            for j in range(14):
                k=i*15+j;f.extend(((k,k+1,k+15),(k+1,k+16,k+15)))
        f=np.asarray(f)
        points=np.vstack((front,back));faces=np.vstack((f,f[:,::-1]+n))
        cancel=Event()
        fd=rasterize(points,faces,size,cancel)
        bd=-rasterize(points*[1,1,-1],faces,size,cancel)
        mask=np.isfinite(fd)
        forward=np.array([-.15,-.12,1.]);forward/=np.linalg.norm(forward)
        rear=-forward
        # Deliberately encode rear Z with opposite sign.
        frontmap=np.broadcast_to(forward,(size,size,3)).copy()
        backmap=np.broadcast_to(rear*[1,1,-1],(size,size,3)).copy()
        ev=TargetEvidence(size,mask.astype(float),np.ones_like(mask),mask,fd,bd,frontmap,
                          (0,0,size,size),128,backmap)
        _,weight,sides,cal=calibrated_normals(points,faces,ev,cancel)
        self.assertEqual(cal["back"]["status"],"compatible")
        self.assertGreater((sides==2).sum(),32)
        self.assertLessEqual(weight[sides==2].max(),.25)
        _,_,second,again=calibrated_normals(points,faces,ev,cancel,calibration=cal)
        np.testing.assert_array_equal(sides,second)
        self.assertTrue(again["back"]["calibration_reused"])

    def test_prior_publication_is_separately_selectable(self):
        from human3d.urp.pipeline import PRIOR_STAGE
        from human3d.urp.anatomy import REGIONS, AnatomicalRepresentation
        from human3d.xp.postxp_artifacts import entries_for
        from unittest.mock import patch
        with TemporaryDirectory() as work:
            root=Path(work);source=root/"source.png"
            Image.new("RGB",(64,64)).save(source)
            project=Session(root/"project",create=True)
            project.ingest([str(source)])
            target,=project.store.load().photos.photos
            provider=Provider()
            base=HighPolyService(project.store.directory,provider,"test")
            v=np.array([[-.6,-.6,.1],[.6,-.6,.1],[0,.6,.1],[0,0,.4]])
            f=np.array([[0,1,2],[0,3,1],[1,3,2],[2,3,0]])
            m=np.zeros((4,len(REGIONS)),np.float32);m[:,0]=1
            prior=AnatomicalRepresentation(v,f,m,(),{"articulated_cameras":{},"fallback":None})
            service=URPService.from_highpoly(base,grid=128)
            with patch("human3d.urp.pipeline.fit_prior",return_value=prior):
                final=service.generate(target,Event(),lambda _:None)
            results=service.native.results()
            self.assertEqual(len(results),3)
            stages={row["stage"] for row,_ in entries_for(base.directory,results,final)}
            self.assertEqual(stages,{NATIVE_STAGE,PRIOR_STAGE,FINAL_STAGE})
            info=final.metadata["diagnostics"]
            manifest=json.loads((base.directory/info["run_manifest"]).read_text())
            self.assertGreaterEqual(final.metadata["duration_seconds"],manifest["stages"][2]["seconds"])
            self.assertEqual(manifest["algorithm_revision"],"URP-regional-recovery-v1")
            self.assertIn("final-fused-evidence.npz",manifest["run_artifacts"])
            self.assertGreaterEqual(manifest["reconstruction"]["outer_iterations"],1)




class URPStructuralRecoveryTests(unittest.TestCase):
    def test_scaffold_and_real_atlas_from_native_geometry_without_template(self):
        from human3d.urp.anatomy import fit_prior,StructuralReference
        from human3d.urp.visibility import TargetEvidence
        from human3d.xp.highpoly_photo import rasterize
        # Open torso shell with continuously varying subject radii.
        # Synthetic geometry, actual bundled structural atlas.
        a=np.arange(48)*2*np.pi/48
        y=np.linspace(-.48,.5,32)
        v=np.vstack([np.column_stack((.26*(1+.1*np.cos(5*h))*np.cos(a),
                       np.full(len(a),h),.18*np.sin(a))) for h in y])
        f=[]
        for k in range(len(y)-1):
            for i in range(len(a)):
                u=k*len(a)+i;w=k*len(a)+(i+1)%len(a)
                f.extend(((u,w,w+len(a)),(u,w+len(a),u+len(a))))
        f=np.asarray(f)
        joints=np.full((33,3),np.nan)
        joints[[11,12,23,24]]=[[.22,.39,0],[-.22,.39,0],[.17,-.28,0],[-.17,-.28,0]]
        pose={"status":"provisional","learned_joints_xyz":[row.tolist() if np.isfinite(row).all() else None for row in joints],
              "observed_native_xy":[row[:2].tolist() if np.isfinite(row).all() else None for row in joints],
              "fit":{"correspondence_ids":[11,12,23,24]}}
        cancel=Event();size=128
        front=rasterize(v,f,size,cancel)
        back=-rasterize(v*[1,1,-1],f,size,cancel)
        mask=np.isfinite(front)
        target=TargetEvidence(size,mask.astype(float),np.ones_like(mask),mask,front,back,None,
                              (0,0,size,size),128)
        prior=fit_prior(v,f,{"target_pose":pose},target,cancel,lambda _:None)
        self.assertEqual(set(prior.atlas),{"structural","soft tissue"})
        self.assertEqual(len(np.unique(prior.atlas["structural"][1])),9)
        self.assertEqual(len(np.unique(prior.atlas["soft tissue"][1])),4)
        self.assertTrue(all(any(s.name==name and s.profile is not None for s in prior.structures)
                            for name in ("thorax","abdomen","pelvis")))
        with TemporaryDirectory() as work:
            path=Path(work)/"scaffold.npz"
            prior.persist(path)
            with np.load(path,allow_pickle=False) as data:
                restored=StructuralReference.restore(data,prior.metadata)
            np.testing.assert_array_equal(restored.native_groups,prior.native_groups)
            for original,replayed in zip(prior.structures,restored.structures):
                if original.profile:
                    np.testing.assert_array_equal(original.profile.radii,replayed.profile.radii)

        from human3d.urp.geometry import fuse
        evidence=fuse(v,f,target,prior,cancel,local=True)
        self.assertEqual(evidence.metadata["surface_attraction"],"none")
        self.assertFalse(evidence.anatomy_weight.any())
        self.assertIsNotNone(evidence.local_active)

    def test_local_solver_preserves_protected_geometry_exactly(self):
        from human3d.urp.anatomy import REGIONS
        from human3d.urp.geometry import ObjectiveSettings, UnifiedEvidenceModel, solve
        v=np.array([[0.,0.,0.],[1,0,0],[0,1,0],[1,1,0]])
        f=np.array([[0,1,2],[1,3,2]])
        m=np.zeros((4,len(REGIONS)),np.float32);m[:,-1]=1
        active=np.array([True,False,False,False])
        ev=UnifiedEvidenceModel(np.tile([.1,0.],(4,1)),np.ones(4),
            v,np.zeros_like(v),np.zeros(4),m,np.full(4,len(REGIONS)-1),
            np.zeros_like(v),np.zeros(4),np.zeros(4,bool),{},local_active=active)
        r=solve(v,f,ev,ObjectiveSettings(),Event())
        np.testing.assert_array_equal(r.vertices[~active],v[~active])
        self.assertGreater(r.vertices[0,0],0)
        ev.local_active[:]=False
        r=solve(v,f,ev,ObjectiveSettings(),Event())
        np.testing.assert_array_equal(r.vertices,v)

    def test_structural_profile_needs_local_evidence(self):
        from human3d.urp.anatomy import StructuralReference,profile_constraints
        from human3d.xp.age import Structure
        from human3d.xp.age_profiles import Profile,STATIONS,ANGLES
        stations=np.linspace(-.5,.5,STATIONS)
        profile=Profile(stations,np.zeros((STATIONS,2)),np.full((STATIONS,ANGLES),.2),
            np.full((STATIONS,ANGLES),20),np.array([-.5,.5]),np.full((4,2),np.nan))
        structure=Structure("thorax",np.zeros(3),np.eye(3)[[1,0,2]],
            np.array([.5,.2,.2]),np.array([0,-.5,0]),np.array([0,.5,0]),False,1.,profile,True)
        v=np.array([[.2,0,0],[.4,0,0],[.2,.4,0]])
        prior=StructuralReference(v,np.array([[0,1,2]]),(structure,),np.zeros(3,int),
                                  np.zeros((33,3)),{}, {})
        photo=np.array([[0.,0.],[-.1,0.],[0.,0.]])
        zeros=np.zeros(3)
        _,_,w,*_=profile_constraints(v,prior,photo,zeros,np.zeros_like(v),zeros,Event())
        self.assertFalse(w.any())
        direction,offset,w,*_=profile_constraints(v,prior,photo,np.ones(3),np.zeros_like(v),zeros,Event())
        self.assertGreater(w[1],0)
        self.assertLess(offset[1],0)
        self.assertEqual(w[0],0)


class URPMultiviewTests(unittest.TestCase):
    def test_independent_rear_surface_drives_posterior_not_target_front(self):
        from human3d.urp.multiview import prepare_support,constraints
        from human3d.urp.geometry import fuse,solve,ObjectiveSettings
        from human3d.urp.visibility import TargetEvidence
        from human3d.xp.highpoly_photo import rasterize
        # Closed asymmetric ellipsoid triangulated with outward winding.
        from scipy.spatial import ConvexHull
        a=np.arange(64)*2*np.pi/64
        phi=np.linspace(.05,np.pi-.05,40)
        v=np.vstack([np.column_stack((.3*np.sin(h)*np.cos(a),
                     np.full(len(a),.8*np.cos(h)),.18*np.sin(h)*np.sin(a))) for h in phi])
        v=np.vstack((v,[0,.8,0],[0,-.8,0]))
        f=ConvexHull(v).simplices.copy()
        tri=v[f]
        reverse=np.einsum("ij,ij->i",np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0]),tri.mean(1))<0
        f[reverse]=f[reverse][:,::-1]
        rotation=np.diag([-1.,1.,-1.])
        source=v@rotation.T
        # This rear photo supplies an additional posterior bulge.
        source[:,2]+=.055*np.exp(-((source[:,0]/.2)**2+((source[:,1]+.12)/.35)**2))*(source[:,2]>0)
        joints=np.full((33,3),np.nan)
        joints[[11,12,23,24]]=[[.20,.38,0],[-.20,.38,0],[.17,-.35,0],[-.17,-.35,0]]
        sj=joints@rotation.T
        cancel=Event();size=128
        def target(mesh):
            front=rasterize(mesh,f,size,cancel)
            back=-rasterize(mesh*[1,1,-1],f,size,cancel)
            mask=np.isfinite(front)
            return TargetEvidence(size,mask.astype(float),np.ones_like(mask),mask,front,back,None,
                (0,0,size,size),128)
        te=target(v);se=target(source)
        support=prepare_support(joints,sj,se,"rear","native-rear")
        np.testing.assert_allclose(support.rotation,rotation,atol=1e-12)
        self.assertAlmostEqual(np.linalg.det(support.rotation),1.)
        matrix,rhs,constant,weight,owner,report=constraints(v,f,te,(support,),cancel)
        self.assertGreater(report[0]["posterior_vertices"],100)
        self.assertGreater(np.count_nonzero(weight),100)
        self.assertFalse(weight[v[:,2]>.12].any())
        self.assertLess(float(rhs[:,2].sum()),0)
        ev=fuse(v,f,te,None,cancel,local=True,supporting=(support,))
        self.assertGreater(ev.metadata["support_vertices"],100)
        corrected=solve(v,f,ev,ObjectiveSettings(detail=0,photo=0),cancel)
        rear=(v[:,2]<-.12)&(abs(v[:,1])<.3)&(abs(v[:,0])<.15)
        self.assertLess(float(np.mean(corrected.final_delta[rear,2])),-.005)
        np.testing.assert_array_equal(corrected.vertices[~ev.local_active],v[~ev.local_active])
        np.testing.assert_allclose(corrected.vertices[v[:,2]>.12],v[v[:,2]>.12],atol=1e-10)
        with TemporaryDirectory() as work:
            path=Path(work)/"support.npz"
            support.persist(path)
            from human3d.urp.multiview import SupportView
            with np.load(path,allow_pickle=False) as data:
                replay=SupportView.restore(data,support.metadata)
            np.testing.assert_allclose(replay.rotation,support.rotation)
            np.testing.assert_array_equal(replay.evidence.front,support.evidence.front)

    def test_every_distinct_support_is_reconstructed_and_cache_reused(self):
        from unittest.mock import patch
        with TemporaryDirectory() as work:
            root=Path(work);a=root/"a.png";b=root/"b.png"
            Image.new("RGB",(64,64),"white").save(a)
            Image.new("RGB",(64,64),"black").save(b)
            project=Session(root/"project",create=True)
            project.ingest([str(a),str(b)])
            photos=project.store.load().photos.photos
            provider=Provider()
            base=HighPolyService(project.store.directory,provider,"test")
            service=URPService.from_highpoly(base,grid=128,supporting=(photos[1],))
            # With no pose model the independent reconstruction must still
            # occur; transfer must be explicitly unavailable, not fabricated.
            first=service.generate(photos[0],Event(),lambda _:None)
            self.assertEqual(provider.calls,2)
            manifest=json.loads((base.directory/first.metadata["diagnostics"]["run_manifest"]).read_text())
            self.assertEqual(manifest["support_native_results"][photos[1].digest]["status"],"available")
            self.assertEqual(manifest["support_surfaces"][0]["status"],"unavailable")
            self.assertIn("support_"+photos[1].digest[:12],manifest["warnings"])
            service.generate(photos[0],Event(),lambda _:None)
            self.assertEqual(provider.calls,2)


    def test_direct_registered_support_is_used_by_production_orchestrator(self):
        from unittest.mock import patch
        from scipy.spatial import ConvexHull
        from human3d.urp.geometry import ObjectiveSettings
        from human3d.xp.highpoly_photo import rasterize
        from human3d.xp.postxp_artifacts import entries_for
        a=np.arange(48)*2*np.pi/48
        phi=np.linspace(.05,np.pi-.05,24)
        vertices=np.vstack([np.column_stack((.31*np.sin(h)*np.cos(a),
                       np.full(len(a),.8*np.cos(h)),.18*np.sin(h)*np.sin(a))) for h in phi])
        vertices=np.vstack((vertices,[0,.8,0],[0,-.8,0]))
        faces=ConvexHull(vertices).simplices.copy()
        tri=vertices[faces]
        reverse=np.einsum("ij,ij->i",np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0]),tri.mean(1))<0
        faces[reverse]=faces[reverse][:,::-1]
        rotation=np.diag([-1.,1.,-1.])
        source=vertices@rotation.T
        source[:,2]+=.055*np.exp(-((source[:,0]/.2)**2+((source[:,1]+.12)/.35)**2))*(source[:,2]>0)
        joints=np.full((33,3),np.nan)
        joints[[11,12,23,24]]=[[.18,.38,0],[-.18,.38,0],[.17,-.35,0],[-.17,-.35,0]]
        cancel=Event()
        class MeshProvider(Provider):
            def reconstruct(self,job,cancel,progress):
                self.calls+=1
                mesh=vertices if self.calls==1 else source
                np.save(job/"native-vertices.npy",mesh)
                np.save(job/"native-faces.npy",faces)
                mask=np.isfinite(rasterize(mesh,faces,128,cancel))
                Image.fromarray(mask.astype(np.uint8)*255).save(job/"subject-mask.png")
                return {"subject_isolation":{"crop_xyxy":[0,0,128,128],
                    "subject_xyxy":[0,0,128,128],"source_wh":[128,128]}}
        def pose_record(j):
            return {"status":"provisional","learned_joints_xyz":[row.tolist() if np.isfinite(row).all() else None for row in j],
                "observed_native_xy":[row[:2].tolist() if np.isfinite(row).all() else None for row in j],
                "fit":{"correspondence_ids":[11,12,23,24]}}
        with TemporaryDirectory() as work:
            root=Path(work);a=root/"front.png";b=root/"rear.png"
            Image.new("RGB",(128,128),"white").save(a)
            Image.new("RGB",(128,128),"black").save(b)
            project=Session(root/"project",create=True)
            project.ingest([str(a),str(b)])
            photos=project.store.load().photos.photos
            provider=MeshProvider()
            base=HighPolyService(project.store.directory,provider,"test")
            service=URPService.from_highpoly(base,grid=128,supporting=(photos[1],),
                objective=ObjectiveSettings(photo=0,detail=0,outer_iterations=1))
            # Inject pose observations only; use the actual native cache,
            # source depth raster, anatomical placement, solver and export.
            def register(store,views,cancel):
                j=joints if views[0]["photo_digest"]==photos[0].digest else joints@rotation.T
                return {"target_pose":pose_record(j),"supporting":[{"photo_digest":v["photo_digest"]} for v in views[1:]],
                        "geometry_transfer_ready":False}
            with patch("human3d.urp.pipeline.register_views",side_effect=register):
                result=service.generate(photos[0],cancel,lambda _:None)
            manifest=json.loads((base.directory/result.metadata["diagnostics"]["run_manifest"]).read_text())
            self.assertEqual(provider.calls,2)
            self.assertEqual(manifest["support_surfaces"][0]["status"],"contributed")
            self.assertGreater(manifest["support_effect"]["initial_supported_vertices"],50)
            self.assertGreater(manifest["reconstruction"]["multiview"]["effect"]["changed_vertices"],50)
            self.assertTrue(manifest["reconstruction"]["protected_vertices_unchanged"])
            stages={row["stage"] for row,_ in entries_for(base.directory,service.native.results(),result)}
            self.assertIn("URP Registered Support",stages)
            self.assertLess(manifest["reconstruction"]["multiview"]["effect"]["fixed_initial_ray_rms_after"],
                            manifest["reconstruction"]["multiview"]["effect"]["fixed_initial_ray_rms_before"])
