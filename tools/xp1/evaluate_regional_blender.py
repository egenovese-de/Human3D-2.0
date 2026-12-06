# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare target-pose surfaces against the same registered XP evidence."""
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"xp"))
from evaluate_blender import bvh, distances, samples, summary


def evaluate(current, hybrid, output):
    metadata=json.loads((current/"result.json").read_text())
    legacy=json.loads((hybrid/"hybrid-diagnostics.json").read_text())
    fit=metadata["diagnostics"]["metrics"]
    if legacy["xp_preprocessing"]["input_sha256"] != fit["target_photo_sha256"]:
        raise ValueError("The legacy comparison must use the exact same target photograph.")
    data=np.load(current/"registration.npz")
    preview=np.load(current/"preview.npz")
    paired=np.load(hybrid/"preview.npz")
    source=data["registered"]
    source_faces=data["active_faces"]
    quads=preview["faces"]
    if not np.array_equal(quads,paired["faces"]):
        raise ValueError("Legacy and experimental body topology differ.")
    faces=quads[:,[[0,1,2],[0,2,3]]].reshape(-1,3)
    height=np.ptp(data["initial_posed"][np.unique(faces),1])
    tree=bvh(source,source_faces)
    source_samples=samples(source,source_faces,40)
    results={}
    for name,points in (("initial",data["initial_posed"]),("legacy_hybrid",paired["target"]),
                        ("experimental",preview["best"])):
        forward=distances(bvh(points,faces),source_samples)*100/height
        backward=distances(tree,samples(points,faces,41))*100/height
        results[name]={"xp_symmetric_percent_initial_height":summary(np.r_[forward,backward])}
    results["experimental"]["structural_validation"]=fit["structural_validation"]
    results["legacy_hybrid"]["structural_validation"]=legacy.get("transverse_crossings")
    output.write_text(json.dumps(results,indent=2))


if __name__=="__main__":
    evaluate(*map(Path,sys.argv[sys.argv.index("--")+1:]))
