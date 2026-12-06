"""Canonical study using the existing Blender reference meshes and pinned MakeHuman assets."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from human3d.experimental import NativeBasis
from human3d.frozen_body import load_frozen_body
from human3d.bootstrap import freeze_neutral
from human3d.regional_xp.transfer import fit, native_guides


RECIPES = {
    "slim-f": ("female", .84, .88, .92, "development"),
    "average-f": ("female", 1., 1., 1., "development"),
    "curvy-f": ("female", 1.18, 1.25, 1.09, "held-out"),
    "heavy-f": ("heavy", 1., 1., 1., "held-out"),
    "slim-m": ("male", .86, .86, .90, "development"),
    "athletic-m": ("male", 1.05, 1.06, 1.09, "development"),
    "muscular-m": ("male", 1.10, 1.13, 1.19, "held-out"),
    "heavy-m": ("male", 1.26, 1.39, 1.16, "held-out"),
}
GUIDES = {
    "female": {"shoulder":(.101,.753,-.019),"elbow":(.158,.627,-.026),"wrist":(.209,.521,.005),
               "hand":(.23,.48,.022),"hip":(.052,.51,-.015),"knee":(.070,.265,-.025),
               "ankle":(.074,.052,-.037),"toe":(.079,.025,.023)},
    "male": {"shoulder":(.104,.755,-.029),"elbow":(.166,.665,-.021),"wrist":(.219,.543,.014),
             "hand":(.242,.485,.044),"hip":(.061,.50,-.017),"knee":(.087,.245,-.04),
             "ankle":(.101,.054,-.05),"toe":(.106,.025,.014)},
}


def fixture(root, name):
    sculpt, width, depth, limb, partition = RECIPES[name]
    folder = root / (sculpt + "-front")
    provenance = json.loads((folder/"fixture.json").read_text())
    path = folder / "ground_truth.npz"
    with np.load(path) as r:
        # Blender Z-up to MakeHuman Y-up, +Z anterior, metres to decimetres.
        p = r["vertices"][:,[0,2,1]] * (10,10,-10)
        faces = r["faces"]
    height = np.ptp(p[:,1])
    guides = {n:np.array(x)*height for n,x in
              {"head_base":(0,.866,.012),"head_top":(0,.989,.023),"neck":(0,.806,-.012)}.items()}
    for side, sign in (("L",1),("R",-1)):
        for n,x in GUIDES["male" if sculpt=="male" else "female"].items():
            guides[f"{n}.{side}"] = np.asarray(x)*height*[sign,1,1]
    if sculpt == "heavy":
        # This source is the prior project’s already modified sculpt.
        for n,x in guides.items():
            f = np.exp(-((x[1]/height-.59)/.16)**2)
            x *= [1+.33*f, 1., 1+.55*f]
            x[1] += height*.045*np.sin(np.pi*x[1]/height)
    p0 = p.copy()
    def shape(q):
        q = q.copy()
        y = q[:,1]/height
        torso = np.exp(-((y-.61)/.18)**4)
        limbs = 1-torso
        q[:,0] *= 1 + (width-1)*torso + (limb-1)*limbs
        q[:,2] *= 1 + (depth-1)*torso + (limb-1)*limbs
        return q
    p = shape(p0)
    keys = list(guides)
    guides = dict(zip(keys,shape(np.stack(list(guides.values())))))
    return p, faces, guides, {"family":sculpt,"partition":partition,"factors":[width,depth,limb],
                              "source_sha256":sha256(path.read_bytes()).hexdigest(),"source":provenance,
                              "stance":"authored Blender rest stance; equivalence to destination not assumed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures",type=Path)
    parser.add_argument("runtime",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--case",choices=[*RECIPES,"same-family"],action="append")
    parser.add_argument("--budget",type=int,default=60)
    parser.add_argument("--passes",type=int,default=2)
    parser.add_argument("--pilot",action="store_true",help="Reproduce the original unprotected deformation diagnostic.")
    parser.add_argument("--fixed-stance",action="store_true",help="Run the authored segment-direction control.")
    args = parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory() as path:
        root = Path(path)
        digest = freeze_neutral(args.runtime/"makehuman",root,with_morphs=True)
        body = load_frozen_body(root/(digest+".json"))
        basis = NativeBasis(args.runtime,body)
        parity = basis.parity_error_mm()
        if parity > 0.001:
            raise ValueError(f"G1 parity error {parity}")
        for name in args.case or RECIPES:
            if name == "same-family":
                quads = np.array([[i for i,_ in f["corners"]] for f in body["mesh"]["faces"] if f["group"]=="body"])
                full = basis.evaluate({"Gender":.21,"Age":.5,"Height":.57,"Weight":.78,"Muscle":.3,"BreastSize":.72})
                used = np.unique(quads)
                full[:,1] -= full[used,1].min()
                faces = np.searchsorted(used,quads[:,[[0,1,2],[0,2,3]]].reshape(-1,3))
                source,guides = full[used],native_guides(body,full,used)
                provenance = {"family":"MakeHuman", "partition":"control","stance":"identical rig rest posture",
                              "controls":{"Gender":.21,"Age":.5,"Height":.57,"Weight":.78,"Muscle":.3,"BreastSize":.72}}
            else:
                source,faces,guides,provenance = fixture(args.fixtures,name)
            result=fit(body,basis,source,faces,guides,budget=args.budget,passes=args.passes,protected=not args.pilot,fixed_stance=args.fixed_stance)
            rows={key:result.pop(key) for key in ("initial","native","regional","neutral","faces","used","source_weights","source_label_names")}
            result.update(provenance=provenance,source_landmarks={k:p.tolist() for k,p in guides.items()},parity_mm=parity)
            np.savez_compressed(args.output/(name+".npz"),**rows,source=source,source_faces=faces)
            (args.output/(name+".json")).write_text(json.dumps(result,indent=2,allow_nan=False))
            print(name,round(result["seconds"],2),round(result["objective"],5),
                  [p["outcome"] for p in result["proposals"]],flush=True)


if __name__=="__main__":
    main()
