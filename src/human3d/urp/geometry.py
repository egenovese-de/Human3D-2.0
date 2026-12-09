"""URP common quadratic displacement objective and hierarchical solve.

E = native + photographic contour + anatomical point-to-plane +
    displacement continuity + visible normal tangent constraints.
All displacements live in the same native coordinate frame. A hierarchy
restricts the same variables to global similarity and anatomical skin
basis before solving at full native vertex resolution. No regional charts.
"""
from dataclasses import dataclass, asdict
from time import perf_counter

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import LinearOperator, cg

from ..xp.backend import check_cancel
from .anatomy import REGIONS, correspondence
from .visibility import silhouette_constraints, normal_observations, vertex_visibility


@dataclass(frozen=True)
class ObjectiveSettings:
    native: float = .25
    photo: float = 1.
    anatomy: float = .2
    continuity: float = .8
    detail: float = .35
    tolerance: float = 1e-6

    def __post_init__(self):
        values = (self.native,self.photo,self.anatomy,self.continuity,self.detail,self.tolerance)
        if not np.isfinite(values).all() or self.native <= 0 or min(values[1:5]) < 0 or not 0 < self.tolerance < 1:
            raise ValueError("Invalid URP objective weights or numerical tolerance.")


@dataclass
class UnifiedEvidenceModel:
    photo_delta: np.ndarray
    photo_weight: np.ndarray
    anatomy_points: np.ndarray
    anatomy_normals: np.ndarray
    anatomy_weight: np.ndarray
    membership: np.ndarray
    groups: np.ndarray
    detail_normals: np.ndarray
    detail_weight: np.ndarray
    visible: np.ndarray
    metadata: dict

    def persist(self, path):
        np.savez_compressed(path, photo_delta=self.photo_delta, photo_weight=self.photo_weight,
            anatomy_points=self.anatomy_points, anatomy_normals=self.anatomy_normals,
            anatomy_weight=self.anatomy_weight, membership=self.membership, groups=self.groups,
            detail_normals=self.detail_normals, detail_weight=self.detail_weight,
            visible=self.visible)


def fuse(vertices, faces, target, prior, cancel):
    photo, photo_weight, summary = silhouette_constraints(vertices,target)
    _,_,visible,back = vertex_visibility(vertices,target)
    normals, normal_weight = normal_observations(vertices,target)
    if prior is not None:
        points,directions,weights,membership,groups = correspondence(vertices,faces,prior,cancel)
        # Native geometry and learned photo predictions are correlated.
        # Prior is also photo-adapted. Downweight its visible-surface shape
        # attraction so individual observations can dominate.
        weights *= np.where(visible,.25,1.)
    else:
        points = vertices.copy()
        directions = np.zeros_like(vertices)
        weights = np.zeros(len(vertices))
        membership = np.zeros((len(vertices),len(REGIONS)),np.float32)
        membership[:,-1]=1.
        groups = np.full(len(vertices),len(REGIONS)-1,np.int16)
    return UnifiedEvidenceModel(photo,photo_weight,points,directions,weights,membership,groups,
        normals,normal_weight,visible,{"photo":summary,"visible_vertices":int(visible.sum()),
        "posterior_zbuffer_vertices":int(back.sum()),"prior_correspondences":int((weights>1e-8).sum()),
        "normal_observations":int((normal_weight>0).sum()),
        "back_normal_use":"persisted but not used: backside coordinate and subject fidelity unqualified",
        "correlation":"native occupancy and front normals share PIFuHD; pose and anatomy are photo-derived",
        "support":"canonical prior fitting only; direct surface transfer disabled"})


def unique_edges(faces):
    f = np.asarray(faces)
    edges = np.concatenate((f[:,[0,1]],f[:,[1,2]],f[:,[2,0]]))
    edges.sort(axis=1)
    edges = np.unique(edges,axis=0)
    return edges[edges[:,0]!=edges[:,1]]


class Objective:
    def __init__(self,vertices,faces,evidence,settings,cancel):
        self.vertices=np.asarray(vertices,dtype=float)
        self.evidence=evidence
        self.settings=settings
        self.cancel=cancel
        self.n=len(vertices)
        if not self.n:
            raise ValueError("Empty native vertex array.")
        self.edges=unique_edges(faces)
        self.i,self.j=self.edges.T
        degree=np.bincount(self.edges.ravel(),minlength=self.n)
        self.edge_factor=1/np.maximum(np.sqrt(degree[self.i]*degree[self.j]),1.)
        w=settings.continuity*self.edge_factor
        self.laplacian=sparse.coo_matrix((np.r_[w,w,-w,-w],
            (np.r_[self.i,self.j,self.i,self.j],np.r_[self.i,self.j,self.j,self.i])),
            shape=(self.n,self.n)).tocsr()
        self.photo_w=settings.photo*np.asarray(evidence.photo_weight)
        self.anatomy_w=settings.anatomy*np.asarray(evidence.anatomy_weight)
        self.anatomy_n=np.asarray(evidence.anatomy_normals)
        self.anatomy_offset=np.einsum("ij,ij->i",evidence.anatomy_points-self.vertices,self.anatomy_n)
        self.base_rhs=np.zeros_like(self.vertices)
        self.base_rhs[:,:2]=self.photo_w[:,None]*evidence.photo_delta
        self.base_rhs+= (self.anatomy_w*self.anatomy_offset)[:,None]*self.anatomy_n
        # Edge-normal residuals constrain the actual surface tangent directly.
        normals=evidence.detail_normals
        n=normals[self.i]+normals[self.j]
        length=np.linalg.norm(n,axis=1)
        support=np.minimum(evidence.detail_weight[self.i],evidence.detail_weight[self.j])
        selected=(support>0)&(length>1e-8)
        self.di,self.dj=self.i[selected],self.j[selected]
        self.dn=n[selected]/length[selected,None]
        self.dw=settings.detail*support[selected]*self.edge_factor[selected]
        self.offset=np.einsum("ij,ij->i",self.vertices[self.dj]-self.vertices[self.di],self.dn)
        self.detail_rhs=self._divergence((-self.dw*self.offset)[:,None]*self.dn)
        self.diag=np.full((self.n,3),settings.native)
        self.diag[:,:2]+=self.photo_w[:,None]
        self.diag+=self.anatomy_w[:,None]*self.anatomy_n**2
        self.diag+=self.laplacian.diagonal()[:,None]
        self.detail_diag=np.column_stack([np.bincount(self.di,weights=self.dw*self.dn[:,k]**2,minlength=self.n)
                          +np.bincount(self.dj,weights=self.dw*self.dn[:,k]**2,minlength=self.n) for k in range(3)])

    def _divergence(self,edge_vectors):
        return np.column_stack([np.bincount(self.dj,weights=edge_vectors[:,k],minlength=self.n)
                   -np.bincount(self.di,weights=edge_vectors[:,k],minlength=self.n) for k in range(3)])

    def matvec(self,delta,detail=True):
        check_cancel(self.cancel)
        d=np.asarray(delta).reshape(self.n,3)
        out=self.settings.native*d+self.laplacian@d
        out[:,:2]+=self.photo_w[:,None]*d[:,:2]
        out+=(self.anatomy_w*np.einsum("ij,ij->i",self.anatomy_n,d))[:,None]*self.anatomy_n
        if detail and len(self.di):
            projection=np.einsum("ij,ij->i",d[self.dj]-d[self.di],self.dn)
            out+=self._divergence((self.dw*projection)[:,None]*self.dn)
        return out

    def rhs(self,detail=True):
        return self.base_rhs+self.detail_rhs if detail else self.base_rhs

    def energy(self,delta,detail=True):
        d=np.asarray(delta)
        return {
            "native":float(self.settings.native*np.sum(d*d)),
            "photo":float(np.sum(self.photo_w[:,None]*(d[:,:2]-self.evidence.photo_delta)**2)),
            "anatomy":float(np.sum(self.anatomy_w*(np.einsum("ij,ij->i",d,self.anatomy_n)-self.anatomy_offset)**2)),
            "continuity":float(np.sum(d*(self.laplacian@d))),
            "detail":float(np.sum(self.dw*(np.einsum("ij,ij->i",d[self.dj]-d[self.di],self.dn)+self.offset)**2)) if detail else 0.}


def reduced_solve(objective,base,expand,restrict,count,detail=False):
    """Solve Galerkin restriction of the same quadratic; no separate correction objective."""
    rhs=restrict(objective.rhs(detail)-objective.matvec(base,detail))
    # Small dense system, minimum-norm solution when a basis is redundant.
    matrix=np.column_stack([restrict(objective.matvec(expand(np.eye(count)[i]),detail))
                           for i in range(count)])
    coefficient=np.linalg.lstsq(matrix,rhs,rcond=None)[0]
    return base+expand(coefficient)


@dataclass
class ReconstructedGeometry:
    vertices: np.ndarray
    faces: np.ndarray
    global_delta: np.ndarray
    regional_delta: np.ndarray
    final_delta: np.ndarray
    diagnostics: dict

    def persist(self,path):
        np.savez_compressed(path,global_delta=self.global_delta,regional_delta=self.regional_delta,
                            final_delta=self.final_delta)


def solve(vertices,faces,evidence,settings,cancel,progress=lambda _:None):
    started=perf_counter()
    op=Objective(vertices,faces,evidence,settings,cancel)
    n=op.n
    zero=np.zeros((n,3))
    center=op.vertices.mean(0)
    centered=op.vertices-center
    progress("URP unified objective · global structure")
    def expand(c):
        return c[:3]+c[3]*centered
    def restrict(d):
        return np.r_[d.sum(0),np.sum(centered*d)]
    global_delta=reduced_solve(op,zero,expand,restrict,4)
    check_cancel(cancel)
    progress("URP unified objective · anatomical regional morphology")
    membership=np.array(evidence.membership[:,:-1],dtype=np.float64,copy=True)
    membership*=np.sqrt(np.clip(evidence.anatomy_weight,0,1))[:,None]
    active=np.flatnonzero(np.any(membership>0,axis=0))
    regional=global_delta.copy()
    if len(active):
        basis=membership[:,active]
        regional=reduced_solve(op,global_delta,lambda c:basis@c.reshape(-1,3),
            lambda d:(basis.T@d).ravel(),3*len(active))
    check_cancel(cancel)
    progress("URP unified objective · full-resolution surface detail")
    rhs=op.rhs().ravel()
    operator=LinearOperator((3*n,3*n),matvec=lambda x:op.matvec(x).ravel(),dtype=np.float64)
    diagonal=(op.diag+op.detail_diag).ravel()
    preconditioner=LinearOperator(operator.shape,matvec=lambda x:x/diagonal,dtype=np.float64)
    iterations=0
    history=[]
    norm=max(float(np.linalg.norm(rhs)),np.finfo(float).tiny)
    last=-float("inf")
    def callback(x):
        nonlocal iterations,last
        check_cancel(cancel)
        iterations+=1
        now=perf_counter()
        if now-last>=5:
            rel=float(np.linalg.norm(rhs-operator@x)/norm)
            history.append({"iteration":iterations,"relative_residual":rel})
            progress(f"URP solver · iteration {iterations} · relative residual {rel:.3g} (not time progress)")
            last=now
    # scipy's default maxiter is proportional to the unknown count, not a
    # performance cap. Convergence is controlled by relative residual.
    if not np.any(rhs):
        flat=np.zeros_like(rhs)
        info=0
    else:
        flat,info=cg(operator,rhs,x0=regional.ravel(),rtol=settings.tolerance,atol=0,
                     M=preconditioner,callback=callback,maxiter=3*n)
    final=flat.reshape(n,3)
    if not np.isfinite(final).all():
        # A nonfinite solve is a technical failure, not a quality threshold.
        raise RuntimeError("Unified solver returned nonfinite displacement.")
    relative=float(np.linalg.norm(rhs-operator@flat)/norm) if np.any(rhs) else 0.
    energies={name:op.energy(d) for name,d in (("native",zero),("global",global_delta),
               ("regional",regional),("detail",final))}
    regions={}
    for i,name in enumerate(REGIONS):
        ids=evidence.groups==i
        if ids.any():
            regions[name]={"vertices":int(ids.sum()),"anatomy_supported":int((evidence.anatomy_weight[ids]>0).sum()),
                "photo_supported":int((evidence.photo_weight[ids]>0).sum()),"visible":int(evidence.visible[ids].sum()),
                "rms_displacement":{stage:float(np.sqrt(np.mean(np.sum(d[ids]**2,axis=1))))
                    for stage,d in (("global",global_delta),("regional",regional),("detail",final))}}
    diagnostics={"settings":asdict(settings),"solver":"CPU SciPy conjugate gradient on common SPD objective",
        "global_basis":"translation + isotropic scale","regional_basis":[REGIONS[i] for i in active],
        "iterations":iterations,"relative_residual":relative,"solver_info":int(info),"converged":info==0,
        "residual_history":history,"energies":energies,"normal_edge_constraints":len(op.di),
        "regions":regions,"seconds":perf_counter()-started,
        "interpretation":"Linearized one-pass correspondence objective; convergence is not anatomical fidelity"}
    return ReconstructedGeometry(op.vertices+final,np.asarray(faces),global_delta,regional,final,diagnostics)
