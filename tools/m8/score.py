# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent Blender BVH surface qualification in the fixture's fixed coordinates."""
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"xp"))
from evaluate_blender import bvh, distances, samples, summary


def error(a,b):
    if a is None or b is None or a <= 0:
        return None
    return 100*abs(b-a)/a


def run(folder):
    results = {}
    for path in sorted(folder.glob("*.npz")):
        report=json.loads(path.with_suffix(".json").read_text())
        result=results[path.stem]={"provenance":report["provenance"],"variants":{}}
        data=np.load(path)
        source, faces = data["source"], data["source_faces"]
        height=float(np.ptp(source[:,1]))
        target_tree=bvh(source,faces)
        target_samples=samples(source,faces,40)
        for key in ("initial","native","regional"):
            points, frame=data[key], data["faces"]
            predicted=bvh(points,frame)
            forward=distances(predicted,target_samples)
            backward=distances(target_tree,samples(points,frame,41))
            result["variants"][key]=summary(np.r_[forward,backward]*100/height)
        results[path.stem]["regions"]={}
        for name, pair in report["regions"].items():
            ref, pred = pair["reference"],pair["final"]
            m=len(ref["sections"])//2
            s,t=ref["sections"][m],pred["sections"][m]
            results[path.stem]["regions"][name]={
                "length_error_pct":error(ref["length"],pred["length"]),
                "mid_circumference_error_pct":error(s["circumference"],t["circumference"]) if s and t else None,
                "volume_error_pct":error(ref["volume"],pred["volume"]),
            }
        result["targets_met_surface"]=result["variants"]["regional"]["mean"]<=.5 and result["variants"]["regional"]["p95"]<=1.5
        print(path.stem, [round(result["variants"][k]["mean"],3) for k in ("initial","native","regional")],
              round(result["variants"]["regional"]["p95"],3),flush=True)
    (folder/"scores.json").write_text(json.dumps(results,indent=2))


if __name__=="__main__":
    run(Path(sys.argv[sys.argv.index("--")+1]))
