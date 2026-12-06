"""Section and volume measurements with explicit compartment semantics."""
import numpy as np

from .measure import area, clip, contains, section_loops


def closed_oriented(vertices, faces):
    """Check oriented edge incidence and finite, nondegenerate triangles."""
    if not len(faces) or not np.isfinite(vertices).all():
        return False
    points = vertices[faces]
    if np.any(np.linalg.norm(np.cross(points[:,1]-points[:,0],points[:,2]-points[:,0]),axis=1) < 1e-12):
        return False
    directed = faces[:,[[0,1],[1,2],[2,0]]].reshape(-1,2)
    _, inverse, count = np.unique(np.sort(directed,axis=1),axis=0,return_inverse=True,return_counts=True)
    orientation = np.where(directed[:,0] < directed[:,1],1,-1)
    return bool(np.all(count==2) and not np.bincount(inverse,weights=orientation).any())


def enclosed_volume(vertices, faces):
    """Signed surface integral for a closed oriented, intersection-free boundary.

    Edge closure is checked here. Callers must verify absence of crossings
    and consistent shell orientation before interpreting the result.
    """
    if not closed_oriented(vertices, faces):
        return None
    a,b,c = (vertices-vertices.mean(0))[faces].transpose(1,0,2)
    return float(np.einsum("ij,ij->i",a,np.cross(b,c)).sum()/6)


def measure_section(local, faces, level, *, tolerance, quadrant=(0,0), seeds=None,
                    depth_divider="landmark"):
    """Measure all material contours or shells selected by anatomical seeds."""
    loops = section_loops(local,faces,level,tolerance)
    if not loops:
        return None
    parents = [[j for j, other in enumerate(loops) if j!=i and contains(other,p[0])]
               for i,p in enumerate(loops)]
    if seeds is None:
        selected = set(range(len(loops)))
    else:
        roots = {i for seed in seeds for i,p in enumerate(loops) if not parents[i] and contains(p,seed)}
        selected = roots | {i for i, stack in enumerate(parents) if roots.intersection(stack)}
    depth_origin = 0.
    if selected and quadrant[1] and depth_divider=="section_midrange":
        z = np.concatenate([loops[i][:,1] for i in selected if not parents[i]])
        depth_origin = (z.min()+z.max())/2
    total, perimeter, clipped = 0., 0., []
    for i in sorted(selected):
        polygon = loops[i]-[0.,depth_origin]
        sign = (-1)**len(parents[i])
        for axis, side in enumerate(quadrant):
            polygon = clip(polygon,axis,side)
        if area(polygon) <= tolerance**2:
            continue
        total += sign*area(polygon)
        perimeter += np.linalg.norm(polygon-np.roll(polygon,1,axis=0),axis=1).sum()
        clipped.append(polygon)
    if total <= tolerance**2:
        return None
    return {"area":float(total), "boundary_length":float(perimeter) if quadrant==(0,0) else None,
            "contours":len(clipped), "holes":sum(len(parents[i])%2 for i in selected)}


def measure_compartment(vertices, faces, region, *, intervals=64, seeds=None,
                        depth_divider="landmark"):
    """Numerically integrate a landmark-bounded geometric compartment.

    Closure of the complete source is verified before reporting volume. For
    slice-only diagnostics of open meshes, section measurements remain available.
    """
    axes,length = region.frame()
    local = (vertices-region.start) @ axes.T
    tolerance = max(float(np.ptp(vertices,axis=0).max())*2e-6,1e-9)
    rows = []
    for fraction in np.linspace(0,1,intervals+1):
        anchors = seeds(fraction) if seeds is not None else None
        rows.append(measure_section(local,faces,fraction*length,tolerance=tolerance,
                                    quadrant=region.quadrant,seeds=anchors,depth_divider=depth_divider))
    watertight = closed_oriented(vertices,faces)
    result = {"sections":rows,"length":float(length),"oriented_boundary":watertight,"volume":None,
              "integration_delta":None,"status":"unavailable"}
    if not watertight or any(row is None for row in rows):
        return result
    areas = np.array([row["area"] for row in rows])
    volume = float((areas[:-1]+areas[1:]).sum()*length/(2*intervals))
    result.update(volume=volume,status="numerical geometric compartment",
                  integration_delta=(abs(volume-float((areas[:-2:2]+areas[2::2]).sum()*length/intervals))
                                     if intervals%2==0 else None))
    return result


def pelvic_compartments(vertices, faces, guides, *, intervals=64, depth_divider="landmark"):
    """Measure a pelvis slab and its two posterior portions across leg branching."""
    from .measure import Region

    left, right = guides["hip.L"], guides["hip.R"]
    center = (left+right)/2
    pelvic_axis = guides["neck"]-center
    bottom, top = center-.18*pelvic_axis, center+.16*pelvic_axis
    regions = (Region("pelvis",bottom,top),Region("gluteal.L",bottom,top,(1,-1)),
               Region("gluteal.R",bottom,top,(-1,-1)))
    axis, _ = regions[0].frame()

    def anchors(fraction):
        at = bottom+fraction*(top-bottom)
        seeds = [(0.,0.)]
        for hip, knee in zip((left,right),(guides["knee.L"],guides["knee.R"])):
            limb = knee-hip
            depth = limb @ axis[1]
            if abs(depth) <= 1e-8:
                continue
            t = ((at-hip) @ axis[1])/depth
            if -.35 <= t <= .7:
                position = (hip+t*limb-at) @ axis.T
                seeds.append(position[[0,2]])
        return seeds

    return {region.name:measure_compartment(vertices,faces,region,intervals=intervals,seeds=anchors,
                                            depth_divider=depth_divider)
            for region in regions}
