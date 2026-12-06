"""Canonical transfer through independent source landmarks and regional evidence."""
from time import perf_counter

import numpy as np
from scipy.optimize import minimize
from scipy.spatial import cKDTree

from ..hybrid.ffd import Lattice
from ..hybrid.geometry import local_displacement, packed_skin, transverse_crossings
from ..native_rig import rebind_joints, validate_rebind
from .measure import anatomical_regions, measure
from .stance import articulate, guide_directions


def native_guides(body, points, used):
    rig = body["rig"]
    joints = rebind_joints(rig, points)
    lo, hi = points[used, 1].min(), points[used, 1].max()
    def head(name):
        return joints[rig["bones"][name]["head"]]

    p = {}
    for side in ("L", "R"):
        for name, bone in (("shoulder", "upperarm01"), ("elbow", "lowerarm01"), ("wrist", "wrist"),
                           ("hip", "upperleg01"), ("knee", "lowerleg01"), ("ankle", "foot")):
            p[f"{name}.{side}"] = head(f"{bone}.{side}")
        sign = 1 if side == "L" else -1
        hand_vertices = points[used][(points[used, 0] - p[f"wrist.{side}"][0])*sign > 0]
        p[f"hand.{side}"] = np.median(hand_vertices, axis=0)
        foot = points[used][(points[used, 1] < lo+.04*(hi-lo)) & (points[used, 0]*sign > 0)]
        p[f"toe.{side}"] = np.median(foot[foot[:, 2] >= np.quantile(foot[:, 2], .80)], axis=0)
    p["neck"] = head("neck01")
    p["head_base"] = p["neck"] + np.array([0, (hi-lo)*.035, 0])
    tip = points[used][points[used, 1] >= hi-.006*(hi-lo)]
    p["head_top"] = np.median(tip, axis=0)
    return p


def groups(points, regions, height):
    keys = ("upper_torso", "head", "neck", "upper_arm.L", "upper_arm.R", "forearm.L", "forearm.R",
            "hand.L", "hand.R", "thigh.L", "thigh.R", "calf.L", "calf.R", "foot.L", "foot.R")
    pelvis = regions["pelvis"].start
    costs = []
    for key in keys:
        region = regions[key]
        start = pelvis if key == "upper_torso" else region.start
        d = region.stop-start
        along = np.clip((points-start) @ d / (d @ d), 0, 1)
        radius = .122 if key == "upper_torso" else .049 if key.startswith(("thigh", "head")) else .032
        costs.append(np.linalg.norm(points-start-along[:, None]*d, axis=1)/height/radius)
    distance = np.stack(costs, axis=1)
    distance -= distance.min(axis=1, keepdims=True)
    weights = np.exp(-3.2*distance)
    return keys, weights/weights.sum(axis=1, keepdims=True)


def profile_objective(src, dst, height):
    sections, regions, missing = [], [], 0
    for name in src:
        source, target = src[name], dst[name]
        for a,b in zip(source["sections"], target["sections"]):
            if a is None:
                continue
            if b is None:
                missing += 1
                sections.append(1.)
                continue
            # Normalize each term by anatomical scale, using comparable floors.
            c = (a["circumference"]-b["circumference"])/max(a["circumference"], .04*height)
            w = (np.array(a["width_depth"])-b["width_depth"])/np.maximum(a["width_depth"], .025*height)
            scale = max(a["area"], .00025*height**2)
            sections.append(.35*abs(c) + .40*np.mean(np.abs(w)) + .25*abs(a["area"]-b["area"])/scale)
        if source["volume"] is not None:
            v = target["volume"]
            regions.append(1. if v is None else abs(v-source["volume"])/max(source["volume"], 1e-5*height**3))
    return float(np.mean(sections)) if sections else 1., float(np.mean(regions)) if regions else 1., missing


def fit(body, basis, source, source_faces, landmarks, *, budget=60, passes=2, protected=True, fixed_stance=False):
    start = perf_counter()
    faces = np.array([[i for i,_ in f["corners"]] for f in body["mesh"]["faces"] if f["group"]=="body"])
    triangles = faces[:, [[0,1,2], [0,2,3]]].reshape(-1,3)
    used = np.unique(faces)
    target_height = float(np.ptp(source[:, 1]))
    source_regions = anatomical_regions(landmarks)
    directions = guide_directions(landmarks) if fixed_stance else {}
    packed = packed_skin(body) if fixed_stance else {}

    def evaluate_stance(points):
        return articulate(body,points,directions,packed) if fixed_stance else points
    selected = ("pelvis", "waist", "abdomen", "chest", "breast.L", "gluteal.L", "calf.L", "thigh.L")
    src_profiles = {key:measure(source, source_faces, source_regions[key], intervals=2) for key in selected}
    labels, source_weights = groups(source, source_regions, target_height)
    trees = [cKDTree(source[source_weights[:, j] >= .14]) for j in range(len(labels))]
    history, proposals = [], []
    def align(v):
        # The fixture specifies known orientation and scale. The frozen template
        # and reference use the same floor and mediolateral origin.
        v = v.copy()
        v[:, 1] -= v[used, 1].min()
        return v

    def residual(points, region_map):
        _, weights = groups(points[used], region_map, target_height)
        surface = np.zeros(len(used))
        delta = np.zeros((len(used), 3))
        for i, tree in enumerate(trees):
            if not tree.n:
                continue
            mask = weights[:, i] >= .09
            d, ids = tree.query(points[used][mask])
            surface[mask] += weights[mask, i] * d
            delta[mask] += weights[mask, i,None] * (tree.data[ids]-points[used][mask])
        return surface, delta

    def score(p, measurements=True):
        neutral = p
        p = evaluate_stance(p)
        rg = anatomical_regions(native_guides(body, p, used))
        surface, delta = residual(p, rg)
        # Reverse term prevents discarding neck/thigh etc. with poor correspondence.
        reverse = cKDTree(p[used]).query(source[::3])[0]
        surface_score = (.55*np.mean(surface)+.45*np.mean(reverse))/target_height
        profiles = {key:measure(p, triangles, rg[key], intervals=2) for key in selected} if measurements else {}
        sections, volume, missing = profile_objective(src_profiles, profiles, target_height) if measurements else (0.,0.,0)
        # Enclosed cross-section integrals contribute directly, not extent proxies.
        total = surface_score + .010*sections + .005*volume
        if fixed_stance:
            _, linear = articulate(body,neutral,directions,packed,matrices=True)
            stable = np.linalg.det(linear[used]) > .3
            delta[~stable] = 0.
            delta[stable] = np.linalg.solve(linear[used][stable], delta[stable,:,None])[...,0]
        return float(total), {"surface":float(surface_score), "sections":sections, "volume":volume, "missing":missing}, delta

    initial = align(basis.evaluate({}))
    nominal = native_guides(body, initial, used)
    pelvis_z = lambda q: (q["hip.L"][2]+q["hip.R"][2])/2
    depth_shift = float(pelvis_z(landmarks)-pelvis_z(nominal)) if protected else 0.
    initial[:,2] += depth_shift
    sex_width = np.ptp(source[:, 0])/target_height
    # Sex-expression parameter is a fitted geometric control, not a classification.
    seed_controls = basis.initial | {"Age":.5, "Weight":float(np.clip(.4+(sex_width-.48)*2,.20,.8))}
    best = (float("inf"), seed_controls, initial)
    def evaluate(parameters):
        nonlocal best
        p = align(basis.evaluate(parameters))
        p[:,2] += depth_shift
        cost, row, _ = score(p)
        history.append({"loss":cost,"terms":row,"controls":{k:float(v) for k,v in parameters.items() if v != basis.initial[k]}})
        if cost < best[0]:
            try:
                validate_rebind(body, p)
            except ValueError:
                return cost + .10
            best = (cost, dict(parameters), p)
        return cost

    for sex in (.17, .5, .83):
        evaluate(seed_controls | {"Gender":sex})
    globals_ = [k for k in ("Gender","Weight","Muscle","Height","BodyProportions","BreastSize","BreastFirmness") if k in basis.globals]
    regional = [k for k in basis.regional if any(term in k for term in ("bust","waist","hips","torso-scale","upperarm","thigh","calf"))][:8]
    blocks = [globals_, regional, globals_[:5]]
    for index, keys in enumerate(blocks):
        if not keys:
            continue
        anchor = best[1]
        bounds = [(.06,.94) if k in basis.globals else (-.70,.70) for k in keys]
        def objective(x):
            return evaluate(anchor | dict(zip(keys,x)))
        minimize(objective, [anchor[k] for k in keys], method="Powell", bounds=bounds,
                 options={"maxfev": max(10, budget//len(blocks)), "xtol": .04, "ftol": .002})
    native = best[2]
    selected_points = native
    current, terms, delta = score(native)
    inherited = transverse_crossings(native, triangles, lambda: None)
    if passes:
        for index in range(passes):
            dims = (4, 6, 4) if not index else (6, 9, 5)
            grid = Lattice(selected_points, dims)
            increments = delta.copy()
            if protected:
                dest = anatomical_regions(native_guides(body, selected_points, used))
                names, confidence = groups(selected_points[used], dest, target_height)
                retain = np.sum(confidence[:,[i for i,n in enumerate(names) if
                                            n.split(".")[0] in {"head","hand","foot","neck"}]],axis=1)
                increments *= (1-.90*retain[:,None])
                limit = .04*target_height
                increments *= np.minimum(1,limit/np.maximum(np.linalg.norm(increments,axis=1),1e-10))[:,None]
            controls = grid.solve(used, increments, np.full(len(used), 1.))
            for step in ((1., .50, .25, .125, .0625) if protected else (1., .50, .25, .125)):
                determinant = grid.min_determinant(controls*step)
                row = {"lattice":dims,"step":step,"sampled_min_determinant":determinant}
                proposals.append(row)
                if determinant < .30:
                    row["outcome"]="jacobian"
                    continue
                candidate = selected_points + grid.basis @ (controls*step)
                try:
                    validate_rebind(body, candidate)
                except ValueError as error:
                    row["outcome"]=str(error)
                    continue
                cost, new_terms, new_delta = score(candidate)
                row["loss"]=cost
                if cost >= current:
                    row["outcome"]="objective"
                    continue
                crossings = transverse_crossings(candidate, triangles, lambda: None)
                if crossings-inherited:
                    row.update(outcome="new_crossings",count=len(crossings-inherited),
                               example_pairs=sorted(crossings-inherited)[:20])
                    continue
                selected_points, current, terms, delta = candidate, cost, new_terms, new_delta
                inherited = crossings
                row["outcome"]="accepted"
                break
    if protected and passes:
        # Regional constraints influence a continuous screened field on native
        # adjacency. The update is limited and tested on the same anatomical objective.
        displacement = local_displacement(triangles,len(selected_points),used,delta*(1-.90*retain[:,None]),
                                          np.ones(len(used))*3)
        peak = np.linalg.norm(displacement,axis=1).max()
        displacement *= min(1.,.004*target_height/max(peak,1e-10))
        candidate = selected_points.copy()
        candidate[used] += displacement
        row = {"lattice":"regional Laplacian","step":1.}
        proposals.append(row)
        try:
            validate_rebind(body,candidate)
            cost, new_terms, _ = score(candidate)
            if cost >= current:
                row["outcome"]="objective"
            else:
                crossing = transverse_crossings(candidate,triangles,lambda:None)
                if crossing-inherited:
                    row.update(outcome="new_crossings",count=len(crossing-inherited),
                               example_pairs=sorted(crossing-inherited)[:20])
                else:
                    selected_points,current,terms,inherited = candidate,cost,new_terms,crossing
                    row["outcome"]="accepted"
        except ValueError as error:
            row["outcome"]=str(error)
    registers = {}
    posed_final = evaluate_stance(selected_points)
    final_regions = anatomical_regions(native_guides(body, posed_final, used))
    for name,r in source_regions.items():
        registers[name] = {"start":r.start.tolist(),"stop":r.stop.tolist(),"axes":r.frame()[0].tolist(),
                           "reference":measure(source,source_faces,r,details=True),
                           "final":measure(posed_final,triangles,final_regions[name],details=True)}
    return {"initial":evaluate_stance(initial),"native":evaluate_stance(native),"regional":posed_final,
            "neutral":selected_points,"faces":triangles,"used":used,
            "source_weights":source_weights,"source_label_names":labels,"regions":registers,
            "history":history,"proposals":proposals,"seconds":perf_counter()-start,"objective":current,
            "terms":terms,"remaining_crossings":len(inherited),"fixed_depth_translation_dm":depth_shift,"fixed_stance_control":fixed_stance}
