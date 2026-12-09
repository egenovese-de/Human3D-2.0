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
from .anatomy import REGIONS, correspondence, volumetric_constraints, StructuralReference, profile_constraints, vertex_normals
from .visibility import silhouette_constraints, calibrated_normals, vertex_visibility


@dataclass(frozen=True)
class ObjectiveSettings:
    native: float = .25
    photo: float = 1.
    anatomy: float = .2
    continuity: float = .8
    detail: float = .35
    tolerance: float = 1e-6
    volume: float = .25
    normal_length_fraction: float = .012
    continuity_length_fraction: float = .008
    outer_iterations: int = 2
    outer_tolerance_fraction: float = .0002
    multiview: float = 3.0

    def __post_init__(self):
        values = (self.native,self.photo,self.anatomy,self.continuity,self.detail,self.tolerance,self.multiview)
        if not np.isfinite(self.multiview) or self.multiview<0:
            raise ValueError("Invalid multiview evidence weight.")
        if not np.isfinite(values).all() or self.native <= 0 or min(values[1:5]) < 0 or not 0 < self.tolerance < 1:
            raise ValueError("Invalid URP objective weights or numerical tolerance.")
        if not np.isfinite((self.volume,self.normal_length_fraction,self.continuity_length_fraction,self.outer_tolerance_fraction)).all() or self.volume<0 or min(self.normal_length_fraction,self.continuity_length_fraction,self.outer_tolerance_fraction)<=0 or type(self.outer_iterations) is not int or self.outer_iterations<1:
            raise ValueError("Invalid URP reconstruction scales or iteration budget.")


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
    volume_directions: np.ndarray | None = None
    volume_offsets: np.ndarray | None = None
    volume_weights: np.ndarray | None = None
    normal_sides: np.ndarray | None = None
    local_active: np.ndarray | None = None
    support_matrix: np.ndarray | None = None
    support_rhs: np.ndarray | None = None
    support_constant: np.ndarray | None = None
    support_weight: np.ndarray | None = None
    support_owner: np.ndarray | None = None

    def persist(self, path):
        np.savez_compressed(path, photo_delta=self.photo_delta, photo_weight=self.photo_weight,
            anatomy_points=self.anatomy_points, anatomy_normals=self.anatomy_normals,
            anatomy_weight=self.anatomy_weight, membership=self.membership, groups=self.groups,
            detail_normals=self.detail_normals, detail_weight=self.detail_weight,
            visible=self.visible, **{name:value for name,value in (
                ('volume_directions',self.volume_directions),('volume_offsets',self.volume_offsets),
                ('volume_weights',self.volume_weights),('normal_sides',self.normal_sides),('local_active',self.local_active),
                ('support_matrix',self.support_matrix),('support_rhs',self.support_rhs),
                ('support_constant',self.support_constant),('support_weight',self.support_weight),
                ('support_owner',self.support_owner)) if value is not None})


def fuse(vertices, faces, target, prior, cancel, *, calibration=None, local=False, supporting=()):
    photo, photo_weight, summary = silhouette_constraints(vertices,target)
    _,_,visible,back = vertex_visibility(vertices,target)
    normals, normal_weight, normal_sides, normal_calibration = calibrated_normals(vertices,faces,target,cancel,calibration=calibration)
    volume_n=volume_d=volume_w=None
    volume_summary={}
    structural=isinstance(prior,StructuralReference)
    vn=vertex_normals(vertices,faces) if local or structural or supporting else None
    if structural:
        volume_n,volume_d,volume_w,membership,groups,volume_summary=profile_constraints(
            vertices,prior,photo,photo_weight,normals,normal_weight,cancel,native_normals=vn)
        # No point-to-plane attraction to a generic or scaffold skin.
        points=np.asarray(vertices,dtype=float).copy()
        directions=np.zeros_like(points)
        weights=np.zeros(len(vertices))
    elif prior is not None:
        points,directions,weights,membership,groups = correspondence(vertices,faces,prior,cancel)
        # Native geometry and learned photo predictions are correlated.
        # Prior is also photo-adapted. Downweight its visible-surface shape
        # attraction so individual observations can dominate.
        # Visible does not mean measured depth: only locally supported photo
        # constraints should compete with the anatomical shape objective.
        volume_n,volume_d,volume_w,volume_summary=volumetric_constraints(vertices,prior,groups,cancel)
        weights *= 1-.5*np.clip(photo_weight,0,1)
        volume_w *= np.sqrt(np.clip(weights,0,1))
    else:
        points = vertices.copy()
        directions = np.zeros_like(vertices)
        weights = np.zeros(len(vertices))
        membership = np.zeros((len(vertices),len(REGIONS)),np.float32)
        membership[:,-1]=1.
        groups = np.full(len(vertices),len(REGIONS)-1,np.int16)
    support_matrix=support_rhs=support_constant=support_weight=support_owner=None
    support_reports=[]
    if supporting:
        from .multiview import constraints
        support_matrix,support_rhs,support_constant,support_weight,support_owner,support_reports=constraints(
            vertices,faces,target,supporting,cancel,normals=vn)
        # Real supporting view takes precedence over the target model's
        # hallucinated backside normals and native-derived radial estimate.
        direct=np.clip(support_weight,0,1)
        normal_weight=np.where(normal_sides==2,normal_weight*(1-direct),normal_weight)
        if volume_w is not None:
            volume_w*=1-direct
    active_mask=None
    if local or structural or supporting:
        # Seed changes only where the image actually disagrees with native
        # geometry. The deadband is one observation pixel, not a quality gate.
        pixel=2/target.size
        magnitude=np.linalg.norm(photo,axis=1)
        photo_weight=photo_weight*np.clip((magnitude-pixel)/(2*pixel),0,1)
        angle=np.einsum("ij,ij->i",vn,normals)
        # Predictions are correlated with native geometry. Avoid rewriting
        # already consistent detail. Posterior normals stay low-confidence.
        normal_weight=normal_weight*np.clip((np.cos(np.deg2rad(20))-angle)/.3,0,1)
        active_mask=(photo_weight>.025)|(normal_weight>.15)
        if support_weight is not None:
            active_mask |= support_weight>.01
        if volume_w is not None:
            active_mask |= volume_w>.025
        # A fixed physical geodesic neighborhood is independent of mesh
        # density and cannot jump across inter-limb gaps.
        from scipy.sparse.csgraph import dijkstra
        from ..xp.age import graph_edges,graph_matrix
        if active_mask.any() and not active_mask.all():
            edges=graph_edges(faces,len(vertices))
            length=np.maximum(np.linalg.norm(vertices[edges[:,1]]-vertices[edges[:,0]],axis=1),1e-12)
            graph=graph_matrix(edges,length,len(vertices))
            height=max(float(np.ptp(vertices,axis=0).max()),1e-8)
            check_cancel(cancel)
            distance=dijkstra(graph,directed=False,indices=np.flatnonzero(active_mask),
                              min_only=True,limit=.006*height)
            active_mask=np.isfinite(distance)
            check_cancel(cancel)
        # Explicitly zero unsupported forces.
        photo_weight*=active_mask
        normal_weight*=active_mask
        if volume_w is not None:
            volume_w*=active_mask
    return UnifiedEvidenceModel(photo,photo_weight,points,directions,weights,membership,groups,
        normals,normal_weight,visible,{"photo":summary,"visible_vertices":int(visible.sum()),
        "posterior_zbuffer_vertices":int(back.sum()),"prior_correspondences":int((weights>1e-8).sum()),
        "normal_observations":int((normal_weight>0).sum()),
        "normal_calibration":normal_calibration,
        "front_normal_vertices":int((normal_sides==1).sum()),
        "back_normal_vertices":int((normal_sides==2).sum()),
        "volume_regions":volume_summary,
        "correlation":"native occupancy and front normals share PIFuHD; pose and anatomy are photo-derived",
        "support":"direct independently reconstructed supporting front surfaces" if supporting else "no registered supporting surface",
        "support_views":support_reports,
        "support_vertices":int((support_weight>1e-5).sum()) if support_weight is not None else 0,
        "surface_attraction":"none" if structural or local else "controlled analytic reference",
        "active_vertices":int(active_mask.sum()) if active_mask is not None else len(vertices),
        "protected_vertices":int((~active_mask).sum()) if active_mask is not None else 0},
        volume_n,volume_d,volume_w,normal_sides,active_mask,
        support_matrix,support_rhs,support_constant,support_weight,support_owner)


def unique_edges(faces):
    f = np.asarray(faces)
    edges = np.concatenate((f[:,[0,1]],f[:,[1,2]],f[:,[2,0]]))
    edges.sort(axis=1)
    edges = np.unique(edges,axis=0)
    return edges[edges[:,0]!=edges[:,1]]


class Objective:
    def __init__(self,vertices,faces,evidence,settings,cancel,anchor=None):
        self.vertices=np.asarray(vertices,dtype=float)
        self.evidence=evidence
        self.settings=settings
        self.cancel=cancel
        self.n=len(vertices)
        if not self.n:
            raise ValueError("Empty native vertex array.")
        self.anchor=self.vertices if anchor is None else np.asarray(anchor,dtype=float)
        self.previous=self.vertices-self.anchor
        self.height=max(float(np.ptp(self.anchor,axis=0).max()),1e-8)
        self.edges=unique_edges(faces)
        self.i,self.j=self.edges.T
        degree=np.bincount(self.edges.ravel(),minlength=self.n)
        self.edge_factor=1/np.maximum(np.sqrt(degree[self.i]*degree[self.j]),1.)
        # Vertex weights approximate surface area quadrature; normalize their
        # mean to one to preserve the nominal objective coefficient scale.
        tri=self.anchor[np.asarray(faces)]
        area=np.linalg.norm(np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0]),axis=1)/6
        va=np.bincount(np.asarray(faces).ravel(),weights=np.repeat(area,3),minlength=self.n)
        del tri
        if va.sum()>0:
            va=va/va.mean()
        else:
            va=np.ones(self.n)
        self.area_weight=np.maximum(va,1e-5)
        # Use a physical characteristic length, not the current mesh spacing,
        # to normalize edge-gradient penalties against displacement terms.
        lengths=np.linalg.norm(self.anchor[self.i]-self.anchor[self.j],axis=1)
        floor=max(self.height*1e-6,float(np.median(lengths))*.25 if len(lengths) else 0.)
        lengths=np.maximum(lengths,floor)
        self.edge_factor*=.5*(self.area_weight[self.i]+self.area_weight[self.j])
        self.edge_length=lengths
        w=settings.continuity*self.edge_factor*(self.height*settings.continuity_length_fraction/lengths)**2
        self.laplacian=sparse.coo_matrix((np.r_[w,w,-w,-w],
            (np.r_[self.i,self.j,self.i,self.j],np.r_[self.i,self.j,self.j,self.i])),
            shape=(self.n,self.n)).tocsr()
        self.native_w=settings.native*self.area_weight
        self.photo_w=settings.photo*np.asarray(evidence.photo_weight)*self.area_weight
        self.anatomy_w=settings.anatomy*np.asarray(evidence.anatomy_weight)*self.area_weight
        self.anatomy_n=np.asarray(evidence.anatomy_normals)
        self.anatomy_offset=np.einsum("ij,ij->i",evidence.anatomy_points-self.vertices,self.anatomy_n)
        self.base_rhs=-self.native_w[:,None]*self.previous-self.laplacian@self.previous
        self.base_rhs[:,:2]+=self.photo_w[:,None]*evidence.photo_delta
        self.base_rhs+= (self.anatomy_w*self.anatomy_offset)[:,None]*self.anatomy_n
        self.volume_n=np.zeros_like(self.vertices) if evidence.volume_directions is None else evidence.volume_directions
        self.volume_w=np.zeros(self.n) if evidence.volume_weights is None else settings.volume*evidence.volume_weights*self.area_weight
        self.volume_d=np.zeros(self.n) if evidence.volume_offsets is None else evidence.volume_offsets
        self.base_rhs+=(self.volume_w*self.volume_d)[:,None]*self.volume_n
        self.support_scale=settings.multiview*self.area_weight
        self.support_matrix=evidence.support_matrix
        if self.support_matrix is not None:
            self.base_rhs+=self.support_scale[:,None]*evidence.support_rhs
        # Edge-normal residuals constrain the actual surface tangent directly.
        normals=evidence.detail_normals
        n=normals[self.i]+normals[self.j]
        length=np.linalg.norm(n,axis=1)
        support=np.minimum(evidence.detail_weight[self.i],evidence.detail_weight[self.j])
        selected=(support>0)&(length>1e-8)
        if evidence.normal_sides is not None:
            selected &= evidence.normal_sides[self.i]==evidence.normal_sides[self.j]
        self.di,self.dj=self.i[selected],self.j[selected]
        self.dn=n[selected]/length[selected,None]
        self.dw=settings.detail*support[selected]*self.edge_factor[selected]*(self.height*settings.normal_length_fraction/self.edge_length[selected])**2
        self.offset=np.einsum("ij,ij->i",self.vertices[self.dj]-self.vertices[self.di],self.dn)
        self.detail_rhs=self._divergence((-self.dw*self.offset)[:,None]*self.dn)
        self.diag=np.broadcast_to(self.native_w[:,None],(self.n,3)).copy()
        self.diag+=self.volume_w[:,None]*self.volume_n**2
        self.diag[:,:2]+=self.photo_w[:,None]
        self.diag+=self.anatomy_w[:,None]*self.anatomy_n**2
        self.diag+=self.laplacian.diagonal()[:,None]
        if self.support_matrix is not None:
            self.diag+=self.support_scale[:,None]*np.diagonal(self.support_matrix,axis1=1,axis2=2)
        self.detail_diag=np.column_stack([np.bincount(self.di,weights=self.dw*self.dn[:,k]**2,minlength=self.n)
                          +np.bincount(self.dj,weights=self.dw*self.dn[:,k]**2,minlength=self.n) for k in range(3)])

    def _divergence(self,edge_vectors):
        return np.column_stack([np.bincount(self.dj,weights=edge_vectors[:,k],minlength=self.n)
                   -np.bincount(self.di,weights=edge_vectors[:,k],minlength=self.n) for k in range(3)])

    def matvec(self,delta,detail=True):
        check_cancel(self.cancel)
        d=np.asarray(delta).reshape(self.n,3)
        out=self.native_w[:,None]*d+self.laplacian@d
        out+=(self.volume_w*np.einsum('ij,ij->i',self.volume_n,d))[:,None]*self.volume_n
        out[:,:2]+=self.photo_w[:,None]*d[:,:2]
        out+=(self.anatomy_w*np.einsum("ij,ij->i",self.anatomy_n,d))[:,None]*self.anatomy_n
        if self.support_matrix is not None:
            out+=self.support_scale[:,None]*np.einsum("nij,nj->ni",self.support_matrix,d)
        if detail and len(self.di):
            projection=np.einsum("ij,ij->i",d[self.dj]-d[self.di],self.dn)
            out+=self._divergence((self.dw*projection)[:,None]*self.dn)
        return out

    def rhs(self,detail=True):
        return self.base_rhs+self.detail_rhs if detail else self.base_rhs

    def energy(self,delta,detail=True):
        d=np.asarray(delta)
        return {
            "native":float(np.sum(self.native_w[:,None]*(d+self.previous)**2)),
            "volume":float(np.sum(self.volume_w*(np.einsum("ij,ij->i",d,self.volume_n)-self.volume_d)**2)),
            "photo":float(np.sum(self.photo_w[:,None]*(d[:,:2]-self.evidence.photo_delta)**2)),
            "anatomy":float(np.sum(self.anatomy_w*(np.einsum("ij,ij->i",d,self.anatomy_n)-self.anatomy_offset)**2)),
            "multiview":float(np.sum(self.support_scale*(np.einsum("ni,nij,nj->n",d,self.support_matrix,d)
                -2*np.einsum("ni,ni->n",d,self.evidence.support_rhs)+self.evidence.support_constant)))
                if self.support_matrix is not None else 0.,
            "continuity":float(np.sum((d+self.previous)*(self.laplacian@(d+self.previous)))),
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


def solve(vertices,faces,evidence,settings,cancel,progress=lambda _:None,*,anchor=None,hierarchy=True):
    started=perf_counter()
    op=Objective(vertices,faces,evidence,settings,cancel,anchor=anchor)
    n=op.n
    local=evidence.local_active is not None
    if local:
        hierarchy=False
    zero=np.zeros((n,3))
    center=op.vertices.mean(0)
    centered=op.vertices-center
    if hierarchy:
        progress("URP unified objective · global structure")
    def expand(c):
        return c[:3]+c[3]*centered
    def restrict(d):
        return np.r_[d.sum(0),np.sum(centered*d)]
    global_delta=reduced_solve(op,zero,expand,restrict,4) if hierarchy else zero.copy()
    check_cancel(cancel)
    if hierarchy:
        progress("URP unified objective · anatomical regional morphology")
    membership=np.array(evidence.membership[:,:-1],dtype=np.float64,copy=True)
    membership*=np.sqrt(np.clip(evidence.anatomy_weight,0,1))[:,None]
    active=np.flatnonzero(np.any(membership>0,axis=0))
    regional=global_delta.copy()
    if len(active) and hierarchy:
        basis=membership[:,active]
        regional=reduced_solve(op,global_delta,lambda c:basis@c.reshape(-1,3),
            lambda d:(basis.T@d).ravel(),3*len(active))
    check_cancel(cancel)
    progress("URP local correction · protected native surface" if local else
             "URP unified objective · full-resolution surface detail")
    # Exact Dirichlet constraints on protected native vertices. The reduced
    # matrix is still SPD and carries boundary continuity in the same graph.
    free=np.flatnonzero(np.repeat(evidence.local_active,3)) if local else None
    def expand_free(x):
        if free is None:
            return x
        full=np.zeros(3*n)
        full[free]=x
        return full
    def restrict_free(x):
        return x if free is None else x[free]
    rhs=restrict_free(op.rhs().ravel())
    diagonal=restrict_free((op.diag+op.detail_diag).ravel())
    operator=LinearOperator((len(rhs),len(rhs)),matvec=lambda x:restrict_free(op.matvec(expand_free(x)).ravel()),dtype=np.float64)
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
        flat,info=cg(operator,rhs,x0=restrict_free(regional.ravel()),rtol=settings.tolerance,atol=0,
                     M=preconditioner,callback=callback,maxiter=3*n)
    final=expand_free(flat).reshape(n,3)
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
        "global_basis":"disabled; native-local correction" if local else "translation + isotropic scale",
        "regional_basis":[] if local else [REGIONS[i] for i in active],
        "iterations":iterations,"relative_residual":relative,"solver_info":int(info),"converged":info==0,
        "residual_history":history,"energies":energies,"normal_edge_constraints":len(op.di),
        "regions":regions,"seconds":perf_counter()-started,
        "normalization":{"surface_area_quadrature":True,"normal_characteristic_length":op.height*settings.normal_length_fraction,
                         "continuity_characteristic_length":op.height*settings.continuity_length_fraction},
        "interpretation":"One linearized subproblem; convergence is not anatomical fidelity"}
    return ReconstructedGeometry(op.vertices+final,np.asarray(faces),global_delta,regional,final,diagnostics)


def reconstruct_iterative(vertices,faces,target,prior,evidence,settings,cancel,progress=lambda _:None,*,supporting=()):
    """Relinearize the geometry, visibility and correspondences at each outer step.

    Anchor and displacement regularizer always reference the original native
    mesh, not the previous iterate. No final-quality acceptance gate.
    Damped updates limit oscillations due to discrete raster correspondence.
    """
    from dataclasses import replace
    started=perf_counter()
    anchor=np.asarray(vertices,dtype=float)
    current=anchor.copy()
    history=[]
    current_evidence=evidence
    calibration=evidence.metadata.get("normal_calibration")
    local=evidence.local_active is not None
    initial_active=evidence.local_active
    height=max(float(np.ptp(anchor,axis=0).max()),1e-8)
    global_delta=regional_delta=None
    for i in range(settings.outer_iterations):
        check_cancel(cancel)
        progress(f"URP geometry relinearization {i+1}/{settings.outer_iterations}")
        step=solve(current,faces,current_evidence,settings,cancel,progress,
                   anchor=anchor,hierarchy=(i==0))
        if i==0:
            global_delta=step.global_delta
            regional_delta=step.regional_delta
        # First step is the exact linearized optimum; later steps under-relax
        # the nonlinear correspondence update to avoid raster oscillation.
        damping=1. if i==0 else .7
        update=step.final_delta*damping
        if local:
            # Protect original geometry and constrain local face flips.
            from ..xp.highpoly_mesh import stable_step
            previous=current
            proposed=previous+update
            candidate, step_report=stable_step(previous,faces,proposed,cancel,4)
            current=candidate
            current[~initial_active]=anchor[~initial_active]
            update=current-previous
        else:
            current=current+update
        rms=float(np.sqrt(np.mean(np.sum(update**2,axis=1))))
        record={"outer_iteration":i+1,"linear_iterations":step.diagnostics["iterations"],
                "linear_relative_residual":step.diagnostics["relative_residual"],
                "linear_converged":step.diagnostics["converged"],"damping":damping,
                "rms_update":rms,"energies_before":step.diagnostics["energies"]["native"],
                "energies_linear_optimum":step.diagnostics["energies"]["detail"],
                "evidence":current_evidence.metadata}
        if local:
            record["local_step_control"]=step_report
        history.append(record)
        if rms<=height*settings.outer_tolerance_fraction:
            break
        if i+1<settings.outer_iterations:
            projection=target.reproject(current,faces,cancel)
            current_evidence=fuse(current,faces,projection,prior,cancel,calibration=calibration,local=local,supporting=supporting)
            if local:
                # The same initial physical correction neighborhood remains
                # active; a second pass cannot spread into unrelated regions.
                current_evidence.local_active=initial_active
    # Recompute evidence at the actual published geometry, so reported
    # final energies are not stale linearized-optimum measurements.
    projection=target.reproject(current,faces,cancel)
    final_evidence=fuse(current,faces,projection,prior,cancel,calibration=calibration,local=local,supporting=supporting)
    if local:
        final_evidence.local_active=initial_active
    final_objective=Objective(current,faces,final_evidence,settings,cancel,anchor=anchor)
    delta=current-anchor
    diagnostics=dict(step.diagnostics)
    diagnostics["outer_iterations"]=len(history)
    diagnostics["outer_history"]=history
    diagnostics["outer_stop"]="update_tolerance" if history[-1]["rms_update"]<=height*settings.outer_tolerance_fraction else "iteration_budget"
    diagnostics["initial_energy"]=history[0]["energies_before"]
    diagnostics["final_relinearized_energy"]=final_objective.energy(np.zeros_like(current))
    diagnostics["energy_per_vertex"]={"initial":{k:v/len(anchor) for k,v in diagnostics["initial_energy"].items()},
        "final":{k:v/len(anchor) for k,v in diagnostics["final_relinearized_energy"].items()}}
    diagnostics["energy_comparison_note"]="Relinearized weights and observations may differ between outer steps; not a fixed global cost."
    diagnostics["initial_region_counts"]={name:int((evidence.groups==i).sum()) for i,name in enumerate(REGIONS)}
    diagnostics["region_assignment_changes"]=int(np.count_nonzero(evidence.groups!=final_evidence.groups))
    diagnostics["linear_iterations_total"]=sum(h["linear_iterations"] for h in history)
    from .anatomy import vertex_normals
    vn0=vertex_normals(anchor,faces)
    vn1=vertex_normals(current,faces)
    diagnostics["normal_alignment_fixed_initial_observations"]={}
    if evidence.normal_sides is not None:
        for i,name in ((1,"front"),(2,"back")):
            ids=(evidence.normal_sides==i)&(evidence.detail_weight>0)
            if ids.any():
                target_n=evidence.detail_normals[ids]
                def angles(vn):
                    cos=np.clip(np.einsum("ij,ij->i",vn[ids],target_n),-1,1)
                    angle=np.degrees(np.arccos(cos))
                    return {"weighted_mean_degrees":float(np.average(angle,weights=evidence.detail_weight[ids])),
                            "median_degrees":float(np.median(angle))}
                diagnostics["normal_alignment_fixed_initial_observations"][name]={
                    "vertices":int(ids.sum()),"before":angles(vn0),"after":angles(vn1),
                    "scope":"same initially associated predicted normals, not measured 3D truth"}
    diagnostics["effective_weights"]={"anatomy_mean":float(final_evidence.anatomy_weight.mean()),
        "photo_mean":float(final_evidence.photo_weight.mean()),"normal_mean":float(final_evidence.detail_weight.mean()),
        "volume_mean":float(final_evidence.volume_weights.mean()) if final_evidence.volume_weights is not None else 0.}
    diagnostics["surface_displacement_percentiles"]={str(k):float(x) for k,x in zip(
        (50,90,95,99,100),np.percentile(np.linalg.norm(delta,axis=1),(50,90,95,99,100)))}
    diagnostics["seconds"]=perf_counter()-started
    diagnostics["interpretation"]=("AGE profile-guided local correction with exact protected native vertices; numerical convergence is not anatomical fidelity."
        if local else "Recomputed correspondence and visibility; convergence is numerical, not measured anatomical accuracy.")
    diagnostics["converged"]=all(h["linear_converged"] for h in history)
    diagnostics["total_rms_displacement"]=float(np.sqrt(np.mean(np.sum(delta**2,axis=1))))
    if local:
        diagnostics["protected_vertices"]=int((~initial_active).sum())
        diagnostics["active_vertices"]=int(initial_active.sum())
        diagnostics["protected_vertices_unchanged"]=bool(np.array_equal(current[~initial_active],anchor[~initial_active]))
        diagnostics["changed_vertices"]=int(np.count_nonzero(np.any(delta!=0,axis=1)))
    diagnostics["final_fusion"]=final_evidence.metadata
    if evidence.support_weight is not None:
        ids=evidence.support_weight>1e-5
        applied=np.linalg.norm(delta,axis=1)
        initial=np.asarray(evidence.support_constant,dtype=float)
        remaining=np.maximum(0.,initial+np.einsum("ni,nij,nj->n",delta,evidence.support_matrix,delta)
            -2*np.einsum("ni,ni->n",delta,evidence.support_rhs))
        def effect(selected):
            w=float(evidence.support_weight[selected].sum())
            return {"supported_vertices":int(selected.sum()),
                    "changed_vertices":int((selected&(applied>height*1e-7)).sum()),
                    "rms_displacement":float(np.sqrt(np.mean(applied[selected]**2))) if selected.any() else 0.,
                    "fixed_initial_ray_rms_before":float(np.sqrt(initial[selected].sum()/w)) if w else None,
                    "fixed_initial_ray_rms_after":float(np.sqrt(remaining[selected].sum()/w)) if w else None}
        per_owner=[]
        for i,row in enumerate(evidence.metadata.get("support_views",[])):
            per_owner.append({"photo_digest":row["photo_digest"],
                              **effect(ids&(evidence.support_owner==i)),
                              "scope":"vertices with this view as strongest contributor; ray residual includes overlapping views"})
        diagnostics["multiview"]={"initial_supported_vertices":int(ids.sum()),
            "final_supported_vertices":int((final_evidence.support_weight>1e-5).sum()) if final_evidence.support_weight is not None else 0,
            "initial_supported_rms_displacement":float(np.sqrt(np.mean(np.sum(delta[ids]**2,axis=1)))) if ids.any() else 0.,
            "effect":effect(ids),"strongest_source_effect":per_owner,
            "initial_support_views":evidence.metadata.get("support_views",[]),
            "final_support_views":final_evidence.metadata.get("support_views",[]),
            "scope":"same initial direct source constraints, not ground-truth anatomical accuracy"}
    diagnostics["regions"]={}
    for i,name in enumerate(REGIONS):
        ids=final_evidence.groups==i
        if ids.any():
            diagnostics["regions"][name]={"vertices":int(ids.sum()),
                 "anatomy_supported":int((final_evidence.anatomy_weight[ids]>1e-8).sum()),
                 "anatomy_weight_mean":float(final_evidence.anatomy_weight[ids].mean()),
                 "photo_supported":int((final_evidence.photo_weight[ids]>1e-8).sum()),
                 "visible":int(final_evidence.visible[ids].sum()),
                 "rms_displacement":{stage:float(np.sqrt(np.mean(np.sum(d[ids]**2,axis=1))))
                     for stage,d in (("global",global_delta),("regional",regional_delta),("detail",delta))}}
    return ReconstructedGeometry(current,np.asarray(faces),global_delta,regional_delta,delta,diagnostics),final_evidence
