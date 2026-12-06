"""Closest points on triangles and compatible observations for sparse fitting."""
import numpy as np
from scipy.spatial import cKDTree


class TriangleSurface:
    """Prune exact point-to-triangle search with enclosing centroid spheres."""

    def __init__(self, vertices, faces):
        self.triangles = vertices[faces]
        self.vertices = cKDTree(vertices[np.unique(faces)])
        self.centers = self.triangles.mean(axis=1)
        self.tree = cKDTree(self.centers)
        self.radii = np.linalg.norm(self.triangles-self.centers[:,None],axis=-1).max(axis=1)
        self.max_radius = self.radii.max()
        a,b,c = self.triangles.transpose(1,0,2)
        normals = np.cross(b-a,c-a)
        self.normals = normals/np.maximum(np.linalg.norm(normals,axis=1)[:,None],1e-14)

    def closest(self, points):
        """Return point, triangle ID, barycentric coordinates and distance."""
        nearest, _ = self.vertices.query(points)
        selected = np.empty((len(points),3))
        bary = np.empty_like(selected)
        triangles = np.empty(len(points),dtype=int)
        for start in range(0,len(points),128):
            stop = min(start+128,len(points))
            p = points[start:stop]
            bounds = nearest[start:stop]+1e-10
            hits = self.tree.query_ball_point(p,bounds+self.max_radius)
            lengths = np.fromiter(map(len,hits),dtype=int)
            owner = np.repeat(np.arange(len(p)),lengths)
            face = np.concatenate(hits).astype(int)
            keep = np.linalg.norm(self.centers[face]-p[owner],axis=1)<=self.radii[face]+bounds[owner]
            owner, face = owner[keep],face[keep]
            projection, weights = project_triangles(p[owner],self.triangles[face])
            cost = np.sum((projection-p[owner])**2,axis=1)
            # Sorting by owner and distance keeps a deterministic lowest index on ties.
            order = np.lexsort((face,cost,owner))
            first = order[np.r_[True,owner[order][1:]!=owner[order][:-1]]]
            selected[start:stop], bary[start:stop], triangles[start:stop] = projection[first],weights[first],face[first]
        return selected,triangles,bary,np.linalg.norm(selected-points,axis=1)


def project_triangles(points, triangles):
    """Vectorized Euclidean projection, including the three boundary segments."""
    a,b,c = triangles.transpose(1,0,2)
    u,v,w = b-a,c-a,points-a
    dot = lambda p,q: np.einsum("ij,ij->i",p,q)
    uu,uv,vv,uw,vw = dot(u,u),dot(u,v),dot(v,v),dot(u,w),dot(v,w)
    det = uu*vv-uv**2
    valid = det > 1e-20
    f = (uw*vv-vw*uv)/np.where(valid,det,1)
    g = (vw*uu-uw*uv)/np.where(valid,det,1)
    interior = np.column_stack((1-f-g,f,g))
    weights = [interior]
    for i,j in ((0,1),(1,2),(2,0)):
        start,end = triangles[:,i],triangles[:,j]
        delta = end-start
        fraction = np.clip(dot(points-start,delta)/np.maximum(dot(delta,delta),1e-20),0,1)
        edge = np.zeros_like(interior)
        edge[:,i],edge[:,j] = 1-fraction,fraction
        weights.append(edge)
    weights = np.stack(weights,axis=1)
    candidates = weights @ triangles
    distances = np.sum((candidates-points[:,None])**2,axis=-1)
    distances[~(valid & (interior>=0).all(axis=1)),0] = np.inf
    idx = np.arange(len(points))
    best = distances.argmin(axis=1)
    return candidates[idx,best],weights[idx,best]


def vertex_observation_weights(vertices, faces):
    """Lumped adjacent triangle areas and area-weighted vertex normals."""
    a,b,c = vertices[faces].transpose(1,0,2)
    normals = np.cross(b-a,c-a)
    vertex_normals = np.zeros_like(vertices)
    weight = np.zeros(len(vertices))
    for corner in faces.T:
        np.add.at(vertex_normals,corner,normals)
        np.add.at(weight,corner,np.linalg.norm(normals,axis=1)/6)
    return weight,vertex_normals/np.maximum(np.linalg.norm(vertex_normals,axis=1)[:,None],1e-14)


def extend_to_locators(base, deformed, observed, locators, *, neighbors=24, bound_to_observed=False):
    """Transport internal joint locators by the locally fitted surface motion."""
    missing = np.setdiff1d(locators,observed)
    moved = deformed.copy()
    if not len(missing):
        return moved
    if not len(observed) or neighbors<1:
        raise ValueError("Locator transport requires observed surface vertices.")
    count = min(neighbors,len(observed))
    distance,indices = cKDTree(base[observed]).query(base[missing],k=np.arange(1,count+1))
    indices = observed[indices]
    scale = np.maximum(distance[:,-1:],1e-8)
    offset = (base[indices]-base[missing,None])/scale[:,:,None]
    design = np.concatenate((np.ones(offset.shape[:2]+(1,)),offset),axis=2)
    weights = 1/(.12+(distance/scale)**2)
    lhs = design.transpose(0,2,1) @ (weights[:,:,None]*design)
    lhs += .002*np.eye(4)[None]*np.array([0,1,1,1])
    delta = deformed[indices]-base[indices]
    rhs = design.transpose(0,2,1) @ (weights[:,:,None]*delta)
    motion = np.linalg.solve(lhs,rhs)[:,0]
    if bound_to_observed:
        # Internal locators can be far off the local surface plane. Keep their
        # extrapolated motion within the measured displacement envelope.
        motion = np.clip(motion,delta.min(axis=1),delta.max(axis=1))
    moved[missing] = base[missing]+motion
    return moved
