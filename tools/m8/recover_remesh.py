"""R1 same-morphology transfer with independently scored source subdivisions."""
import argparse
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
from scipy.sparse import csr_matrix
from scipy.spatial import cKDTree

from human3d.frozen_body import load_frozen_body
from human3d.hybrid.geometry import packed_skin, transverse_crossings
from human3d.native_rig import validate_pose, validate_rebind
from human3d.regional_xp.measure import anatomical_regions, measure
from human3d.regional_xp.recovery import DisplacementSolver
from human3d.regional_xp.recovery_measure import pelvic_compartments
from human3d.regional_xp.stance import articulate
from human3d.regional_xp.surface_correspondence import TriangleSurface, vertex_observation_weights
from human3d.regional_xp.transfer import groups,native_guides
from recover_oracle import collision_report,pose_direction,triangle_inversions


def subdivide(p,faces,scheme):
    """Known reference surface maps for centroid and shared-edge subdivision."""
    a,b,c = faces.T
    if scheme=="centroid":
        mid = np.arange(len(p),len(p)+len(faces))
        mapped = p[faces].mean(axis=1)
        children = np.stack((np.c_[a,b,mid],np.c_[b,c,mid],np.c_[c,a,mid]),axis=1)
    else:
        edges = np.stack((np.c_[a,b],np.c_[b,c],np.c_[c,a]),axis=1).reshape(-1,2)
        edges,inverse = np.unique(np.sort(edges,axis=1),axis=0,return_inverse=True)
        ab,bc,ca = (inverse.reshape(-1,3)+len(p)).T
        mapped = p[edges].mean(axis=1)
        children = np.stack((np.c_[a,ab,ca],np.c_[ab,b,bc],np.c_[ca,bc,c],np.c_[ab,bc,ca]),axis=1)
    return np.r_[p,mapped],children.reshape(-1,3)


def region_weights(points, regions, height):
    _, weights = groups(points,regions,height)
    patches = []
    for side in "LR":
        for name in ("breast","gluteal"):
            region = regions[f"{name}.{side}"]
            axes,length = region.frame()
            side_sign,depth_sign = region.quadrant
            lateral,longitudinal,depth = ((points-region.start) @ axes.T).T
            patch = ((longitudinal>=0) & (longitudinal<=length) &
                     (lateral*side_sign>.012*height) & (np.abs(lateral)<.14*height) &
                     (depth*depth_sign>.015*height))
            patches.append(patch)
    return np.c_[weights,np.stack(patches,axis=1)]


def measures(body, points, faces, used):
    guides = native_guides(body,points,used)
    regions = anatomical_regions(guides)
    principal = ("chest","waist","pelvis","upper_arm.L","upper_arm.R","thigh.L","thigh.R","calf.L","calf.R")
    volumes = ("chest","abdomen","breast.L","breast.R","calf.L","calf.R","thigh.L","thigh.R")
    lengths = ("upper_arm.L","upper_arm.R","forearm.L","forearm.R","thigh.L","thigh.R","calf.L","calf.R")
    values = {key:measure(points,faces,regions[key],intervals=8)
              for key in {*principal,*volumes,*lengths}}
    pelvis = pelvic_compartments(points,faces,guides,intervals=32)
    return {
        "circumference":{key:row["circumference"] if row else None
                         for key in principal for row in (values[key]["sections"][4],)},
        "volume":{key:values[key]["volume"] for key in volumes} |
                 {key:value["volume"] for key,value in pelvis.items()},
        "length":{key:values[key]["length"] for key in lengths},
    }


def run(body, data, output, scheme, iterations):
    base,target,faces = (data[key] for key in ("initial","source","faces"))
    used = np.unique(faces)
    height = np.ptp(target[used,1])
    points,subdivided = subdivide(target,faces,scheme)
    lattice = DisplacementSolver(faces,len(base))
    # For each parent face, its centroid maps to an inserted vertex or the
    # centroid of the middle child. The fit receives interior surface anchors.
    design = csr_matrix((np.full(faces.size,1/3),(np.repeat(np.arange(len(faces)),3),faces.ravel())),
                        shape=(len(faces),len(base)))
    da,db,dc = target[faces].transpose(1,0,2)
    area = np.linalg.norm(np.cross(db-da,dc-da),axis=1)
    area /= max(area.mean(),1e-10)
    if scheme=="centroid":
        bary_reference = points[len(target):]
    else:
        bary_reference = points[subdivided.reshape(-1,4,3)[:,3]].mean(axis=1)
    bary = base+lattice.fit_surface_anchors(design,bary_reference-design@base,area,smoothness=.08)
    ref = TriangleSurface(points,subdivided)
    source_regions = anatomical_regions(native_guides(body,target,used))
    source_labels = region_weights(ref.centers,source_regions,height)
    base_crossings = transverse_crossings(base,faces,lambda:None)
    pose = pose_direction(body,base)
    skin = packed_skin(body)
    base_posed = articulate(body,base,pose,skin)
    posed_crossings = transverse_crossings(base_posed,faces,lambda:None)

    def geometry_guard(current, *, posed=False):
        inversion = triangle_inversions(base,current,faces)
        added = transverse_crossings(current,faces,lambda:None)-base_crossings
        report = {"new_inversions":inversion,"new_crossings":collision_report(current,faces,added)}
        try:
            validate_rebind(body,current)
            if posed and inversion==0 and not added:
                moved = articulate(body,current,pose,skin)
                validate_pose(body,current,moved)
                new = transverse_crossings(moved,faces,lambda:None)-posed_crossings
                report["posed_new_crossings"] = collision_report(moved,faces,new)
                report["posed_new_inversions"] = triangle_inversions(base_posed,moved,faces)
            report["valid"] = inversion==0 and not added and not report.get("posed_new_crossings") and not report.get("posed_new_inversions")
        except ValueError as exc:
            report.update(valid=False,rebind_or_pose_error=str(exc))
        return report

    def iterate(restricted):
        current = base.copy()
        history = []
        last_fit = {}
        for step in range(iterations):
            dest,destination_faces,barycentric,distance = ref.closest(current[used])
            area,normal = vertex_observation_weights(current,faces)
            area /= area[used].mean()
            compatible = np.ones(len(used),dtype=bool)
            normal_match = np.einsum("ij,ij->i",normal[used],ref.normals[destination_faces])>.20
            if restricted:
                destination_regions = anatomical_regions(native_guides(body,current,used))
                membership = region_weights(current[used],destination_regions,height)
                agreed = ((membership>.18)&(source_labels[destination_faces]>.18)).any(axis=1)
                # Independent nearest destination vertices provide an
                # approximate reciprocity check at current mesh resolution.
                reverse = cKDTree(current[used]).query(dest)[1]
                reciprocal = np.linalg.norm(current[used][reverse]-current[used],axis=1)<.012*height
                compatible = normal_match & agreed & reciprocal
            robust = np.minimum(1,.012*height/np.maximum(distance,1e-10))
            weights = np.zeros(len(base))
            weights[used] = area[used]*compatible*robust
            delta = np.zeros_like(base)
            delta[used] = dest-current[used]
            field = lattice.fit(delta,weights,smoothness=max(.08,.30*.63**step))
            row = {"step":step+1,"coverage":float(compatible.mean()),"normal_agreement":float(normal_match.mean()),
                   "weighted_mean_distance":float(np.average(distance,weights=area[used])),"attempts":[]}
            history.append(row)
            for fraction in (1.,.5,.25):
                candidate = current+fraction*field
                guard = geometry_guard(candidate)
                row["attempts"].append({"fraction":fraction,"guard":guard})
                if not guard["valid"]:
                    continue
                new = ref.closest(candidate[used])[-1]
                value = np.average(new,weights=area[used])
                if value>=row["weighted_mean_distance"]:
                    continue
                current = candidate
                row["accepted_mean"] = float(value)
                last_fit = {"target_barycentric":barycentric,"target_triangle":destination_faces,
                            "anchor_accepted":compatible}
                break
            if "accepted_mean" not in row:
                break
        return current,history,last_fit

    estimated,e_history,e_anchors = iterate(False)
    restricted,r_history,r_anchors = iterate(True)
    outputs = {"initial":base,"O_exact":data["O4"],"O_bary":bary,
               "O_triangles":estimated,"O_restricted":restricted}
    (output.parent).mkdir(parents=True,exist_ok=True)
    np.savez_compressed(output.with_suffix(".npz"),**outputs,source=target,source_faces=faces,faces=faces,
                        remeshed=points,remeshed_faces=subdivided,
                        **{prefix+"_"+name:a for prefix, rows in (("estimated",e_anchors),("restricted",r_anchors))
                           for name,a in rows.items()})
    report = {"scheme":scheme,"faces_source":len(faces),"faces_remeshed":len(subdivided),
              "reference":measures(body,target,faces,used),
              "estimated_history":e_history,"restricted_history":r_history,"lanes":{}}
    for key,fit in outputs.items():
        report["lanes"][key]={"measurements":measures(body,fit,faces,used),
                              "structure":geometry_guard(fit,posed=True)}
    output.with_suffix(".json").write_text(json.dumps(report,indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen",type=Path)
    parser.add_argument("r0",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--scheme",choices=("midpoint","centroid"),default="midpoint")
    parser.add_argument("--iterations",type=int,default=5)
    args = parser.parse_args()
    start = perf_counter()
    if not json.loads(args.r0.with_suffix(".json").read_text())["fixture"].get("articulation"):
        raise ValueError("This fixture must pass R0 structural validation before remeshing.")
    run(load_frozen_body(args.frozen),np.load(args.r0),args.output,args.scheme,args.iterations)
    try:
        from resource import getrusage,RUSAGE_SELF
        rss = getrusage(RUSAGE_SELF).ru_maxrss if sys.platform=="linux" else None
    except ImportError:
        rss = None
    print(json.dumps({"case":args.r0.stem,"scheme":args.scheme,"seconds":perf_counter()-start,
                      "linux_peak_rss_kib":rss}),flush=True)


if __name__=="__main__":
    main()
