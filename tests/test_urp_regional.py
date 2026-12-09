"""Original chart parity and real mixed-triangle URP assembly regressions.

Synthetic geometry and injected photographic normals/poses; no real-photo
quality or actual-model inference is claimed by this test.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image
from human3d.session import Session
from human3d.xp.highpoly import HighPolyService
from human3d.xp.postxp import PostXPSettings
from human3d.xp.postxp_replace import layers,solve_chart
from human3d.xp.postxp_artifacts import entries_for,INDEPENDENT
from human3d.urp.geometry import ObjectiveSettings
from human3d.urp.pipeline import URPService,FINAL_STAGE,NATIVE_FUSION_STAGE
from human3d.urp.regional import source_mask

def shell():
    side=9
    axis=np.linspace(-.68,.68,side)
    x,y=np.meshgrid(axis,axis)
    xy=np.column_stack((x.ravel(),y.ravel()))
    n=len(xy)
    v=np.concatenate((np.column_stack((xy,np.full(n,.22))),
                      np.column_stack((xy,np.full(n,-.22))))).astype(np.float32)
    f=[]
    for row in range(side-1):
        for col in range(side-1):
            a=row*side+col;b,c,d=a+1,a+side,a+side+1
            f.extend(((a,b,d),(a,d,c),(a+n,d+n,b+n),(a+n,c+n,d+n)))
    border=(list(range(side))+list(range(2*side-1,side**2,side))+
            list(range(side**2-2,side**2-side-1,-1))+list(range(side**2-2*side,0,-side)))
    for a,b in zip(border,border[1:]+border[:1]):
        f.extend(((b,a,a+n),(b,a+n,b+n)))
    return v,np.asarray(f,np.int32)

class Provider:
    label="Injected independent photographic surface fixture"
    def __init__(self):
        self.calls=0
    def availability(self):
        return None
    def reconstruct(self,job,cancel,progress):
        self.calls+=1
        v,f=shell()
        if self.calls==2:
            v=v*np.array([-1.,1.,-1.])
            v[v[:,2]>0,2]+=.04
        np.save(job/"native-vertices.npy",v)
        np.save(job/"native-faces.npy",f)
        mask=np.zeros((80,80),np.uint8);mask[15:65,15:65]=255
        Image.fromarray(mask).save(job/"subject-mask.png")
        n=np.broadcast_to(np.array([.32,.12,1.],np.float32),(32,32,3)).copy()
        n[...,0]+=np.linspace(-.3,.3,32)
        if self.calls==2:
            n[...,0]*=-1
            n[...,1]=-.22
        np.save(job/"front.npy",np.moveaxis(n,-1,0)[None])
        return {"subject_isolation":{"crop_xyxy":[0,0,80,80],"source_wh":[80,80],
                    "subject_xyxy":[0,0,80,80],"mask_threshold":.5},
                "native_normals":{"front":{"artifact":"front.npy","shape":[1,3,32,32]}}}

class URPRegionalRecoveryTests(unittest.TestCase):
    def exercise(self,multi):
        cancel=Event()
        options=PostXPSettings(resolution=32,weights=(400.,))
        rotation=np.diag([-1.,1.,-1.])
        joints=np.full((33,3),np.nan)
        joints[[11,12,23,24]]=[[-.42,.48,0],[.42,.48,0],[-.40,-.48,0],[.40,-.48,0]]
        def pose_record(j):
            return {"status":"provisional","learned_joints_xyz":[row.tolist() if np.isfinite(row).all() else None for row in j],
                "observed_native_xy":[row[:2].tolist() if np.isfinite(row).all() else None for row in j],
                "fit":{"correspondence_ids":[11,12,23,24]}}
        with TemporaryDirectory() as work:
            root=Path(work);a=root/"front.png";b=root/"rear.png"
            Image.new("RGB",(80,80),"white").save(a)
            Image.new("RGB",(80,80),"black").save(b)
            project=Session(root/"project",create=True)
            project.ingest([str(a),str(b)] if multi else [str(a)])
            photos=project.store.load().photos.photos
            target=photos[0];supporting=tuple(photos[1:])
            provider=Provider()
            base=HighPolyService(project.store.directory,provider,"test")
            service=URPService.from_highpoly(base,grid=128,supporting=supporting,regional=options,
                objective=ObjectiveSettings(photo=0,detail=0,anatomy=0,volume=0,multiview=0,outer_iterations=1))
            def register(store,views,cancel):
                j=joints if views[0]["photo_digest"]==target.digest else joints@rotation.T
                return {"target_pose":pose_record(j),"supporting":[{"photo_digest":v["photo_digest"]} for v in views[1:]],
                        "geometry_transfer_ready":False}
            def xy(store,view,crop):
                return (joints if view["photo_digest"]==target.digest else joints@rotation.T)[:,:2]
            with (patch("human3d.urp.pipeline.register_views",side_effect=register),
                  patch("human3d.urp.regional.source_pose",side_effect=xy)):
                result=service.generate(target,cancel,lambda _:None)
            self.assertEqual(result.metadata["stage"],FINAL_STAGE)
            manifest=json.loads((base.directory/result.metadata["diagnostics"]["run_manifest"]).read_text())
            self.assertEqual(provider.calls,len(photos))
            self.assertTrue(manifest["regional_geometry_used"],str(manifest.get("regional_assembly")))
            self.assertGreater(manifest["regional_assembly_summary"]["inserted_faces"],0)
            self.assertFalse(result.metadata["diagnostics"]["native_connectivity_preserved"])
            results={r.id:r for r in service.native.results()}
            entries=entries_for(base.directory,list(results.values()),result)
            self.assertIn(NATIVE_FUSION_STAGE,{row["stage"] for row,_ in entries})
            self.assertIn("Individual anatomical region",{row["stage"] for row,_ in entries})
            self.assertIn("Clipped photographic surface",{row["stage"] for row,_ in entries})
            row=next(row for row in manifest["regional_surfaces"] if row["photo_digest"]==target.digest)
            self.assertEqual(row["status"],"available")
            raw=results[manifest["native_result"]]
            v,f=base.mesh(raw)
            front,behind=layers(v,f,options.resolution,cancel)
            domain=source_mask(raw,options.resolution,front)
            with raw.file("front.npy").open("rb") as stream:
                normals=np.moveaxis(np.load(stream,allow_pickle=False)[0],0,-1)
            expected,ef,*_=solve_chart(front,behind,domain,normals,options,cancel)
            independent=results[row["independent_result"]]
            actual,af=base.mesh(independent)
            np.testing.assert_array_equal(actual,expected)
            np.testing.assert_array_equal(af,ef)
            with np.load(result.file("postxp-face-provenance.npz"),allow_pickle=False) as data:
                kind=data["final_face_kind"];origin=data["final_native_face"];owner=data["final_face_source"]
                self.assertEqual(len(kind),result.metadata["diagnostics"]["triangles"])
                self.assertTrue(np.all(origin[kind==2]==-1))
                self.assertTrue(np.any(kind==2))
                self.assertTrue(np.any(kind==0))
                if multi:
                    rear=next(i for i,row in enumerate(manifest["regional_assembly"]) if row["role"]=="support")
                    self.assertTrue(np.any((kind==2)&(owner==rear)),str(manifest["regional_assembly"]))
                    sources=data["source_photos"]
                    self.assertEqual(sources[rear],supporting[0].digest)
            # Original source chart is still selectable and exactly unchanged
            # after final topology completion.
            self.assertIn((target.digest,INDEPENDENT),{(row["photo_digest"],row["stage"]) for row,_ in entries})
            if multi:
                self.assertIn((supporting[0].digest,INDEPENDENT),{(row["photo_digest"],row["stage"]) for row,_ in entries})
                self.assertTrue(any(row["role"]=="support" and row["inserted_faces"]>0 for row in manifest["regional_assembly"]),
                                str(manifest["regional_assembly"]))
            self.assertEqual(base.results(),[])

    def test_exact_original_chart_and_actual_triangle_insertion(self):
        self.exercise(False)

    def test_second_photo_independent_chart_inserted_into_final_geometry(self):
        self.exercise(True)
