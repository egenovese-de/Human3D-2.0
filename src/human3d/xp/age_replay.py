"""Replay AGE ablations from a persisted reconstruction; no neural inference.

python -m human3d.xp.age_replay PROJECT --result RESULT_ID --output NEW_DIRECTORY
"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
from threading import Event
from time import perf_counter

import numpy as np

from ..reconstruction import write_json
from .age import REVISION, LEGACY_REVISION, PROFILE_REVISION, Structure, Observation, graph_edges, graph_matrix, solve, cage_mesh
from .age_structural import read_reference
from .age_profiles import read_profile
from .backend import check_cancel
from .highpoly import HighPolyService
from .highpoly_mesh import mapped_mesh,write_obj
from .geometry_inspector import structural,self_intersections
from .service import verified


def read_evidence(result,lookup):
    details=result.metadata["diagnostics"]
    if details.get("surface_application_revision") not in (REVISION,PROFILE_REVISION,LEGACY_REVISION) or details.get("processing_stage")!="Final SuperMesh":
        raise ValueError("Select a final AGE result produced by the current AGE revision.")
    raw=lookup[details["reference_result"]]
    initial=next(lookup[r] for r in details["regional_results"]
                 if "age-scaffold.npz" in lookup[r].metadata["artifacts"])
    with np.load(verified(initial,"age-scaffold.npz"),allow_pickle=False) as archive:
        data={name:archive[name] for name in archive.files}
    if details.get("surface_application_revision")==REVISION and "reference_structure" not in data:
        raise ValueError("Incomplete persisted structural reference.")
    structures=[Structure(str(name),origin,axes,scales,endpoints[0],endpoints[1],bool(fallback),float(mobility),
                          read_profile(data,i),bool(data["profile_mode"][i]) if "profile_mode" in data else False,
                          read_reference(data,i))
                for i,(name,origin,axes,scales,endpoints,fallback,mobility) in enumerate(zip(
                    data["names"],data["origins"],data["axes"],data["scales"],data["endpoints"],
                    data["fallback_frame"],data["mobility"]))]
    group=data["anatomical_group"]
    entries=[]
    for source in details["replacement_sources"]:
        artifact=lookup[source["observation_artifact"]]
        name=next(name for name in artifact.metadata["artifacts"] if name.startswith("age-observation-"))
        with np.load(verified(artifact,name),allow_pickle=False) as d:
            entries.append(Observation(d["native_vertex_ids"],d["displacement"],d["normals"],d["confidence"],
                                       str(d["source_photo"].item()),str(d["source_region"].item()),
                                       d["camera_depth_axis"],d["lateral_weight"]))
    return raw,structures,group,entries


def measure(vertices,faces,cancel,*,intersections=False):
    arrays,stats=structural(vertices,faces,cancel)
    report={k:stats[k] for k in ("vertices","triangles","components","open_boundary_edges",
                                "nonmanifold_edges","degenerate_triangles","invalid_coordinates",
                                "closed_oriented_edge_topology")}
    if "signed_volume_unverified" in stats:
        report["signed_volume_unverified"]=stats["signed_volume_unverified"]
    if intersections:
        _,report["self_intersections"]=self_intersections(vertices,faces,arrays,cancel)
    else:
        report["self_intersections"]=None
    return report


def rms(v):
    return float(np.sqrt(np.mean(np.sum(v*v,axis=1)))) if len(v) else None


def replay(project,result_id,output,cancel,*,intersections=False,progress=print,compare_structural=False):
    service=HighPolyService(Path(project),None,"age-replay")
    lookup={r.id:r for r in service.results()}
    result=lookup[result_id]
    raw,structures,group,entries=read_evidence(result,lookup)
    output=Path(output)
    output.mkdir(parents=True,exist_ok=False)
    report=dict(revision=result.metadata["diagnostics"].get("surface_application_revision"),
                replay_implementation=REVISION,result=result_id,raw=raw.id,source_application_revision=
                result.metadata["request"].get("application_revision"),cases={},
                source_artifacts=[s["observation_artifact"] for s in result.metadata["diagnostics"]["replacement_sources"]],
                units="normalized XP; absolute physical scale unknown")
    write_json(output/"report.json",report)
    with mapped_mesh(raw) as (vertices,faces):
        v=np.asarray(vertices,dtype=float)
        if len(group)!=len(v):
            raise ValueError("Saved anatomical domains do not match the verified native reference.")
        edges=graph_edges(faces,len(v))
        epsilon=max(float(np.ptp(v,axis=0).max())*1e-12,np.finfo(float).eps)
        lengths=np.maximum(np.linalg.norm(v[edges[:,1]]-v[edges[:,0]],axis=1),epsilon)
        graph=graph_matrix(edges,lengths,len(v))
        initial,cf=cage_mesh(structures)
        write_obj(output/"initial-scaffold.obj",initial,cf)
        write_obj(output/"raw.obj",v,faces)
        baseline=None
        cases=[("full",True,True,structures),("without-normals",False,True,structures),
               ("without-relations",True,False,structures)]
        if compare_structural:
            cases.append(("without-structural-reference",True,True,[replace(s,reference_parts=()) for s in structures]))
        for name,normals,relations,current in cases:
            check_cancel(cancel)
            folder=output/name
            folder.mkdir()
            started=perf_counter()
            def persist_field(points,coefficients,influence):
                write_obj(folder/"volumetric-field.obj",points,faces)
                adapted,cf=cage_mesh(current,coefficients)
                write_obj(folder/"adapted-scaffold.obj",adapted,cf)
                np.savez_compressed(folder/"field.npz",coefficients=coefficients,influence_data=influence.data,
                                    influence_indices=influence.indices,influence_indptr=influence.indptr,
                                    influence_shape=np.array(influence.shape),displacement=points-v)
            points,arrays,stats=solve(v,faces,current,group,edges,lengths,graph,entries,cancel,progress,
                                    normal_term=normals,relations=relations,on_field=persist_field)
            duration=perf_counter()-started
            write_obj(folder/"final.obj",points,faces)
            np.savez_compressed(folder/"provenance.npz",**arrays)
            if baseline is None:
                baseline=points.copy()
            metrics=measure(points,faces,cancel,intersections=intersections)
            report["cases"][name]={**stats,**metrics,"elapsed_seconds_including_field_export":duration,
                                   "difference_from_full_rms":rms(points-baseline),
                                   "camera_transverse_rms":rms(arrays["applied_displacement"][:,:2]),
                                   "component_rms":np.sqrt(np.mean(arrays["anatomical_displacement_components"]**2,axis=0)).tolist()}
            write_json(output/"report.json",report)
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path)
    parser.add_argument("--result",required=True)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--intersections",action="store_true",help="Optional expensive full-resolution triangle contact analysis.")
    parser.add_argument("--compare-structural",action="store_true",help="Compare the same profiles and evidence without mapped bone/muscle guidance.")
    args=parser.parse_args()
    print(json.dumps(replay(args.project,args.result,args.output,Event(),intersections=args.intersections,
                            compare_structural=args.compare_structural),indent=2))


if __name__=="__main__":
    main()
