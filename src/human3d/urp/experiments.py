"""Reproducible ablations and surface diagnostics, without runtime quality gates."""
from dataclasses import replace
from time import perf_counter
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from ..xp.backend import check_cancel
from ..xp.highpoly_photo import rasterize
from .geometry import ObjectiveSettings, solve, reconstruct_iterative
from .topology import complete
from .visibility import TargetEvidence


def metrics(vertices,faces,cancel,*,target=None,truth=None):
    v=np.asarray(vertices,dtype=float)
    f=np.asarray(faces)
    used=np.unique(f)
    edges=np.concatenate((f[:,[0,1]],f[:,[1,2]],f[:,[2,0]]))
    edges.sort(axis=1)
    edge,count=np.unique(edges,axis=0,return_counts=True)
    graph=coo_matrix((np.ones(len(edge),bool),(edge[:,0],edge[:,1])),
                     shape=(len(v),len(v))).tocsr()
    _,labels=connected_components(graph,directed=False)
    area=volume=0.
    degenerate=0
    for start in range(0,len(f),65536):
        check_cancel(cancel)
        a,b,c=v[f[start:start+65536]].transpose(1,0,2)
        twice=np.linalg.norm(np.cross(b-a,c-a),axis=1)
        area+=float(twice.sum()/2)
        degenerate+=int((twice==0).sum())
        volume+=float(np.einsum("ij,ij->i",a,np.cross(b,c)).sum()/6)
    report={"vertices":len(v),"triangles":len(f),"used_vertices":len(used),"surface_area":area,
            "signed_volume":volume if np.all(count==2) else None,"components":int(len(np.unique(labels[used]))),
            "boundary_edges":int((count==1).sum()),"nonmanifold_edges":int((count>2).sum()),
            "zero_area_faces":degenerate,"duplicate_faces":int(len(f)-len(np.unique(np.sort(f,axis=1),axis=0)))}
    if target is not None and target.foreground is not None:
        p=np.isfinite(rasterize(v,f,target.size,cancel))
        m=target.foreground
        o=target.observed
        report["silhouette_iou"]=float((p&m&o).sum()/max(1,((p|m)&o).sum()))
        gaps=((np.maximum.accumulate(m,axis=1)&np.maximum.accumulate(m[:,::-1],axis=1)[:,::-1])
              |(np.maximum.accumulate(m,axis=0)&np.maximum.accumulate(m[::-1,:],axis=0)[::-1,:]))&~m&o
        report["negative_space_false_foreground_pixels"]=int((p&gaps).sum())
    if truth is not None:
        # Distances to sampled vertices, explicitly not exact point-to-triangle
        # distances. The same ground truth and metric are used for every case.
        t=np.asarray(truth,dtype=float)
        def rms(a,b):
            tree=cKDTree(b)
            square=0.
            maximum=0.
            for start in range(0,len(a),65536):
                check_cancel(cancel)
                d,_=tree.query(a[start:start+65536])
                square+=float(np.dot(d,d))
                maximum=max(maximum,float(d.max(initial=0)))
            return {"rms":float(np.sqrt(square/len(a))),"max":maximum}
        report["sampled_vertex_distance"]={"candidate_to_truth":rms(v[used],t),"truth_to_candidate":rms(t,v[used])}
    return report


def ablations(vertices,faces,evidence,settings,cancel,progress=lambda _:None,*,full=None,target=None,prior=None,supporting=()):
    """Nested DOF checkpoints plus matched-full-DOF component ablations."""
    photo_settings=replace(settings,anatomy=0,detail=0,volume=0)
    anatomy_settings=replace(settings,detail=0)
    if target is not None:
        p,_=reconstruct_iterative(vertices,faces,target,prior,evidence,photo_settings,cancel,progress,supporting=supporting)
        a,_=reconstruct_iterative(vertices,faces,target,prior,evidence,anatomy_settings,cancel,progress,supporting=supporting)
    else:
        p=solve(vertices,faces,evidence,photo_settings,cancel,progress)
        a=solve(vertices,faces,evidence,anatomy_settings,cancel,progress)
    if full is not None:
        r=full
    elif target is not None:
        r,_=reconstruct_iterative(vertices,faces,target,prior,evidence,settings,cancel,progress,supporting=supporting)
    else:
        r=solve(vertices,faces,evidence,settings,cancel,progress)
    fv,ff,source,_,topology=complete(r.vertices,faces,cancel)
    meshes={"U00":(vertices,faces),"U01":(vertices+p.global_delta,faces),
            "U02":(vertices+a.global_delta,faces),"U03":(vertices+a.regional_delta,faces),
            "U04":(r.vertices,faces),"U05":(fv,ff),
            "photo_full":(p.vertices,faces),"photo_anatomy_full":(a.vertices,faces)}
    support_ablation=None
    if supporting and target is not None:
        from .geometry import fuse
        no_support=replace(settings,multiview=0.)
        local=evidence.local_active is not None
        baseline=fuse(vertices,faces,target,prior,cancel,local=local)
        control,_=reconstruct_iterative(vertices,faces,target,prior,baseline,no_support,cancel,progress)
        meshes["without_support_full"]=(control.vertices,faces)
        support_ablation={"control":"without_support_full","treatment":"U04",
                          "comparison":"identical target, prior and solver settings; only independent source evidence differs",
                          "rms_geometry_difference":float(np.sqrt(np.mean(np.sum((control.vertices-r.vertices)**2,axis=1))))}
    return meshes,{"U00":"minimal native anchor","U01":"photo global","U02":"photo + anatomy global",
                   "U03":"photo + anatomy regional basis","U04":"full objective with normal detail",
                   "U05":"U04 plus structural topology completion",
                   "matched_DOF_ablation":"photo_full versus photo_anatomy_full versus U04",
                   "ablation_schedule":"same relinearization budget" if target is not None else "single linearized reference; full may be persisted nonlinear result",
                   "support_ablation":support_ablation,"topology":topology,"solver":{"photo":p.diagnostics,"anatomy":a.diagnostics,"detail":r.diagnostics}}


def load_run(project,run_id):
    from pathlib import Path
    import json
    from ..xp.backend import sha
    from ..xp.highpoly import HighPolyService
    from .pipeline import URPNativeStore
    from .geometry import UnifiedEvidenceModel
    directory=Path(project)
    folder=directory/"urp-runs"/run_id
    manifest=json.loads((folder/"run.json").read_text(encoding="utf-8"))
    results={r.id:r for r in URPNativeStore(directory,None,"inspection").results()}
    raw=results[manifest["native_result"]]
    v,f=HighPolyService.mesh(raw)
    def load(name):
        p=folder/name
        if sha(p)!=manifest["run_artifacts"][name]["sha256"]:
            raise ValueError("URP run artifact integrity mismatch: "+name)
        with np.load(p,allow_pickle=False) as data:
            return {k:data[k] for k in data.files}
    arrays=load("fused-evidence.npz")
    ev=UnifiedEvidenceModel(**arrays,metadata=manifest["fusion"])
    raster=load("registered-target.npz")
    size=len(raster["observed"])
    crop=manifest["evidence"]["views"][0]["native_crop_xyxy"]
    target=TargetEvidence(size,raster.get("subject_probability"),raster["observed"],raster.get("foreground"),
                          raster["front_depth"],raster["back_depth"],raster.get("front_normals"),tuple(crop),manifest["context"]["grid"],raster.get("back_normals"))
    return manifest,raw,v,f,ev,target,load
