"""Run Generate Experimental through Qt with real CPU XP or a verified archive."""
import argparse
import json
from pathlib import Path
from time import perf_counter, sleep
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QFileDialog

from benchmark import import_reference
from human3d.empirical_desktop import EmpiricalWindow, configured_engines
from human3d.regional_xp.desktop_engine import ENGINE_ID
from human3d.reconstruction import sha_file
from human3d.runtime_feedback import ResourceSampler
from human3d.xp.backend import LocalPIFuHD
from human3d.xp.mesh import inspect, read_native
from human3d.vision import PoseLandmarker


def qualify(args):
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=True)
    app=QApplication([])
    provider=LocalPIFuHD(args.xp.resolve())
    window=EmpiricalWindow(configured_engines(args.runtime.resolve()),args.revision,
                           settings=QSettings(str(out/"state.ini"),QSettings.Format.IniFormat),
                           reopen=False,runtime_root=Path(__file__).resolve().parents[2],xp_backend=provider)
    window.show()
    sampler=ResourceSampler()
    peak=0

    def wait(predicate, maximum=900):
        nonlocal peak
        deadline=perf_counter()+maximum
        while not predicate():
            app.processEvents()
            _,rss,_=sampler.sample()
            peak=max(peak,rss or 0)
            sleep(.025)
            if perf_counter()>deadline:
                raise TimeoutError("Experimental desktop qualification timed out.")
        app.processEvents()

    wait(lambda:window.runtime_worker is None)
    window.attach(out/"project",create=True)
    window.ingest([args.photo.resolve()])
    assert window.photos.currentItem() is not None
    if args.archive_case:
        import_reference(args.archive_case,window.service.session,provider)
        imported=window.xp_service.results()[0]
        points,faces,_,metrics=inspect(*read_native(imported.file("native.obj")))
        preview=imported.directory/"preview.npz"
        np.savez_compressed(preview,vertices=points,faces=faces)
        metadata=imported.metadata
        metadata["diagnostics"]["metrics"]=metrics
        metadata["artifacts"]["preview.npz"]={"sha256":sha_file(preview),"bytes":preview.stat().st_size}
        (imported.directory/"result.json").write_text(json.dumps(metadata),encoding="utf-8")
        window.update_actions()
    if args.other_photo:
        window.ingest([args.other_photo.resolve()])
        session = window.service.session
        project = session.store.load()
        target, other = project.photos.photos
        detector = PoseLandmarker(args.runtime.resolve()/"pose.task", segmentation=True)
        for photo in (target, other):
            assert session.detect_photo(photo.id, detector) is not None
        window.attach(out/"project", create=False)
        after_reopen = window.service.session.store.load()
        assert {ref.photo_id for ref in after_reopen.observations} == {target.id, other.id}
        assert after_reopen.photos.target == target.id
    start=perf_counter()
    assert window.actions["Generate Experimental"].isEnabled(),window.runtime_issues
    window.actions["Generate Experimental"].trigger()
    assert window.worker
    previews=[]
    window.worker.progress.connect(lambda event: previews.append(event.stage) if event.outcome=="preview" else None)
    if args.cancel_after_fit:
        def cancel_on_preview(event):
            if event.outcome=="preview" and event.stage=="Deformation 1":
                window.actions["Cancel"].trigger()
        window.worker.progress.connect(cancel_on_preview)
    wait(lambda:window.worker is None)
    result=window.active_result
    assert result is not None,window.diagnostics.toPlainText()
    assert result.metadata["request"]["engine"]==ENGINE_ID
    assert result.metadata["status"]==("cancelled" if args.cancel_after_fit else "complete")
    record=result.metadata["diagnostics"]["metrics"]
    assert record["xp_reused"]==bool(args.archive_case)
    assert record["accepted_states"][-1]["iteration"]>0
    with np.load(result.file("preview.npz")) as preview:
        motion=np.linalg.norm(preview["canonical"]-preview["initial_posed"],axis=1)
        delta=float(motion[np.unique(preview["faces"])].max())
        max_with_locators=float(motion.max())
        assert delta > 0
        assert np.any(preview["initial_posed"] != preview["initial"])
        np.testing.assert_array_equal(preview["canonical"], preview["deformation_steps"][-1])
    assert window.canvas.isVisible(),window.status.text()
    posed_label = "Posed MakeHuman before deformation"
    assert previews.index("Registered XP") < previews.index(posed_label) < previews.index("Deformation 1")
    assert record["pose_adaptation"]["xp_depth_supported_landmarks"]
    for name in ("Initial MakeHuman","Raw XP","Registered XP",posed_label,"Deformation 1","Deformed MakeHuman"):
        window.pose.setCurrentText(name)
        app.processEvents()
        assert window.pose.currentText()==name
    if args.other_photo:
        assert window.service.session.store.load().observation(other.id) == after_reopen.observation(other.id)
        assert record["registration"]["method"] == "photo camera and XP crop", record["registration"]
    elapsed=perf_counter()-start
    for target,name in ((False,"Deformed MakeHuman"),(True,"Target Pose")):
        filename=out/("target.usd" if target else "canonical.usd")
        if filename.name not in result.metadata["artifacts"]:
            continue
        window.pose.setCurrentText(name)
        assert window.actions["Export 3D"].isEnabled(),window.result_label.text()
        with patch.object(QFileDialog,"getSaveFileName",return_value=(str(filename),"")):
            window.actions["Export 3D"].trigger()
        wait(lambda:window.export_worker is None)
        assert filename.is_file()
    evidence=out/"evidence.zip"
    window.service.export_evidence(result,evidence)
    with ZipFile(evidence) as archive:
        assert {"native-xp.obj","registration.npz","preview.npz","canonical.usd","diagnostics.json"} <= set(archive.namelist())
    (out/"qualification.json").write_text(json.dumps({"result":result.metadata,"previews":previews,
        "max_canonical_body_displacement_template_dm":delta,"max_displacement_including_locators_template_dm":max_with_locators,"desktop_seconds":elapsed,"peak_sampled_app_rss_bytes":peak},indent=2))
    window.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("runtime","xp","photo","output"):
        parser.add_argument(name,type=Path)
    parser.add_argument("revision")
    parser.add_argument("--archive-case",type=Path)
    parser.add_argument("--cancel-after-fit",action="store_true")
    parser.add_argument("--other-photo",type=Path)
    qualify(parser.parse_args())
