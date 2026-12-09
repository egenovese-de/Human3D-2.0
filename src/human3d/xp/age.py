"""AGE v3: atlas-informed subject-adaptive volumetric displacement fields.

All lengths are native XP units. Atlas-derived structures are inferred
reference anatomy, not measured skeleton or tissue boundaries. Subject geometry
determines envelope dimensions. No template replacement or quality gate.
"""
from dataclasses import dataclass, replace
from threading import Event
from .age_structural import ReferencePart, mapped_reference, support_scores
import numpy as np
from scipy import sparse
from scipy.sparse.csgraph import dijkstra
from time import perf_counter
from .age_solver import I3, pcg, solve_blocks, sufficient_memory
from .age_profiles import (Profile, torso_pairs, torso_domains, build_profiles,
                           profile_arrays, SOURCE_REVISION, trunk_reference_field)

from .backend import check_cancel
from .highpoly_mesh import BLOCK
from .postxp_views import REGIONS, segments

LEGACY_REVISION = "age-anatomical-field-v2"
PROFILE_REVISION = "age-structural-profile-v3"
REVISION = "age-articulated-reference-v3.1"
TORSO = ("thorax", "abdomen", "pelvis")
# Relational anatomy: attachments, not prescribed shape or displacement.
RELATIONS = (("skull","neck"),("neck","thorax"),("thorax","abdomen"),("abdomen","pelvis")) + tuple(
    pair for side in ("left","right") for pair in (
        ("thorax",side+" shoulder"),(side+" shoulder",side+" upper arm"),
        (side+" upper arm",side+" forearm"),(side+" forearm",side+" hand"),
        ("pelvis",side+" thigh"),(side+" thigh",side+" lower leg"),
        (side+" lower leg",side+" foot")))
REGION_GROUP = {"head/face":"skull","neck":"neck","chest":"thorax",
                "abdomen/waist":"abdomen","pelvis/gluteal":"pelvis"}
for side in ("left","right"):
    for source,dest in (("shoulder","shoulder"),("upper arm","upper arm"),("elbow","forearm"),
                        ("forearm","forearm"),("wrist","hand"),("hand","hand"),("thigh","thigh"),
                        ("knee","lower leg"),("lower leg","lower leg"),("ankle","foot"),("foot","foot")):
        REGION_GROUP[side+" "+source] = side+" "+dest
FEATURES = 10
# Soft-tissue field features: independent signed anterior/posterior sectors
# on the two sides. No prescribed breast or gluteal size, symmetry or shape.
FEATURE_NAMES = ("translation","longitudinal","lateral","anterior","longitudinal_lateral",
                 "longitudinal_anterior","anterior_left","anterior_right","posterior_left","posterior_right")


def unit(x):
    norm = np.linalg.norm(x)
    return x/norm if norm > np.finfo(float).eps else None


def frame(longitudinal, lateral, anterior=None):
    """Right-handed rows [longitudinal, lateral, transverse]; pose-relative."""
    a = unit(longitudinal)
    if a is None:
        raise ValueError("Undefined anatomical axis.")
    b = unit(lateral - a * np.dot(lateral,a))
    if b is None and anterior is not None:
        b = unit(np.cross(anterior,a))
    if b is None:
        basis = np.eye(3)[np.argmin(np.abs(a))]
        b = unit(basis - a*np.dot(basis,a))
    c = np.cross(a,b)
    # Choose the third axis toward anatomical anterior when known. Rows remain
    # right-handed by flipping the second axis at the same time.
    if anterior is not None and np.dot(c,anterior) < 0:
        b,c = -b,-c
    return np.stack((a,b,c))


@dataclass(frozen=True)
class Structure:
    name: str
    origin: np.ndarray
    axes: np.ndarray
    scales: np.ndarray
    start: np.ndarray
    end: np.ndarray
    inferred: bool
    # Lower structural mobility means stronger reference regularization;
    # all tissue amplitudes are fitted, not anatomically prescribed.
    mobility: float
    profile: Profile | None = None
    profile_mode: bool = False
    reference_parts: tuple[ReferencePart,...] = ()

    def coordinates(self, points):
        return ((points-self.origin) @ self.axes.T) / self.scales

    def world(self, coords):
        return (coords*self.scales) @ self.axes + self.origin

    def basis(self, points):
        if self.profile is not None:
            local=(points-self.origin)@self.axes.T
            t,u,v=self.profile.coordinates(local)
            left=(1+np.tanh(2*u))/2
            front,back=np.maximum(v,0)**2,np.maximum(-v,0)**2
            sectors=np.column_stack((front*left,front*(1-left),back*left,back*(1-left)))
            sectors*=self.profile.sector_windows(local[:,0])
            return np.column_stack((np.ones_like(t),t,u,v,t*u,t*v,sectors))
        t,u,v = self.coordinates(points).T
        zero = np.zeros_like(t)
        if self.name in TORSO:
            left = (1+np.tanh(u))/2
            front,back = np.maximum(v,0)**2,np.maximum(-v,0)**2
            sectors = (front*left,front*(1-left),back*left,back*(1-left))
        else:
            sectors = (zero,zero,zero,zero)
        return np.column_stack((np.ones_like(t),t,u,v,t*u,t*v,*sectors))

    def local_mobility(self,points):
        if self.profile is None:
            return np.full(len(points),self.mobility)
        local=(points-self.origin)@self.axes.T
        _,u,v=self.profile.coordinates(local)
        # Numerical soft-tissue prior, not measured material stiffness.
        # Atlas-supported superficial sectors remain more mobile than the
        # inferred support axis. No prescribed volume, symmetry or amplitude.
        windows=self.profile.sector_windows(local[:,0])
        sector=np.where(v>=0,np.where(u>=0,0,1),np.where(u>=0,2,3))
        support=windows[np.arange(len(local)),sector]
        radial=np.minimum(1.,np.sqrt(u*u+v*v))
        return self.mobility*(.75+.5*radial*support)


@dataclass(frozen=True)
class Observation:
    ids: np.ndarray
    displacement: np.ndarray
    normals: np.ndarray
    confidence: np.ndarray
    source: str
    region: str
    direction: np.ndarray | None = None
    lateral_weight: np.ndarray | None = None


def graph_edges(faces,n):
    f = np.asarray(faces,dtype=np.int64)
    a,b = f.ravel(),np.roll(f,-1,axis=1).ravel()
    keys = np.unique(np.minimum(a,b)*n+np.maximum(a,b))
    edges = np.column_stack((keys//n,keys%n)).astype(np.int32)
    return edges[edges[:,0]!=edges[:,1]]


def graph_matrix(edges,length,n):
    a,b = edges.T
    return sparse.coo_matrix((np.tile(length,2),(np.r_[a,b],np.r_[b,a])),shape=(n,n)).tocsr()


def scaffold(vertices,faces,joints,face_labels,cancel,*,adaptive=True,structural=True):
    """Infer pose axes from landmark segments and native cross-section support.

    Unlabelled surface samples inherit a reachable labelled anatomical domain
    along native connectivity. Unreachable or landmark-free geometry receives
    an explicitly unassigned computational frame.
    """
    check_cancel(cancel)
    points = np.asarray(vertices,dtype=np.float64)
    parts = segments(joints)
    pairs = {}
    # Use articulation-to-articulation limb axes where available, keeping
    # elbow/knee semantics in the region association rather than cutting there.
    for region,pair in parts.items():
        name = REGION_GROUP.get(region)
        if name and name not in pairs and np.linalg.norm(pair[1]-pair[0])>1e-12:
            pairs[name] = pair
    for side,i in (("left",0),("right",1)):
        for name,a,b in (("upper arm",11,13),("forearm",13,15),("thigh",23,25),("lower leg",25,27)):
            pair = joints[[a+i,b+i]]
            if np.isfinite(pair).all() and np.linalg.norm(pair[1]-pair[0])>1e-12:
                pairs[side+" "+name] = tuple(pair)
    if adaptive:
        pairs.update(torso_pairs(joints))
    # Derive anterior from anatomical left/right and cranio-caudal direction,
    # not from a fixed camera Z or global vertical.
    torso = joints[[11,12,23,24]]
    if np.isfinite(torso).all():
        lateral = torso[0]-torso[1]+torso[2]-torso[3]
        up = torso[:2].mean(0)-torso[2:].mean(0)
        anterior = unit(np.cross(lateral,up))
    else:
        lateral = None
        anterior = None
    names = sorted(pairs)
    group = np.full(len(points),-1,np.int32)
    # Majority of incident native face labels; deterministic ties.
    best = np.zeros(len(points),np.int32)
    for k,name in enumerate(names):
        check_cancel(cancel)
        region_ids = [i for i,r in enumerate(REGIONS) if REGION_GROUP.get(r)==name]
        chosen = faces[np.isin(face_labels,region_ids)]
        count = np.bincount(chosen.ravel(),minlength=len(points))
        better = count>best
        group[better],best[better] = k,count[better]
    edges = graph_edges(faces,len(points))
    lengths = np.linalg.norm(points[edges[:,1]]-points[edges[:,0]],axis=1)
    epsilon = max(float(np.ptp(points,axis=0).max())*1e-12,np.finfo(float).eps)
    lengths = np.maximum(lengths,epsilon)
    graph = graph_matrix(edges,lengths,len(points))
    if (group>=0).any() and (group<0).any():
        seeds = np.flatnonzero(group>=0)
        _,_,nearest = dijkstra(graph,directed=False,indices=seeds,min_only=True,return_predecessors=True)
        fill = (group<0)&(nearest>=0)
        group[fill] = group[nearest[fill]]
    if (group<0).any():
        group[group<0] = len(names)
        names.append("unassigned")
    if not names:
        names=["unassigned"]
        group[:]=0
    if adaptive:
        group=torso_domains(points,group,names,joints)
    structures=[]
    for k,name in enumerate(names):
        check_cancel(cancel)
        ids = np.flatnonzero(group==k)
        sample = points[ids]
        # An observed landmark frame may exist without attributed native
        # vertices. Its extent remains inferred from its axis scale.
        if name in pairs:
            start,end = np.asarray(pairs[name],float)
            direction = end-start
            # Torso segments run superior to inferior. This convention
            # retains anatomical left and anterior as the other frame axes.
            origin=(start+end)/2
            if lateral is not None:
                hint=lateral
            else:
                local=sample-origin
                longitudinal=unit(direction)
                local=local-(local@longitudinal)[:,None]*longitudinal
                _,_,principal=np.linalg.svd(local.T@local)
                hint=principal[0]
                if not len(sample) or np.linalg.norm(local)==0:
                    hint=np.eye(3)[np.argmin(np.abs(longitudinal))]
            axes=frame(direction,hint,anterior)
            half=max(np.linalg.norm(end-start)/2,epsilon)
            inferred=False
        else:
            # Fallback is deliberately not labelled as a specific body part.
            if not len(sample):
                sample=points
            origin=sample.mean(0)
            _,_,vt=np.linalg.svd((sample-origin).T@(sample-origin))
            axes=frame(vt[0],vt[1])
            half=max(float(np.max(np.abs((sample-origin)@axes[0]))),epsilon)
            start,end=origin-half*axes[0],origin+half*axes[0]
            inferred=True
        local=(sample-origin)@axes.T
        radii=np.percentile(np.abs(local[:,1:]),90,axis=0) if len(local) else np.full(2,half)
        # Numerical normalization floor follows native sampling scale, not a
        # prescribed anatomical dimension.
        floor=max(float(np.median(lengths)) if len(lengths) else epsilon,epsilon)
        scales=np.r_[half,np.maximum(radii,floor)]
        mobility=1. if name in TORSO else .5 if name=="skull" or "lower leg" in name else .75
        structures.append(Structure(name,origin,axes,scales,start,end,inferred,mobility))
    if adaptive:
        structures=build_profiles(structures,points,group,joints,floor,cancel)
        if structural:
            structures=mapped_reference(structures,joints,cancel)
    return structures,group,edges,lengths,graph


def attachments(structures):
    names={s.name:i for i,s in enumerate(structures)}
    return [(names[a],names[b]) for a,b in RELATIONS if a in names and b in names]


def influence_weights(structures,group,edges,lengths,graph,cancel,*,relations=True):
    """Native-geodesic blending of adjacent anatomical domains.

    Influence width derives from the two subject-specific cross-sections.
    Anatomically unrelated near-contact surfaces do not become neighbours.
    """
    n=len(group)
    rows=[np.arange(n)]
    cols=[group]
    values=[np.ones(n)]
    if relations:
        for i,j in attachments(structures):
            check_cancel(cancel)
            a,b=edges.T
            seam=((group[a]==i)&(group[b]==j))|((group[a]==j)&(group[b]==i))
            if not seam.any():
                continue
            width=min(float(np.mean(structures[i].scales[1:])),float(np.mean(structures[j].scales[1:])))
            for own,other in ((i,j),(j,i)):
                ids=np.flatnonzero(group==own)
                border=np.unique(edges[seam].ravel())
                border=border[group[border]==own]
                if not len(border):
                    continue
                seeds=np.searchsorted(ids,border)
                distances=dijkstra(graph[ids][:,ids],directed=False,indices=seeds,min_only=True,limit=width)
                reached=np.flatnonzero(np.isfinite(distances)&(distances<width))
                t=np.clip(1-distances[reached]/width,0,1)
                rows.append(ids[reached]);cols.append(np.full(len(reached),other))
                values.append(t*t*(3-2*t))
    matrix=sparse.coo_matrix((np.concatenate(values),(np.concatenate(rows),np.concatenate(cols))),
                             shape=(n,len(structures))).tocsr()
    matrix=sparse.diags(1/np.asarray(matrix.sum(axis=1)).ravel())@matrix
    return matrix.tocsr()


def design(points,structures,influence,cancel):
    rows,cols,data=[],[],[]
    weights=influence.tocsc()
    for i,structure in enumerate(structures):
        check_cancel(cancel)
        lo,hi=weights.indptr[i:i+2]
        ids=weights.indices[lo:hi]
        if not len(ids):
            continue
        basis=structure.basis(points[ids])*weights.data[lo:hi,None]
        r,c=np.nonzero(basis)
        rows.append(ids[r]);cols.append(i*FEATURES+c);data.append(basis[r,c])
    return sparse.coo_matrix((np.concatenate(data),(np.concatenate(rows),np.concatenate(cols))),
                             shape=(len(points),len(structures)*FEATURES)).tocsr()


def observations(count,entries):
    mass=np.zeros(count)
    normals=np.zeros((count,3))
    precision=np.zeros((count,3,3))
    force=np.zeros((count,3))
    owner=np.full(count,-1,np.int32)
    best=np.zeros(count)
    for i,entry in enumerate(entries):
        ids,w=entry.ids,entry.confidence
        mass[ids]+=w
        if entry.direction is None:
            metric=np.broadcast_to(np.eye(3),(len(ids),3,3))
        else:
            axis=unit(np.asarray(entry.direction,float))
            depth=np.outer(axis,axis)
            lateral=np.zeros(len(ids)) if entry.lateral_weight is None else entry.lateral_weight
            metric=depth+lateral[:,None,None]*(np.eye(3)-depth)
        precision[ids]+=w[:,None,None]*metric
        force[ids]+=w[:,None]*np.einsum("ijk,ik->ij",metric,entry.displacement)
        normals[ids]+=w[:,None]*entry.normals
        chosen=w>best[ids]
        owner[ids[chosen]]=i
        best[ids[chosen]]=w[chosen]
    # Minimum-norm observed vector is diagnostic only. The solver receives
    # directional precision, so missing lateral evidence is not a zero target.
    delta=np.zeros((count,3))
    ids=np.flatnonzero(mass>0)
    for start in range(0,len(ids),BLOCK):
        selected=ids[start:start+BLOCK]
        delta[selected]=np.einsum("ijk,ik->ij",np.linalg.pinv(precision[selected],hermitian=True),force[selected])
    length=np.linalg.norm(normals,axis=1)
    normals=np.divide(normals,length[:,None],out=np.zeros_like(normals),where=length[:,None]>0)
    return mass,delta,normals,owner,precision,force


def normal_edges(edges,normals,mass):
    i,j=edges.T
    # Both samples must have actual normal support. A sign disagreement is
    # aligned because tangency is invariant under normal orientation.
    a,b=normals[i],normals[j]
    valid=(mass[i]>0)&(mass[j]>0)&(np.linalg.norm(a,axis=1)>0)&(np.linalg.norm(b,axis=1)>0)
    chosen=edges[valid]
    a,b=a[valid],b[valid]
    sign=np.where(np.einsum("ij,ij->i",a,b)<0,-1.,1.)
    n=a+sign[:,None]*b
    n/=np.maximum(np.linalg.norm(n,axis=1)[:,None],np.finfo(float).eps)
    w=np.minimum(mass[chosen[:,0]],mass[chosen[:,1]])
    return chosen,n,w


def anatomical_edge_weights(points,edges,lengths,structures,group,relations,*,support=None,cancel=None):
    """Native metric and directional tissue weights, independent of photo visibility.

    Mobility encourages propagation in soft tissue; inverse mobility expresses
    its softer elastic resistance. Both preserve the native graph.
    """
    i,j=edges.T
    scale=float(np.median(lengths)) if len(lengths) else 1.
    direction=(points[j]-points[i])/lengths[:,None]
    axes=np.stack([s.axes[0] for s in structures])
    longitudinal=(np.abs(np.einsum("ij,ij->i",direction,axes[group[i]]))+
                  np.abs(np.einsum("ij,ij->i",direction,axes[group[j]])))/2
    mobility=np.array([s.mobility for s in structures])
    if any(s.profile_mode for s in structures):
        per_vertex=mobility[group].copy()
        for k,s in enumerate(structures):
            ids=np.flatnonzero(group==k)
            for start in range(0,len(ids),BLOCK):
                selected=ids[start:start+BLOCK]
                per_vertex[selected]=s.local_mobility(points[selected])
        if any(s.reference_parts for s in structures):
            bone,tissue=support if support is not None else support_scores(points,group,structures,cancel or Event())
            # Soft structural inference; not a hard anatomical constraint or
            # measured material property. The full displacement remains free.
            per_vertex*= (1+.25*tissue)/(1+.25*bone)
        local_mobility=(per_vertex[i]+per_vertex[j])/2
    else:
        local_mobility=(mobility[group[i]]+mobility[group[j]])/2
    metric=(scale/lengths)**2*(.5+longitudinal)
    if relations:
        linked=group[i]==group[j]
        for a,b in attachments(structures):
            linked|=((group[i]==a)&(group[j]==b))|((group[i]==b)&(group[j]==a))
        metric*=np.where(linked,1.,.1)
    return metric*local_mobility,metric/local_mobility


def fit_field(points,B,structures,mass,delta,normals,edges,precision,force_data,cancel,*,normal_term=True,relations=True,strain=None,group=None):
    """Fit vector-valued anatomical free-form deformation coefficients.

    Surface positions and edge tangency both contribute to the objective.
    Attachment rows constrain field continuity at actual articulation sites.
    A weak initialization prior resolves underdetermined coefficients.
    """
    _,k=B.shape
    obs=mass>0
    weights=mass[obs]
    normalizer=float(weights.mean()) if len(weights) else 1.
    weights=weights/normalizer
    obs_B=B[obs]
    observed_metric=precision[obs]/normalizer
    system=np.zeros((3*k,3*k))
    for a in range(3):
        for b in range(a,3):
            block=(obs_B.T@obs_B.multiply(observed_metric[:,a,b,None])).toarray()
            system[a*k:(a+1)*k,b*k:(b+1)*k]=block
            if a!=b:
                system[b*k:(b+1)*k,a*k:(a+1)*k]=block.T
    force=np.asarray(obs_B.T@(force_data[obs]/normalizer)).T.ravel()
    H=np.zeros((k,k))
    # A homogeneous normal tangency residual alone can be minimized by
    # collapsing an edge. Penalize gradients of the actual volumetric
    # displacement in the native edge metric, not gradients of the final
    # positions. This is a soft elastic prior: neither a length constraint
    # nor a volume-preservation or anatomical quality gate.
    if strain is not None:
        for start in range(0,len(edges),BLOCK):
            check_cancel(cancel)
            a,b=edges[start:start+BLOCK].T
            diff=B[b]-B[a]
            H+=(diff.T@diff.multiply(strain[start:start+BLOCK,None])).toarray()
    # Relative structural/soft-tissue priors; never limit fitted amplitude.
    strength=max(float(weights.sum())/max(k,1),1.)*.002
    for i,s in enumerate(structures):
        prior=np.array([4,3,1,1,1,1,.5,.5,.5,.5])/s.mobility
        ix=np.arange(i*FEATURES,(i+1)*FEATURES)
        H[ix,ix]+=strength*prior
    if relations:
        for i,j in attachments(structures):
            s,t=structures[i],structures[j]
            ends=np.stack((s.start,s.end))
            other=np.stack((t.start,t.end))
            a,b=np.unravel_index(np.argmin(np.linalg.norm(ends[:,None]-other[None],axis=2)),(2,2))
            p=(ends[a]+other[b])/2
            anchors=p[None]
            if group is not None and s.profile is not None and t.profile is not None:
                # Fit continuity over actual native contact edges, not one
                # arbitrary closest pair of segment endpoints. Sort by
                # circumferential angle to retain independent front/back/side.
                ea,eb=edges.T
                seam=((group[ea]==i)&(group[eb]==j))|((group[ea]==j)&(group[eb]==i))
                if seam.any():
                    mid=(points[ea[seam]]+points[eb[seam]])/2
                    local=(mid-p)@s.axes.T
                    phi=np.arctan2(local[:,2],local[:,1])
                    order=np.argsort(phi,kind="stable")
                    selected=order[np.linspace(0,len(order)-1,min(len(order),24),dtype=int)]
                    anchors=mid[selected]
            row=np.zeros((len(anchors),k))
            row[:,i*FEATURES:(i+1)*FEATURES]=s.basis(anchors)
            row[:,j*FEATURES:(j+1)*FEATURES]=-t.basis(anchors)
            H+=strength*8*(row.T@row)/len(anchors)
    system+=np.kron(np.eye(3),H)
    # Constructive radial adaptation: couple lateral and AP relative strain
    # in the inferred local cross-section. It is a soft direction-dependent
    # prior, not a prescribed circumference or forced symmetric shape.
    # Sector and longitudinal-transverse terms remain independently fitted.
    for i,s in enumerate(structures):
        row=np.zeros((3,k))
        scale=np.sqrt(s.scales[1]*s.scales[2])
        row[:,i*FEATURES+2]=s.axes[1]*scale/s.scales[1]
        row[:,i*FEATURES+3]=-s.axes[2]*scale/s.scales[2]
        row=row.ravel()
        # v3 has independent subject-derived asymmetric cross-sections.
        # Do not impose equal lateral and AP strain on that field.
        if s.profile is None:
            system+=strength*12*s.mobility*np.outer(row,row)
    if normal_term:
        chosen,norm,w=normal_edges(edges,normals,mass/normalizer)
        for start in range(0,len(chosen),BLOCK):
            check_cancel(cancel)
            a,b=chosen[start:start+BLOCK].T
            direction=norm[start:start+BLOCK]
            weight=np.sqrt(w[start:start+BLOCK])
            diff=B[b]-B[a]
            X=sparse.hstack([diff.multiply((weight*direction[:,axis])[:,None]) for axis in range(3)],format="csr")
            target=-weight*np.einsum("ij,ij->i",points[b]-points[a],direction)
            system+=(X.T@X).toarray()
            force+=X.T@target
    check_cancel(cancel)
    coefficients=np.linalg.solve(system,force).reshape(3,k).T
    return coefficients,B@coefficients


def detail_field(points,edges,lengths,structures,group,mass,delta,normals,base,precision,force_data,cancel,*,normal_term=True,relations=True,weights=None,
                 progress=lambda _:None,threads=0,solver_mode="auto"):
    """Same AGE v2 objective, with alternative exact numerical backends.

    Every native degree of freedom is retained. The coarse system is only
    a preconditioner for the full-resolution solve.
    """
    started=perf_counter()
    n=len(points)
    conduct,strain=anatomical_edge_weights(points,edges,lengths,structures,group,relations) if weights is None else weights
    normalizer=float(mass[mass>0].mean()) if (mass>0).any() else 1.
    norm_mass=mass/normalizer
    metric=8*precision/normalizer
    screen=.08
    S=graph_matrix(edges,strain,n)
    elastic_degree=np.asarray(S.sum(axis=1)).ravel()
    elastic=sparse.diags(elastic_degree)-S
    rhs=8*force_data/normalizer-np.einsum("ijk,ik->ij",metric,base)-elastic@base
    del S,elastic
    chosen=np.empty((0,2),np.int32)
    norm=np.empty((0,3))
    w=np.empty(0)
    if normal_term:
        chosen,norm,w=normal_edges(edges,normals,norm_mass)
        if len(chosen):
            aa,bb=chosen.T
            w=2*w
            target=-np.einsum("ij,ij->i",(points+base)[bb]-(points+base)[aa],norm)
            term=w[:,None]*norm*target[:,None]
            np.add.at(rhs,aa,-term)
            np.add.at(rhs,bb,term)
    check_cancel(cancel)
    fallback=None
    if solver_mode!="legacy" and sufficient_memory(n,len(edges)):
        progress("AGE: assembling full-resolution block residual operator")
        try:
            node=metric+screen*I3
            # The original L and D.T W D are exactly the graph block
            # Laplacian: scalar edge weights plus w*n*n.T.
            blocks=(conduct+strain)[:,None,None]*I3
            if len(chosen):
                keys=edges[:,0].astype(np.int64)*n+edges[:,1]
                selected=np.searchsorted(keys,chosen[:,0].astype(np.int64)*n+chosen[:,1])
                if np.any(selected>=len(edges)) or not np.array_equal(edges[selected],chosen):
                    raise ValueError("Normal edge identity does not match the sorted native graph.")
                for begin in range(0,len(chosen),BLOCK):
                    end=begin+BLOCK
                    v=norm[begin:end]
                    blocks[selected[begin:end]]+=w[begin:end,None,None]*v[:,:,None]*v[:,None,:]
                    check_cancel(cancel)
            solution,stats=solve_blocks(node,edges,blocks,rhs,cancel,progress,threads=threads,mode=solver_mode)
        except (MemoryError,np.linalg.LinAlgError) as error:
            fallback=f"block hierarchy unavailable ({type(error).__name__}); exact matrix-free backend"
        else:
            stats["solver_total_seconds"]=perf_counter()-started
            if not np.isfinite(solution).all():
                raise ArithmeticError("AGE residual solver produced non-finite displacement.")
            return solution.reshape(n,3),stats
        finally:
            # Release optional hierarchy inputs before any fallback.
            node=blocks=None
    elif solver_mode!="legacy":
        fallback="available RAM below conservative hierarchy estimate; exact matrix-free backend"
    if fallback:
        progress("AGE: "+fallback)
    else:
        progress("AGE: preparing matrix-free reference residual solver")
    G=graph_matrix(edges,conduct+strain,n)
    degree=np.asarray(G.sum(axis=1)).ravel()
    L=sparse.diags(degree+screen)-G
    diagonal=(degree+screen)[:,None]+np.diagonal(metric,axis1=1,axis2=2)
    D=None
    if len(chosen):
        a,b=chosen.T
        index=np.arange(len(a))
        D=sparse.coo_matrix((np.r_[-np.ones(len(a)),np.ones(len(a))],
                             (np.r_[index,index],np.r_[a,b])),shape=(len(a),n)).tocsr()
        for endpoint in (a,b):
            np.add.at(diagonal,endpoint,w[:,None]*norm**2)
    diagonal=diagonal.ravel()
    def mv(flat):
        x=flat.reshape(n,3)
        y=L@x+np.einsum("ijk,ik->ij",metric,x)
        if D is not None:
            dot=np.einsum("ij,ij->i",D@x,norm)
            y+=D.T@(w[:,None]*norm*dot[:,None])
        return y.ravel()
    setup=perf_counter()-started
    solution,stats=pcg(mv,lambda x:x/diagonal,rhs,cancel,progress,backend="matrix-free-diagonal-pcg")
    stats.update(solver_setup_seconds=setup,solver_total_seconds=perf_counter()-started,
                 solver_threads=1,solver_parallel_partitions=1,solver_levels=[n],
                 solver_fallback_reason=fallback)
    if not np.isfinite(solution).all():
        raise ArithmeticError("AGE residual solver produced non-finite displacement.")
    return solution.reshape(n,3),stats


def decompose(points,delta,structures,group):
    components=np.zeros_like(delta)
    for k,s in enumerate(structures):
        ids=np.flatnonzero(group==k)
        local=s.coordinates(points[ids])
        transverse=local[:,1:]*s.scales[1:]
        if s.profile is not None:
            physical=(points[ids]-s.origin)@s.axes.T
            center=s.profile.center(physical[:,0])
            transverse=physical[:,1:]-center
        length=np.linalg.norm(transverse,axis=1)
        radial=np.divide(transverse,length[:,None],out=np.zeros_like(transverse),where=length[:,None]>0)
        # At the axis radial/tangential are undefined; use the local lateral
        # convention to retain an exact orthogonal decomposition.
        radial[length==0]=[1,0]
        tangential=np.column_stack((-radial[:,1],radial[:,0]))
        vector=delta[ids]@s.axes.T
        components[ids]=np.column_stack((vector[:,0],np.einsum("ij,ij->i",vector[:,1:],radial),
                                         np.einsum("ij,ij->i",vector[:,1:],tangential)))
    return components


def cage_mesh(structures,coefficients=None):
    """Actual subject profile envelopes; legacy frames only for v2 replay.

    No profile triangles are inserted into the reconstructed native shell.
    """
    points,faces=[],[]
    offset=0
    angles=np.arange(16)*2*np.pi/16
    names=[s.name for s in structures]
    trunk=[structures[names.index(name)] for name in TORSO if name in names]
    shared=len(trunk)==3 and all(s.profile is not None for s in trunk)
    # One continuous torso envelope: exact same section field and no duplicated
    # independent rings at the thorax/abdomen/pelvis transition.
    if shared:
        ref=trunk[0]
        if not all(np.allclose(s.axes,ref.axes) and np.allclose(
                s.profile.stations+(s.origin-ref.origin)@ref.axes[0],
                ref.profile.stations) for s in trunk):
            shared=False
    if shared:
        bounds=[s.profile.bounds+(s.origin-ref.origin)@ref.axes[0] for s in trunk]
        full=replace(ref.profile,bounds=np.array([min(b[0] for b in bounds),max(b[1] for b in bounds)]))
        coords,f=full.ring_mesh(ref.origin,ref.axes)
        if coefficients is not None:
            coords+=trunk_reference_field(coords,structures,coefficients,FEATURES)
        points.append(coords);faces.append(f)
        offset=len(coords)
    for k,s in enumerate(structures):
        if shared and s.name in TORSO:
            continue
        if s.profile is not None:
            coords,f=s.profile.ring_mesh(s.origin,s.axes)
        else:
            if s.profile_mode:
                # A landmark without attributed native geometry is not a
                # measured volume. Do not display a fabricated cylinder.
                continue
            local=np.concatenate([np.column_stack((np.full(16,t),np.cos(angles),np.sin(angles))) for t in (-1.,0.,1.)])
            coords=s.world(local)
            f=[]
            for ring in range(2):
                for i in range(16):
                    aa=ring*16+i;bb=ring*16+(i+1)%16
                    f.extend(((aa,bb,bb+16),(aa,bb+16,aa+16)))
            f=np.asarray(f,np.int32)
        if coefficients is not None:
            coords+=s.basis(coords)@coefficients[k*FEATURES:(k+1)*FEATURES]
        points.append(coords);faces.append(f+offset)
        offset+=len(coords)
    if not points:
        return np.empty((0,3)),np.empty((0,3),np.int32)
    return np.concatenate(points),np.concatenate(faces)


def solve(vertices,faces,structures,group,edges,lengths,graph,entries,cancel,progress=lambda _:None,
          *,normal_term=True,relations=True,on_field=None,threads=0,solver_mode="auto"):
    """Return full native-connectivity geometry and complete numerical provenance."""
    points=np.asarray(vertices,dtype=np.float64)
    progress("AGE: anatomical influence fields")
    influence=influence_weights(structures,group,edges,lengths,graph,cancel,relations=relations)
    B=design(points,structures,influence,cancel)
    mass,delta,normals,owner,precision,force=observations(len(points),entries)
    progress("AGE: fitting volumetric anatomical field")
    bone,tissue=support_scores(points,group,structures,cancel)
    weights=anatomical_edge_weights(points,edges,lengths,structures,group,relations,support=(bone,tissue),cancel=cancel)
    coefficients,base=fit_field(points,B,structures,mass,delta,normals,edges,precision,force,cancel,
                                normal_term=normal_term,relations=relations,strain=weights[1],group=group)
    del B
    if on_field is not None:
        on_field(points+base,coefficients,influence)
    progress("AGE: solving pose-relative surface residual")
    residual,stats=detail_field(points,edges,lengths,structures,group,mass,delta,normals,base,precision,force,cancel,
                                normal_term=normal_term,relations=relations,weights=weights,
                                progress=progress,threads=threads,solver_mode=solver_mode)
    applied=base+residual
    after=points+applied
    if not np.isfinite(after).all():
        raise ArithmeticError("AGE generated non-finite surface geometry.")
    components=decompose(points,applied,structures,group)
    i,j=edges.T
    strain_norm=np.linalg.norm(applied[j]-applied[i],axis=1)/lengths
    chosen,normal_vectors,normal_weights=normal_edges(edges,normals,mass)
    ni,nj=chosen.T
    if len(chosen):
        before_normal=np.einsum("ij,ij->i",points[nj]-points[ni],normal_vectors)
        after_normal=np.einsum("ij,ij->i",after[nj]-after[ni],normal_vectors)
        normal_before=float(np.sqrt(np.average(before_normal**2,weights=normal_weights)))
        normal_after=float(np.sqrt(np.average(after_normal**2,weights=normal_weights)))
    else:
        normal_before=normal_after=None
    stats.update(relative_displacement_gradient_rms=float(np.sqrt(np.mean(strain_norm**2))) if len(strain_norm) else None,
                 observed_edge_normal_tangency_rms_before=normal_before,
                 observed_edge_normal_tangency_rms_after=normal_after,
                 elastic_total_displacement=True,
                 observed_vertices=int((mass>0).sum()),inferred_changed_vertices=int(((mass==0)&(np.linalg.norm(applied,axis=1)>0)).sum()),
                 displacement_rms=float(np.sqrt(np.mean(np.sum(applied**2,axis=1)))),
                 observed_directional_residual_rms=float(np.sqrt(max(0.,np.einsum("ij,ijk,ik->",applied-delta,precision,applied-delta))/mass.sum())) if mass.sum()>0 else None,
                 anatomical_groups=[s.name for s in structures],normal_term=normal_term,relational_guidance=relations)
    arrays=dict(anatomical_group=group,anatomical_group_names=np.array([s.name for s in structures]),
                observation_weight=mass,direct_observation_owner=owner,vertex_source=owner,
                vertex_kind=np.where(mass>0,1,np.where(np.linalg.norm(applied,axis=1)>0,2,0)).astype(np.uint8),
                proposed_displacement=delta,applied_displacement=applied,volumetric_displacement=base,
                residual_displacement=residual,anatomical_displacement_components=components,
                observation_normals=normals,observation_precision=precision,coefficients=coefficients,influence_data=influence.data,
                influence_indices=influence.indices,influence_indptr=influence.indptr,
                influence_shape=np.array(influence.shape),source_photos=np.array([e.source for e in entries]),
                source_regions=np.array([e.region for e in entries]))
    if any(s.profile_mode for s in structures):
        arrays.update(profile_arrays(structures))
        arrays.update(anatomical_bone_support=bone,anatomical_muscle_support=tissue)
        stats.update(articulated_reference_parts=sum(len(s.reference_parts) for s in structures),
                     mean_bone_support=float(bone.mean()),mean_muscle_support=float(tissue.mean()),
                     anatomical_reference_source="BodyParts3D 3.0",anatomical_reference_revision=SOURCE_REVISION,
                     adaptive_profiles=True,profile_support=[
                         dict(name=s.name,vertices=int((group==k).sum()),
                              angular_sample_fraction=float((s.profile.support>0).mean()) if s.profile is not None else 0.,
                              shared_trunk_profile=s.name in TORSO and s.profile is not None,
                              reference_volume_available=s.profile is not None)
                         for k,s in enumerate(structures)])
    return after,arrays,stats
