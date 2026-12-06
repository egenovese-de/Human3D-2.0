"""Execute R0 exact-correspondence capacity and progressive guard ablations."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import numpy as np
from scipy.optimize import least_squares
from scipy.sparse.linalg import lsqr

from human3d.experimental import NativeBasis
from human3d.frozen_body import load_frozen_body
from human3d.hybrid.ffd import Lattice
from human3d.hybrid.geometry import packed_skin, transverse_crossings
from human3d.native_rig import rebind_joints, validate_pose, validate_rebind
from human3d.regional_xp.recovery import DisplacementSolver
from human3d.regional_xp.stance import articulate


NATIVE_KEYS = ("Gender", "Age", "Height", "Weight", "Muscle", "BodyProportions",
               "BreastSize", "BreastFirmness")
NATIVE = {"BreastSize": .68, "BreastFirmness": .63}


def smooth_fields(base, height, floor):
    x, y, z = (base / height).T
    y -= floor / height
    # Analytic displacement fields independent of the FFD lattice.
    def patch(cx, cy, cz, wx, wy, wz):
        return np.exp(-((x-cx)/wx)**2-((y-cy)/wy)**2-((z-cz)/wz)**2)

    zero = np.zeros(len(base))
    abdomen = np.stack((.028*x*patch(0,.57,0,.18,.12,.17), zero, .029*patch(0,.57,.058,.13,.09,.078)), 1)
    chest = np.stack((zero, .005*patch(0,.71,.07,.17,.08,.07),
                      .025*sum(patch(s*.065,.71,.063,.050,.073,.077) for s in (-1,1))), 1)
    pelvis = np.stack((.010*sum(s*patch(s*.089,.52,-.02,.08,.10,.12) for s in (-1,1)), zero,
                       -.023*sum(patch(s*.056,.47,-.05,.08,.11,.08) for s in (-1,1))), 1)
    limb = np.stack((.011*sum(s*patch(s*.10,.29,.02,.08,.13,.10) for s in (-1,1)), zero,
                     .021*sum(patch(s*.067,.37,.025,.065,.13,.076) for s in (-1,1))), 1)
    return {name: height*field for name, field in
            (("abdomen", abdomen), ("chest", chest), ("pelvis", pelvis),
             ("limb", limb), ("combined", abdomen+chest+pelvis+limb))}


def triangle_inversions(base, candidate, faces):
    def normals(points):
        a,b,c = points[faces].transpose(1,0,2)
        return np.cross(b-a,c-a)
    old, new = normals(base), normals(candidate)
    return int(np.count_nonzero((np.linalg.norm(old,axis=1) > 1e-6) &
                               (np.einsum("ij,ij->i",old,new) <= 0)))


def collision_report(vertices, triangles, pairs):
    rows = []
    for i, j in sorted(pairs):
        a, b = vertices[triangles[[i, j]]]
        def straddle(points, plane):
            normal = np.cross(plane[1]-plane[0],plane[2]-plane[0])
            d = (points-plane[0]) @ normal / max(np.linalg.norm(normal), 1e-12)
            return max(0., min(float(d.max()),float(-d.min())))
        rows.append({"pair":[i,j],"center":np.mean(np.r_[a,b],axis=0).tolist(),
                     "plane_straddle_dm":min(straddle(a,b),straddle(b,a))})
    return rows


def pose_direction(body, base):
    rig = body["rig"]
    joints = rebind_joints(rig, base)
    direction = {}
    angle = np.deg2rad(12)
    for side, sign in (("L",1),("R",-1)):
        bone = rig["bones"][f"lowerarm01.{side}"]
        v = joints[bone["tail"]]-joints[bone["head"]]
        direction[f"lowerarm01.{side}"] = v*np.cos(angle)+np.cross([sign,0,0],v)*np.sin(angle)+np.array([v[0],0,0])*(1-np.cos(angle))
    return direction


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--case", action="append", choices=("native","abdomen","chest","pelvis","limb","combined"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    body = load_frozen_body(args.frozen)
    basis = NativeBasis(args.runtime, body)
    base = basis.evaluate({})
    quads = np.array([[i for i,_ in face["corners"]] for face in body["mesh"]["faces"] if face["group"]=="body"])
    faces = quads[:,[[0,1,2],[0,2,3]]].reshape(-1,3)
    ids = np.unique(faces)
    floor = base[ids,1].min()
    height = np.ptp(base[ids,1])
    packed = packed_skin(body)
    fixed_pose = pose_direction(body,base)

    def crossings(v):
        return transverse_crossings(v,faces,lambda: None)
    inherited = crossings(base)
    base_posed = articulate(body,base,fixed_pose,packed)
    inherited_posed = crossings(base_posed)

    def screen(points, *, full=True):
        inversion = triangle_inversions(base,points,faces)
        exact = crossings(points)
        added = exact-inherited
        removed = inherited-exact
        remaining = exact & inherited
        report = {"new_inversions":inversion,"new_crossings":collision_report(points,faces,added),
                  "removed_crossings":len(removed),"inherited_remaining":len(remaining)}
        try:
            validate_rebind(body,points)
            report["rebind"] = True
        except ValueError as exc:
            report["rebind"] = str(exc)
        report["neutral_valid"] = not (inversion or added) and report["rebind"] is True
        if full and report["neutral_valid"]:
            posed = articulate(body,points,fixed_pose,packed)
            try:
                validate_pose(body,points,posed)
                report["posed_new_crossings"] = collision_report(posed,faces,crossings(posed)-inherited_posed)
                report["posed_new_inversions"] = triangle_inversions(base_posed,posed,faces)
                report["articulation"] = not (report["posed_new_crossings"] or report["posed_new_inversions"])
            except ValueError as exc:
                report["articulation"] = str(exc)
        return report

    targets = {"native":basis.evaluate(NATIVE)-base} | smooth_fields(base,height,floor)
    lattice = Lattice(base,(6,9,5))
    design = lattice.basis[ids]
    solver = DisplacementSolver(faces,len(base))
    scalars = NATIVE_KEYS
    colliders = set(vertex for pair in inherited | inherited_posed for tri in pair for vertex in faces[tri])
    registry = args.runtime/"native-registry.json"
    provenance = {"body_sha256":sha256(args.frozen.read_bytes()).hexdigest(),
                  "registry_sha256":sha256(registry.read_bytes()).hexdigest(),
                  "baseline_neutral_crossings":collision_report(base,faces,inherited),
                  "baseline_pose_crossings":collision_report(base_posed,faces,inherited_posed),
                  "pose":"12 degree forearm direction control"}
    (args.output/"provenance.json").write_text(json.dumps(provenance,indent=2))
    for name in args.case or targets:
        delta = targets[name]
        started = perf_counter()
        target_fit = base + delta
        fixture_check = screen(target_fit)
        if not fixture_check["neutral_valid"] and name != "native":
            # Use a fixed protected domain near pre-existing contacts. Select a
            # valid reference once, then use that exact mesh for all candidates.
            from scipy.spatial import cKDTree
            distance = cKDTree(base[list(colliders)]).query(base)[0] if colliders else np.full(len(base),height)
            protect = np.clip(distance/(.025*height),0,1)
            protect = protect*protect*(3-2*protect)
            target_fit = base + delta*protect[:,None]
            fixture_check = screen(target_fit)
        delta = target_fit-base
        data = {"source":target_fit,"source_faces":faces,"faces":faces,"initial":base,"O0":target_fit}
        rows = {"fixture":fixture_check,"candidates":{}}
        if name == "native":
            rows["reference_native_controls"] = NATIVE

        def native_residual(parameters):
            return ((basis.evaluate(dict(zip(scalars,parameters)))-target_fit)[ids]/height).ravel()
        tune = least_squares(native_residual,np.full(len(scalars),.52),bounds=(.04,.96),max_nfev=45,
                             ftol=1e-7,xtol=1e-7,gtol=1e-7)
        data["O1"] = basis.evaluate(dict(zip(scalars,tune.x)))
        rows["native_search"] = {"evaluations":tune.nfev,"controls":dict(zip(scalars,tune.x.tolist()))}
        coefficient = np.column_stack([lsqr(design,delta[ids,i],atol=1e-9,btol=1e-9,iter_lim=650)[0] for i in range(3)])
        data["O2"] = base+lattice.basis@coefficient
        penalized = lattice.solve(ids,delta[ids],np.ones(len(ids)))
        data["O2_regularized"] = base+lattice.basis@penalized
        for key,controls in (("O2",coefficient),("O2_regularized",penalized)):
            rows["candidates"][key] = screen(data[key]) | {"sampled_min_determinant":lattice.min_determinant(controls)}
        weights = np.ones(len(base))
        data["O3"] = base+solver.fit(delta,weights,smoothness=0.)
        rows["candidates"]["O3"] = screen(data["O3"],full=False)
        data["O4_regularized"] = base+solver.fit(delta,weights,smoothness=.22)
        rows["candidates"]["O4_regularized"] = screen(data["O4_regularized"])
        data["O4"] = base
        rows["guard_history"] = []
        for smoothness in (.22,.12,.06,.025):
            update = solver.fit(delta,weights,smoothness=smoothness)
            for step in (1.,.75,.5,.25):
                p = base+step*update
                check = screen(p)
                rows["guard_history"].append({"smoothness":smoothness,"step":step,"report":check})
                if check.get("articulation") is True:
                    if np.linalg.norm(p-target_fit) < np.linalg.norm(data["O4"]-target_fit):
                        data["O4"] = p
                        rows["candidates"]["O4"] = check | {"smoothness":smoothness,"step":step}
                    break
            if rows["candidates"].get("O4",{}).get("step")==1.:
                break
        if "O4" not in rows["candidates"]:
            rows["candidates"]["O4"] = {"retained_initial":True}
        rows["seconds"] = perf_counter()-started
        np.savez_compressed(args.output/(name+".npz"),**data)
        (args.output/(name+".json")).write_text(json.dumps(rows,indent=2))
        print(name,fixture_check["neutral_valid"],fixture_check.get("articulation"),
              rows["candidates"]["O4"].get("step"),round(rows["seconds"],2),flush=True)


if __name__=="__main__":
    main()
