"""Measure the convention-defined pelvis and posterior compartments of XP fixtures."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from canonical import fixture
from human3d.regional_xp.recovery_measure import pelvic_compartments


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures",type=Path)
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    output = {}
    for case in ("average-f","heavy-f","athletic-m"):
        points,faces,guides,provenance = fixture(args.fixtures,case)
        reports = {str(n):pelvic_compartments(points,faces,guides,intervals=n) for n in (32,64,128)}
        errors = {}
        for region in reports["128"]:
            a,b = reports["64"][region]["volume"],reports["128"][region]["volume"]
            errors[region] = None if a is None or b is None else abs(a-b)/b*100
        output[case] = {"provenance":provenance,"reports":reports,
                        "64_vs_128_relative_change_pct":errors,
                        "surface_sha256":sha256(points.tobytes()+faces.tobytes()).hexdigest()}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(output,indent=2))


if __name__=="__main__":
    main()
