"""Audit canonical-direction eligibility of the available external Blender sculpts."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from canonical import fixture
from human3d.experimental import NativeBasis
from human3d.frozen_body import load_frozen_body
from human3d.regional_xp.transfer import native_guides


SEGMENTS = (("shoulder","elbow"),("elbow","wrist"),("wrist","hand"),
            ("hip","knee"),("knee","ankle"),("ankle","toe"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    body = load_frozen_body(args.frozen)
    base = NativeBasis(args.runtime,body).evaluate({})
    used = np.unique([i for f in body["mesh"]["faces"] if f["group"]=="body" for i,_ in f["corners"]])
    target = native_guides(body,base,used)
    results = {}
    for case in ("average-f","heavy-f","athletic-m"):
        points,faces,source,provenance = fixture(args.fixtures,case)
        angles = {}
        for a,b in SEGMENTS:
            for side in "LR":
                left,right = f"{a}.{side}",f"{b}.{side}"
                va,vb = source[right]-source[left],target[right]-target[left]
                angle = np.degrees(np.arccos(np.clip(va@vb/(np.linalg.norm(va)*np.linalg.norm(vb)),-1,1)))
                angles[f"{a}-{b}.{side}"] = float(angle)
        results[case] = {"provenance":provenance,"surface_sha256":sha256(points.tobytes()+faces.tobytes()).hexdigest(),
                         "source_guides":{k:x.tolist() for k,x in source.items()},
                         "native_guides":{k:x.tolist() for k,x in target.items()},
                         "direction_difference_deg":angles,"all_within_one_degree":max(angles.values())<=1,
                         "axial_twist_verified":False,"homologous_landmarks_verified":False}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(results,indent=2))


if __name__=="__main__":
    main()
