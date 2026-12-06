"""R1 same-morphology transfer with independently scored source subdivisions."""
import argparse
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
from scipy.sparse import csr_matrix, eye, vstack
from scipy.spatial import cKDTree

from human3d.frozen_body import load_frozen_body
from human3d.hybrid.geometry import packed_skin, transverse_crossings
from human3d.native_rig import validate_pose, validate_rebind
from human3d.regional_xp.measure import anatomical_regions, measure
from human3d.regional_xp.recovery import DisplacementSolver
from human3d.regional_xp.recovery_measure import pelvic_compartments
from human3d.regional_xp.stance import articulate
from human3d.regional_xp.surface_correspondence import TriangleSurface, extend_to_locators, vertex_observation_weights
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


def measures(body, points, faces, used, *, section_depth=False):
    guides = native_guides(body,points,used)
    regions = anatomical_regions(guides)
    principal = ("chest","waist","pelvis","upper_arm.L","upper_arm.R","thigh.L","thigh.R","calf.L","calf.R")
    volumes = ("chest","abdomen","breast.L","breast.R","calf.L","calf.R","thigh.L","thigh.R")
    lengths = ("upper_arm.L","upper_arm.R","forearm.L","forearm.R","thigh.L","thigh.R","calf.L","calf.R")
    values = {key:measure(points,faces,regions[key],intervals=8)
              for key in {*principal,*volumes,*lengths}}
    pelvis = pelvic_compartments(points,faces,guides,intervals=32,
                                 depth_divider="section_midrange" if section_depth else "landmark")
    return {
        "circumference":{key:row["circumference"] if row else None
                         for key in principal for row in (values[key]["sections"][4],)},
        "volume":{key:values[key]["volume"] for key in volumes} |
                 {key:value["volume"] for key,value in pelvis.items()},
        "length":{key:values[key]["length"] for key in lengths},
    }


def run(body, data, output, scheme, iterations, previous=None, rebind_from=None, section_depth=False):
    base,target,faces = (data[key] for key in ("initial","source","faces"))
    used = np.unique(faces)
    height = np.ptp(target[used,1])
    locators = np.unique([i for ids in body["rig"]["joint_vertices"].values() for i in ids])
    def extend(fit):
        return extend_to_locators(base,fit,used,locators)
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

    def iterate(restricted, *, starting=None, correct_contacts=False):
        current = base.copy() if starting is None else starting.copy()
        if correct_contacts:
            rng = np.random.default_rng(42)
            triangle_area = np.linalg.norm(np.cross(ref.triangles[:,1]-ref.triangles[:,0],
                                                    ref.triangles[:,2]-ref.triangles[:,0]),axis=1)
            reverse_ids = rng.choice(len(ref.triangles),size=4500,p=triangle_area/triangle_area.sum())
            uv = rng.random((len(reverse_ids),2))
            uv = np.where(uv.sum(axis=1,keepdims=True)>1,1-uv,uv)
            reverse_points = np.einsum("ni,nij->nj",np.c_[1-uv.sum(axis=1),uv],ref.triangles[reverse_ids])
            forward_design = eye(len(base),format="csr")[used]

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
            smoothness = max(.08,.30*.63**step)
            if correct_contacts:
                initial_surface = TriangleSurface(current,faces)
                receiver,receiver_faces,receiver_bary,receiver_distance = initial_surface.closest(reverse_points)
                reverse_weight = np.minimum(1,.012*height/np.maximum(receiver_distance,1e-10))
                normal_ok = np.einsum("ij,ij->i",ref.normals[reverse_ids],initial_surface.normals[receiver_faces])>.20
                reverse_weights = .7*len(used)/len(reverse_points)*reverse_weight*normal_ok
                reverse_design = csr_matrix((receiver_bary.ravel(),(np.repeat(np.arange(len(reverse_points)),3),
                                             faces[receiver_faces].ravel())),shape=(len(reverse_points),len(base)))
                field = lattice.fit_surface_anchors(vstack((forward_design,reverse_design)),np.r_[delta[used],reverse_points-receiver],
                                                   np.r_[weights[used],reverse_weights],smoothness=smoothness)
            else:
                field = lattice.fit(delta,weights,smoothness=smoothness)
            row = {"step":step+1,"coverage":float(compatible.mean()),"normal_agreement":float(normal_match.mean()),
                   "weighted_mean_distance":float(np.average(distance,weights=area[used])),"attempts":[]}
            history.append(row)
            for fraction in (1.,.5,.25):
                candidate = extend(current+fraction*field)
                guard = geometry_guard(candidate)
                row["attempts"].append({"fraction":fraction,"guard":guard})
                if correct_contacts and guard["new_crossings"]:
                    # Retract only in neighborhoods of measured intersections.
                    # The target and original structural acceptance stay fixed.
                    for repair in range(3):
                        touched = np.unique(faces[[i for x in guard["new_crossings"] for i in x["pair"]]])
                        if not len(touched):
                            break
                        distance_to_contact = cKDTree(current[touched]).query(current)[0]
                        taper = np.clip(distance_to_contact/((.008+.004*repair)*height),0,1)
                        candidate = extend(current+(candidate-current)*(taper*taper*(3-2*taper))[:,None])
                        guard = geometry_guard(candidate)
                        row["attempts"].append({"fraction":fraction,"local_repair":repair+1,"guard":guard})
                        if guard["valid"]:
                            break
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

    if rebind_from is not None:
        if not np.array_equal(rebind_from["remeshed_faces"],subdivided) or not np.array_equal(rebind_from["source"],target):
            raise ValueError("Locator replay requires the same fixture and tessellation.")
        outputs = {key:extend(rebind_from[key]) for key in rebind_from.files if key in
                   ("O_bary","O_triangles","O_restricted","O_contact_corrected")}
        e_history,r_history,e_anchors,r_anchors = [],[],{},{}
    elif previous is None:
        estimated,e_history,e_anchors = iterate(False)
        restricted,r_history,r_anchors = iterate(True)
        outputs = {"initial":base,"O_exact":data["O4"],"O_bary":extend(bary),
                   "O_triangles":estimated,"O_restricted":restricted}
    else:
        if not np.array_equal(previous["remeshed_faces"],subdivided) or not np.array_equal(previous["source"],target):
            raise ValueError("Contact correction requires the same fixture and tessellation.")
        start_key = "O_contact_corrected" if "O_contact_corrected" in previous else "O_triangles"
        starting = extend(previous[start_key])
        corrected,r_history,r_anchors = iterate(True,starting=starting,correct_contacts=True)
        outputs = {"initial":starting,"O_contact_corrected":corrected}
        e_history,e_anchors = [],{}
    (output.parent).mkdir(parents=True,exist_ok=True)
    np.savez_compressed(output.with_suffix(".npz"),**outputs,source=target,source_faces=faces,faces=faces,
                        remeshed=points,remeshed_faces=subdivided,
                        **{prefix+"_"+name:a for prefix, rows in (("estimated",e_anchors),("restricted",r_anchors))
                           for name,a in rows.items()})
    report = {"scheme":scheme,"faces_source":len(faces),"faces_remeshed":len(subdivided),
              "pelvic_depth_divider":"section_midrange" if section_depth else "landmark",
              "reference":measures(body,target,faces,used,section_depth=section_depth),
              "estimated_history":e_history,"restricted_history":r_history,"lanes":{}}
    for key,fit in outputs.items():
        report["lanes"][key]={"measurements":measures(body,fit,faces,used,section_depth=section_depth),
                              "structure":geometry_guard(fit,posed=True)}
    output.with_suffix(".json").write_text(json.dumps(report,indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen",type=Path)
    parser.add_argument("r0",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--scheme",choices=("midpoint","centroid"),default="midpoint")
    parser.add_argument("--iterations",type=int,default=5)
    parser.add_argument("--section-depth",action="store_true")
    repair = parser.add_mutually_exclusive_group()
    repair.add_argument("--correct-from",type=Path)
    repair.add_argument("--rebind-from",type=Path)
    args = parser.parse_args()
    start = perf_counter()
    if not json.loads(args.r0.with_suffix(".json").read_text())["fixture"].get("articulation"):
        raise ValueError("This fixture must pass R0 structural validation before remeshing.")
    previous = np.load(args.correct_from) if args.correct_from else None
    rebind_from = np.load(args.rebind_from) if args.rebind_from else None
    run(load_frozen_body(args.frozen),np.load(args.r0),args.output,args.scheme,args.iterations,previous,rebind_from,args.section_depth)
    try:
        from resource import getrusage,RUSAGE_SELF
        rss = getrusage(RUSAGE_SELF).ru_maxrss if sys.platform=="linux" else None
    except ImportError:
        rss = None
    print(json.dumps({"case":args.r0.stem,"scheme":args.scheme,"seconds":perf_counter()-start,
                      "linux_peak_rss_kib":rss}),flush=True)


if __name__=="__main__":
    main()
