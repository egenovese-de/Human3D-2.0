"""Export persisted URP principal checkpoints and regional subsets on demand."""
import argparse
import json
from pathlib import Path
import sys
from threading import Event
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from human3d.urp.anatomy import REGIONS
from human3d.urp.experiments import load_run,metrics
from human3d.urp.pipeline import URPNativeStore,write_manifest
from human3d.urp.publication import export_urp
from human3d.xp.highpoly_mesh import write_obj
from human3d.xp.postxp_artifacts import subset


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project",type=Path,required=True)
    parser.add_argument("--run",required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--region",choices=REGIONS)
    args=parser.parse_args()
    m,raw,v,f,ev,target,load=load_run(args.project,args.run)
    args.output.mkdir(parents=True,exist_ok=True)
    data=load("geometry-checkpoints.npz")
    final=next(r for r in URPNativeStore(args.project,None,"inspection").results() if r.id==m["final_result"])
    final_v,final_f=URPNativeStore.mesh(final)
    source=load("native-vertex-provenance-urp.npz")["local_mesh_native_vertex_ids"]
    cases={"native":(v,f,ev.groups),"global":(v+data["global_delta"],f,ev.groups),
           "regional":(v+data["regional_delta"],f,ev.groups),
           "detail":(v+data["final_delta"],f,ev.groups),
           "final":(final_v,final_f,ev.groups[source])}
    report={"run":args.run,"region":args.region,"cases":{}}
    for name,(points,faces,groups) in cases.items():
        if args.region:
            region=REGIONS.index(args.region)
            selected=faces[np.sum(groups[faces]==region,axis=1)>=2]
            if not len(selected):
                report["cases"][name]={"status":"unavailable","reason":"No region-attributed faces"}
                continue
            points,faces=subset(points,selected)
        write_obj(args.output/(name+".obj"),points,faces)
        report["cases"][name]=metrics(points,faces,Event(),target=None if args.region else target)
    write_manifest(args.output/"inspection.json",report)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
