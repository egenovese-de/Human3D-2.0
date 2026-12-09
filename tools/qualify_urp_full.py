"""Controlled geometric experiments and actual CPU end-to-end URP qualification.

No private photos are required for --controlled. The real model mode uses
an explicit image path and provisioned, license-accepted runtime.
"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
from threading import Event
from time import perf_counter
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from human3d.urp.anatomy import AnatomicalRepresentation, StructuralReference, REGIONS
from human3d.urp.geometry import ObjectiveSettings, fuse
from human3d.urp.experiments import ablations, metrics, load_run
from human3d.urp.pipeline import URPService, FINAL_STAGE, write_manifest
from human3d.urp.publication import export_urp
from human3d.urp.representations import extract_implicit
from human3d.urp.visibility import TargetEvidence
from human3d.xp.highpoly_photo import rasterize
from human3d.xp.highpoly_mesh import write_obj
from human3d.xp.backend import LocalPIFuHD
from human3d.xp.highpoly import HighPolyService
from human3d.xp.highpoly_settings import HighPolySettings
from human3d.session import Session


def progress(value):
    print(value if isinstance(value,str) else value.metadata["stage"],flush=True)


def ellipsoid(center,axes,*,steps=48,rings=24):
    center,axes=np.asarray(center),np.asarray(axes)
    points=[[0,1,0]]
    for i in range(1,rings):
        theta=np.pi*i/rings
        for j in range(steps):
            phi=2*np.pi*j/steps
            points.append([np.sin(theta)*np.cos(phi),np.cos(theta),np.sin(theta)*np.sin(phi)])
    points.append([0,-1,0])
    faces=[]
    last=len(points)-1
    for j in range(steps):
        faces.append([0,1+j,1+(j+1)%steps])
        faces.append([last,1+(rings-2)*steps+(j+1)%steps,1+(rings-2)*steps+j])
    for i in range(rings-2):
        for j in range(steps):
            a=1+i*steps+j
            b=1+i*steps+(j+1)%steps
            faces.extend([[a,a+steps,b],[b,a+steps,b+steps]])
    v=np.asarray(points)*axes+center
    f=np.asarray(faces,dtype=np.int32)
    a,b,c=v[f].transpose(1,0,2)
    if np.einsum("ij,ij->i",a,np.cross(b,c)).sum()<0:
        f=f[:,::-1].copy()
    return v,f


def fixture():
    # Two distinct components with measured negative space; individual
    # shape differs from the independent template. Not a human ground truth.
    centers=[[-.36,0,0],[.36,0,0]]
    axes=[[.25,.78,.26],[.22,.69,.32]]
    truth_parts=[ellipsoid(c,a) for c,a in zip(centers,axes)]
    prior_parts=[ellipsoid(c,[a[0]*1.05,a[1]*.97,a[2]*.94]) for c,a in zip(centers,axes)]
    def join(parts):
        a,b=parts
        return np.vstack((a[0],b[0])),np.vstack((a[1],b[1]+len(a[0])))
    truth,faces=join(truth_parts)
    template,tf=join(prior_parts)
    raw=truth.copy()
    for i,(center,_) in enumerate(zip(centers,axes)):
        sl=slice(i*len(truth_parts[0][0]),(i+1)*len(truth_parts[0][0]))
        p=raw[sl]-center
        p*= [.82, .96, .78]
        p[:,2]+=.055*np.exp(-((p[:,0]/.11)**2+(p[:,1]/.18)**2))*(p[:,2]>0)
        raw[sl]=p+center+[.018,-.015,0.]
    membership=np.zeros((len(template),len(REGIONS)),np.float32)
    groups=[REGIONS.index("left thigh"),REGIONS.index("right thigh")]
    n=len(prior_parts[0][0])
    membership[:n,groups[0]]=1
    membership[n:,groups[1]]=1
    segments=tuple((g,np.asarray(c)+[[0,-.55,0],[0,.55,0]]) for g,c in zip(groups,centers))
    prior=AnatomicalRepresentation(template,tf,membership,segments,{"source":"independent analytic shape fixture"})
    size=192
    cancel=Event()
    target_front=rasterize(truth,faces,size,cancel)
    mask=np.isfinite(target_front)
    rows,cols=np.indices((size,size))
    xyz=np.column_stack(((cols[mask]+.5)*2/size-1,1-(rows[mask]+.5)*2/size,target_front[mask]))
    norms=[]
    error=[]
    for c,a in zip(centers,axes):
        delta=xyz-c
        norms.append(delta/np.asarray(a)**2)
        error.append(np.abs(np.sum((delta/np.asarray(a))**2,axis=1)-1))
    pick=np.argmin(error,axis=0)
    nml=np.stack(norms)[pick,np.arange(len(xyz))]
    nml/=np.linalg.norm(nml,axis=1)[:,None]
    normal_map=np.zeros((size,size,3),np.float32)
    normal_map[mask]=nml
    front=rasterize(raw,faces,size,cancel)
    back=-rasterize(raw*[1,1,-1],faces,size,cancel)
    target=TargetEvidence(size,mask.astype(np.float32),np.ones_like(mask),mask,front,back,
                          normal_map,(0,0,size,size),128)
    return truth,raw,faces,prior,target


def controlled(output,implicit_grid):
    output.mkdir(parents=True,exist_ok=True)
    cancel=Event()
    truth,raw,faces,prior,target=fixture()
    ev=fuse(raw,faces,target,prior,cancel)
    meshes,configuration=ablations(raw,faces,ev,ObjectiveSettings(),cancel,progress,target=target,prior=prior)
    report={"scope":"analytic two-component controlled fixture; not human anatomy",
            "configuration":configuration,"cases":{},"fusion":ev.metadata}
    write_obj(output/"truth.obj",truth,faces)
    write_obj(output/"prior.obj",prior.vertices,prior.faces)
    for name,(v,f) in meshes.items():
        report["cases"][name]=metrics(v,f,cancel,target=target,truth=truth)
        write_obj(output/(name+".obj"),v,f)
    for name,base,other in (("implicit",meshes["U00"],(prior.vertices,prior.faces)),
                           ("hybrid",meshes["U04"],None)):
        tick=perf_counter()
        try:
            v,f,info=extract_implicit(*base,implicit_grid,cancel,prior=other,target=target,progress=progress)
            report["cases"][name]={**metrics(v,f,cancel,target=target,truth=truth),
                                    "representation":info,"seconds":perf_counter()-tick}
            write_obj(output/(name+".obj"),v,f)
        except (ValueError,RuntimeError,ImportError,MemoryError) as error:
            report["cases"][name]={"status":"failed","error":str(error)}
    write_manifest(output/"controlled.json",report)
    for name,info in report["cases"].items():
        print(name,info.get("silhouette_iou"),info.get("sampled_vertex_distance"),flush=True)
    return report


def actual(args):
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=True)
    project=Session(out/"project",create=True)
    project.ingest([str(args.photo),*map(str,args.support)])
    target=next(p for p in project.store.load().photos.photos if p.id==project.store.load().photos.target)
    supporting=tuple(p for p in project.store.load().photos.photos if p.id!=target.id)
    provider=LocalPIFuHD(args.runtime.resolve())
    settings=HighPolySettings(grid=args.grid,repair=False,anatomy=False,refine=False)
    base=HighPolyService(project.store.directory,provider,"urp-full-qualification",
                         settings=settings,pose_model=args.assets/"pose.task")
    service=URPService.from_highpoly(base,grid=args.grid,supporting=supporting,requested_device=args.device)
    cancel=Event()
    tick=perf_counter()
    result=service.generate(target,cancel,progress)
    report={"scope":"actual inference and experimental geometry; no measured real-photo ground truth",
            "status":"partial_native" if result.metadata["stage"]!=FINAL_STAGE else "published",
            "target_sha256":target.digest,"grid":args.grid,"seconds":perf_counter()-tick,
            "final_result":result.id,"diagnostics":result.metadata["diagnostics"],"cases":{}}
    write_manifest(out/"full.json",report)
    export_urp(result,out/"URP-final.obj")
    export_urp(result,out/"URP-final.usd")
    export_urp(result,out/"URP-final.usdz")
    if result.metadata["stage"]!=FINAL_STAGE:
        return report
    manifest,raw,v,f,ev,observation,load=load_run(project.store.directory,result.metadata["diagnostics"]["run_id"])
    export_urp(raw,out/"B00.obj")
    report["cases"]["B00"]=metrics(v,f,cancel,target=observation)
    fv,ff=base.mesh(result)
    report["cases"]["U06_regional_assembly"]=metrics(fv,ff,cancel,target=observation)
    report["regional_assembly_summary"]=manifest.get("regional_assembly_summary",{})
    # Native geometry is unchanged between the stored stages. The following
    # uses the exact same persisted evidence and native arrays for ablation.
    from human3d.urp.geometry import ReconstructedGeometry
    checkpoints=load("geometry-checkpoints.npz")
    reconstructed=ReconstructedGeometry(v+checkpoints["final_delta"],f,
        checkpoints["global_delta"],checkpoints["regional_delta"],checkpoints["final_delta"],
        manifest["reconstruction"])
    prior=None
    if "anatomical-prior.npz" in manifest["run_artifacts"]:
        independent=load("anatomical-prior.npz")
        if "native_groups" in independent:
            prior=StructuralReference.restore(independent,manifest["anatomy"])
    settings=ObjectiveSettings(**manifest["reconstruction"]["settings"])
    from human3d.urp.multiview import SupportView
    supporting=tuple(SupportView.restore(load(row["artifact"]),row)
                     for row in manifest.get("support_surfaces",[]) if row.get("artifact"))
    meshes,config=ablations(v,f,ev,settings,cancel,progress,full=reconstructed,
                            target=observation,prior=prior,supporting=supporting)
    report["ablation"]=config
    for name,(points,triangles) in meshes.items():
        report["cases"][name]=metrics(points,triangles,cancel,target=observation)
        write_obj(out/(name+".obj"),points,triangles)
    write_manifest(out/"full.json",report)
    if args.legacy:
        from human3d.xp.postxp_application import PostXPConfiguration,CUT_REPLACE,BLENDER_SHRINKWRAP,ANATOMICAL_GUIDANCE
        from human3d.xp.postxp_supermesh import PostXPService
        for name,method in (("B01",CUT_REPLACE),("B02",BLENDER_SHRINKWRAP),("B03",ANATOMICAL_GUIDANCE)):
            try:
                legacy=PostXPService(base,PostXPConfiguration(resolution=args.legacy_grid,
                      surface_application_method=method),supporting)
                tick=perf_counter()
                candidate=legacy.generate(target,cancel,progress)
                points,triangles=base.mesh(candidate)
                report["cases"][name]={**metrics(points,triangles,cancel,target=observation),
                    "seconds":perf_counter()-tick,"outcome":candidate.metadata["diagnostics"].get("outcome")}
                export_urp(candidate,out/(name+".obj"))
            except (ValueError,RuntimeError,OSError,ArithmeticError,MemoryError) as error:
                report["cases"][name]={"status":"unavailable","reason":str(error)}
            write_manifest(out/"full.json",report)
    else:
        for name in ("B01","B02","B03"):
            report["cases"][name]={"status":"not_run","reason":"Use --legacy to run existing methods with their dependencies."}
    report["manifest"]=manifest
    write_manifest(out/"full.json",report)
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controlled",action="store_true")
    parser.add_argument("--runtime",type=Path)
    parser.add_argument("--assets",type=Path)
    parser.add_argument("--photo",type=Path)
    parser.add_argument("--support",nargs="*",type=Path,default=[])
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--grid",type=int,default=128,choices=(128,256,512,1024))
    parser.add_argument("--implicit-grid",type=int,default=64)
    parser.add_argument("--device",choices=("CPU","GPU","AUTO"),default="CPU")
    parser.add_argument("--legacy",action="store_true")
    parser.add_argument("--legacy-grid",type=int,default=128)
    args=parser.parse_args()
    if args.controlled:
        controlled(args.output,args.implicit_grid)
    else:
        if not (args.runtime and args.assets and args.photo):
            parser.error("--runtime, --assets and --photo are required for actual-model qualification.")
        actual(args)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
