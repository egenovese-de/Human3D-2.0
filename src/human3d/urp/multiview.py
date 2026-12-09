"""Direct, independently reconstructed supporting-view surface evidence.

All source depths originate in that photo's native PIFuHD mesh, never its
unseen rear prediction. A subject-relative torso frame supplies a common
right-handed similarity. Pose-changed regions without reliable alignment are
excluded explicitly; no reflection, guessed rear mesh or generic skin.
"""
from dataclasses import dataclass
import numpy as np
from scipy import ndimage
from ..xp.backend import check_cancel
from ..xp.highpoly_photo import project,rasterize
from ..xp.postxp_views import segments,label_points,REGIONS as AGE_REGIONS
from .anatomy import place_joints,vertex_normals,report_region,REGIONS
from .visibility import sample,vertex_visibility,TargetEvidence


def torso_frame(joints):
    j=np.asarray(joints,float)[[11,12,23,24]]
    if not np.isfinite(j).all():
        raise ValueError("Four corresponding shoulder and hip landmarks are required.")
    shoulder,hip=j[:2].mean(0),j[2:].mean(0)
    up=shoulder-hip
    span=np.linalg.norm(up)
    if span<=1e-8:
        raise ValueError("Degenerate torso axis.")
    up/=span
    lateral=j[0]-j[1]+j[2]-j[3]
    lateral-=np.dot(lateral,up)*up
    length=np.linalg.norm(lateral)
    if length<=span*.1:
        raise ValueError("Torso lateral direction ambiguous in this view.")
    lateral/=length
    anterior=np.cross(lateral,up)
    return j.mean(0),np.column_stack((lateral,up,anterior)),float(span)


def align_joints(target_joints,source_joints):
    """Target native coordinates -> supporting native coordinates.

    An anatomical left/right axis distinguishes a rear view from a front
    view. Translation along viewing depth is inferred from native torso
    intervals (not calibrated camera depth).
    """
    tc,tf,th=torso_frame(target_joints)
    sc,sf,sh=torso_frame(source_joints)
    rotation=sf@tf.T
    scale=sh/th
    shift=sc-scale*(rotation@tc)
    mapped=scale*(target_joints@rotation.T)+shift
    valid=np.isfinite(mapped).all(1)&np.isfinite(source_joints).all(1)
    residual=np.full(33,np.nan)
    residual[valid]=np.linalg.norm(mapped[valid]-source_joints[valid],axis=1)
    if not np.isfinite(scale) or scale<=0 or np.linalg.det(rotation)<.999:
        raise ValueError("Invalid right-handed similarity.")
    rms=float(np.sqrt(np.mean(residual[[11,12,23,24]]**2)))
    if rms>sh*.22:
        raise ValueError("Torso correspondence disagreement too large for direct transfer.")
    return rotation,float(scale),shift,residual,{"rotation":rotation.tolist(),"scale":float(scale),
        "translation":shift.tolist(),"torso_rms":rms,"source_torso_span":sh,
        "source_camera_direction_in_target":rotation[2].tolist(),
        "target_source_camera_cosine":float(rotation[2,2]),
        "metric_calibration":False,"cross_view_identity":"user supplied references; not independently verified"}


# Use only anatomically compatible surface domains. Elbow/knee neighborhoods
# follow the supported long bones, while head and hands need their own anchors.
def broad_region(name):
    if name in ("head/face","neck"):
        return "head"
    if name in ("chest","abdomen/waist","pelvis/gluteal"):
        return "trunk"
    side,_,part=name.partition(" ")
    if side not in ("left","right"):
        return "unassigned"
    if part in ("shoulder","upper arm","elbow","forearm","wrist","hand"):
        return side+" arm"
    return side+" leg"


DOMAINS=("head","trunk","left arm","right arm","left leg","right leg","unassigned")
AGE_TO_DOMAIN=np.asarray([DOMAINS.index(broad_region(r)) for r in AGE_REGIONS]+[len(DOMAINS)-1],np.int16)
DOMAIN_ANCHORS=((0,2,5,7,8),(11,12,23,24),(11,13,15),(12,14,16),(23,25,27),(24,26,28),())


def domain_labels(points,joints,cancel):
    parts=segments(joints)
    result=np.empty(len(points),np.int16)
    for start in range(0,len(points),32768):
        check_cancel(cancel)
        sl=slice(start,start+32768)
        result[sl]=AGE_TO_DOMAIN[label_points(points[sl],parts)]
    return result


@dataclass
class SupportView:
    digest: str
    native_result: str
    evidence: TargetEvidence
    rotation: np.ndarray
    scale: float
    translation: np.ndarray
    target_joints: np.ndarray
    source_joints: np.ndarray
    region_confidence: np.ndarray
    metadata: dict

    def transform(self,points):
        return self.scale*(points@self.rotation.T)+self.translation

    def inverse(self,points):
        return ((points-self.translation)@self.rotation)/self.scale

    def persist(self,path):
        e=self.evidence
        np.savez_compressed(path,observed=e.observed,front_depth=e.front,back_depth=e.back,
            foreground=e.foreground if e.foreground is not None else np.isfinite(e.front),
            has_foreground=np.asarray(e.foreground is not None),
            rotation=self.rotation,scale=np.asarray(self.scale),translation=self.translation,
            target_joints=self.target_joints,source_joints=self.source_joints,
            region_confidence=self.region_confidence,crop=np.asarray(e.crop),grid=np.asarray(e.grid))

    @classmethod
    def restore(cls,data,metadata):
        mask=data["foreground"] if bool(data["has_foreground"]) else None
        e=TargetEvidence(len(data["observed"]),None,data["observed"],mask,data["front_depth"],
            data["back_depth"],None,tuple(data["crop"]),int(data["grid"]))
        return cls(metadata["photo_digest"],metadata["native_result"],e,data["rotation"],
                   float(data["scale"]),data["translation"],data["target_joints"],
                   data["source_joints"],data["region_confidence"],metadata)


def prepare_support(target_joints,source_joints,source_evidence,digest,native_id):
    r,s,t,residual,info=align_joints(target_joints,source_joints)
    span=info["source_torso_span"]
    confidence=np.zeros(len(DOMAINS))
    for k,ids in enumerate(DOMAIN_ANCHORS):
        known=residual[list(ids)]
        known=known[np.isfinite(known)]
        if len(known)<(3 if k==1 else 2):
            continue
        error=float(np.sqrt(np.mean(known**2)))
        # Do not transfer a different articulated pose through an unrelated
        # limb. The torso is registered independently of the arms and legs.
        confidence[k]=np.exp(-.5*(error/(span*.10))**2) if error<span*.23 else 0.
    info.update(photo_digest=digest,native_result=native_id,status="registered",
                domain_confidence={name:float(c) for name,c in zip(DOMAINS,confidence)},
                method="right-handed subject torso frame with pose-domain agreement",
                source_surface="front-visible native PIFuHD mesh from this photograph",
                limitations="relative depth gauge and same-pose domain transfer; no full articulated retargeting")
    return SupportView(digest,native_id,source_evidence,r,s,t,target_joints,source_joints,confidence,info)


def constraints(vertices,faces,target,views,cancel,*,normals=None,domains=None):
    """Independent source ray-depth observations in target native coordinates.

    Only actual front-visible source surface samples are used. Target
    front-facing visible detail has priority; opposite views supply posterior
    geometry rather than a second guessed back. Contributions are accumulated
    in the same SPD objective as rank-one directional constraints.
    """
    points=np.asarray(vertices,dtype=float)
    n=len(points)
    matrix=np.zeros((n,3,3),np.float32)
    rhs=np.zeros((n,3),np.float32)
    const=np.zeros(n,np.float32)
    weight=np.zeros(n,np.float32)
    owner=np.full(n,-1,np.int16)
    strongest=np.zeros(n,np.float32)
    summaries=[]
    if not views:
        return matrix,rhs,const,weight,owner,summaries
    normals=vertex_normals(points,faces) if normals is None else normals
    _,_,target_front,_=vertex_visibility(points,target)
    height=max(float(np.ptp(points,axis=0).max()),1e-8)
    for index,view in enumerate(views):
        check_cancel(cancel)
        e=view.evidence
        mapped=view.transform(points)
        projected=rasterize(mapped,faces,e.size,cancel)
        xy=project(mapped,e.size)
        ix=np.rint(xy).astype(np.int64)
        in_frame=((ix>=0)&(ix<e.size)).all(1)
        ix=np.clip(ix,0,e.size-1)
        x,y=ix.T
        ray=view.rotation[2]
        facing=normals@ray
        # Protect the observed target frontal surface even if the second
        # model guesses a different version of it.
        target_priority=target_front & (normals[:,2]>.30)
        visible=in_frame & np.isfinite(projected[y,x]) & (abs(projected[y,x]-mapped[:,2])<=4/max(2,min(e.grid,e.size))) & (facing>.15)
        valid_source=np.isfinite(e.front)&e.observed
        if e.foreground is not None:
            valid_source &= e.foreground
        source_valid=valid_source[y,x]
        ids=np.flatnonzero(visible & source_valid & ~target_priority)
        # Interpolate only inside valid front raster support; never bridge
        # a depth discontinuity or a missing/occluded source pixel.
        border=ndimage.distance_transform_edt(valid_source)
        valid_float=valid_source.astype(np.float32)
        finite_depth=np.where(valid_source,e.front,0).astype(np.float32)
        # Suppress interpolation across a discontinuity/occluding limb.
        # Use only valid adjacent depths and scale the jump to native units.
        discontinuity=np.zeros_like(finite_depth)
        for axis in (0,1):
            first=[slice(None),slice(None)];second=first.copy()
            first[axis]=slice(None,-1);second[axis]=slice(1,None)
            a,b=tuple(first),tuple(second)
            jump=np.where(valid_source[a]&valid_source[b],abs(finite_depth[a]-finite_depth[b]),0.)
            np.maximum(discontinuity[a],jump,out=discontinuity[a])
            np.maximum(discontinuity[b],jump,out=discontinuity[b])
        counts=0;initial_square=0.;sum_w=0.;posterior=0
        for start in range(0,len(ids),32768):
            check_cancel(cancel)
            selected=ids[start:start+32768]
            pos=xy[selected]
            coverage=sample(valid_float,pos)
            depth=np.divide(sample(finite_depth,pos),coverage,
                            out=mapped[selected,2].copy(),where=coverage>1e-6)
            obs=mapped[selected].copy();obs[:,2]=depth
            target_labels=(domains[selected] if domains is not None else
                           domain_labels(points[selected],view.target_joints,cancel))
            source_labels=domain_labels(obs,view.source_joints,cancel)
            delta=(depth-mapped[selected,2])/view.scale
            rim=sample(border,pos)
            confidence=(coverage>.98)*np.clip(rim/3.,0,1)*np.clip((facing[selected]-.15)/.55,0,1)
            confidence*=view.region_confidence[target_labels]*(target_labels==source_labels)
            confidence/=1+(sample(discontinuity,pos)/(view.scale*height*.015))**2
            # Suppress gross mismatches due to limb crossings/registration,
            # while retaining actual volume differences at ordinary scale.
            confidence*=1/(1+(delta/(height*.09))**2)
            confidence=np.where(np.isfinite(delta),confidence,0.)
            delta=np.where(np.isfinite(delta),delta,0.)
            take=confidence>1e-5
            sel=selected[take];c=confidence[take];dd=delta[take]
            if not len(sel):
                continue
            matrix[sel]+=c[:,None,None]*np.outer(ray,ray)
            rhs[sel]+=(c*dd)[:,None]*ray
            const[sel]+=c*dd**2
            weight[sel]+=c
            best=c>strongest[sel]
            owner[sel[best]]=index;strongest[sel[best]]=c[best]
            counts+=len(sel);posterior+=int((normals[sel,2]<-.15).sum())
            initial_square+=float(np.sum(c*dd**2));sum_w+=float(c.sum())
        summaries.append({**view.metadata,"supported_vertices":int(counts),"posterior_vertices":posterior,
                          "weighted_depth_rms":float(np.sqrt(initial_square/sum_w)) if sum_w else None,
                          "target_front_protected":int(target_priority.sum()),
                          "status":"contributed" if counts else "no_compatible_visible_surface"})
    return matrix,rhs,const,weight,owner,summaries
