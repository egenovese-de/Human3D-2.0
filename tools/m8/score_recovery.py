# SPDX-License-Identifier: GPL-3.0-or-later
"""Independently score R0 surfaces with the established Blender BVH evaluator."""
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"xp"))
from evaluate_blender import bvh, distances, samples, summary


def score(folder):
    results = {}
    for path in sorted(folder.glob("*.npz")):
        if path.name.endswith(".distances.npz"):
            continue
        data = np.load(path)
        source, faces = data["source"], data["source_faces"]
        ids = np.unique(faces)
        height = np.ptp(source[ids,1])
        tree, sample = bvh(source,faces), samples(source,faces,40)
        metadata = json.loads(path.with_suffix(".json").read_text())
        if "remeshed" in data:
            distorted,boundary = data["remeshed"],data["remeshed_faces"]
            a = distances(bvh(distorted,boundary),sample)*100/height
            b = distances(tree,samples(distorted,boundary,41))*100/height
            results.setdefault("remeshing",{})[path.stem] = summary(np.r_[a,b])
        variants = [k for k in data.files if k.startswith("O") or k=="initial"]
        rows = results[path.stem] = {}
        distributions = {}
        for key in variants:
            points = data[key]
            triangles = data["faces"]
            forward = distances(bvh(points,triangles),sample)*100/height
            fitted_sample = samples(points,triangles,41)
            backward = distances(tree,fitted_sample)*100/height
            magnitudes = np.linalg.norm(points[ids]-source[ids],axis=1)*100/height
            row = rows[key] = {"surface_pct":summary(np.r_[forward,backward]),
                               "exact_vertex_pct":summary(magnitudes)}
            if key in metadata.get("lanes",{}):
                fitted = metadata["lanes"][key]["measurements"]
                row["anatomical_error_pct"] = {}
                limits = {"circumference":3,"volume":5,"length":2}
                passed = row["surface_pct"]["mean"]<=.5 and row["surface_pct"]["p95"]<=1.5
                for field, regions in metadata["reference"].items():
                    errors = {name:(None if value is None or value<=0 or fitted[field][name] is None
                                  else abs(fitted[field][name]-value)*100/value)
                              for name,value in regions.items()}
                    row["anatomical_error_pct"][field] = errors
                    passed &= all(e is not None and e<=limits[field] for e in errors.values())
                row["structural_ok"] = metadata["lanes"][key]["structure"]["valid"]
                rem = results["remeshing"][path.stem]
                row["gate_pass"] = bool(passed and row["structural_ok"] and rem["mean"]<=.05 and rem["p95"]<=.15)
            floor = source[ids,1].min()
            reference_y = (sample[:,1]-floor)/height
            fitted_y = (fitted_sample[:,1]-floor)/height
            for name,(low,high) in {"legs":(0,.52),"pelvis":(.43,.58),"waist":(.54,.65),
                                     "chest":(.63,.80),"neck_head":(.80,1.)}.items():
                row.setdefault("height_bands_surface_pct",{})[name] = summary(
                    np.r_[forward[(reference_y>=low)&(reference_y<=high)],
                          backward[(fitted_y>=low)&(fitted_y<=high)]])
                row.setdefault("height_bands_exact_pct",{})[name] = summary(
                    magnitudes[((source[ids,1]-source[ids,1].min())/height>=low)&
                               ((source[ids,1]-source[ids,1].min())/height<=high)])
            distributions.update({key+"_ref_to_fit":forward,key+"_fit_to_ref":backward,key+"_exact":magnitudes})
        np.savez_compressed(folder/(path.stem+".distances.npz"),**distributions)
        print(path.stem,{k:[round(v["surface_pct"]["mean"],4),v.get("gate_pass")] for k,v in rows.items()},flush=True)
    (folder/"scores.json").write_text(json.dumps(results,indent=2))


if __name__=="__main__":
    score(Path(sys.argv[sys.argv.index("--")+1]))
