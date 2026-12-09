"""Pose-transferred BodyParts3D reference geometry and soft structural support.

This is inferred reference anatomy, not a medical segmentation. The structural
atlas uses actual component meshes and approximate pose anchors; the subject
surface always retains its independent native topology and photographic fit.
"""
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy.spatial import cKDTree

from .age_atlas_data import ATLAS, SOURCE_REVISION
from .age_atlas_extended import EXTENDED_ATLAS, SOURCE_ENDS
from .backend import check_cancel
from .highpoly_mesh import BLOCK

SIDES=("left","right")
TORSO_IDS={
    "thorax":("7857","7987","8175","8202","8533","8534","7487","9165","9945","10081",
              "13322","13323","79979","79980","34690","34691"),
    "abdomen":("13072","13076"),
    "pelvis":("16586","16587","16202","22328","22329"),
}
LIMB_IDS={
    "right upper arm":("23130",),"left upper arm":("23131",),
    "right forearm":("23464","23467"),"left forearm":("23465","23468"),
    "right thigh":("24474",),"left thigh":("24475",),
    "right lower leg":("24477","24480"),"left lower leg":("24478","24481"),
}
MUSCLES={"79979","79980","34690","34691","22328","22329"}
REFERENCE_CREDIT=("BodyParts3D, Copyright (c) The Database Center for Life Science; "
                  "CC BY-SA 2.1 Japan; clustered and subject-relative inferred reference. "
                  "https://creativecommons.org/licenses/by-sa/2.1/jp/")


@dataclass(frozen=True)
class ReferencePart:
    id: str
    name: str
    kind: str
    vertices: np.ndarray
    faces: np.ndarray
    source_blob: str
    source_triangles: int


@lru_cache(maxsize=1)
def source_parts():
    result={}
    for id,p in {**ATLAS,**EXTENDED_ATLAS}.items():
        v=np.asarray(p["vertices"],float)
        if id in EXTENDED_ATLAS:
            v*=.1
        f=np.asarray(p["faces"],np.int32)
        if (v.ndim!=2 or v.shape[1]!=3 or f.ndim!=2 or f.shape[1]!=3 or not len(f) or
                f.min()<0 or f.max()>=len(v) or not np.isfinite(v).all()):
            raise ValueError("Invalid source atlas geometry: FMA"+id)
        v.setflags(write=False);f.setflags(write=False)
        result[id]=ReferencePart(id,p["name"],"muscle" if id in MUSCLES else "bone",
                                 v,f,p["sha"],int(p["source_triangles"]))
    return result


def normalized(x):
    length=np.linalg.norm(x)
    return x/length if length>np.finfo(float).eps else None


def axes_for(direction,lateral,anterior):
    a=normalized(direction)
    if a is None:
        return None
    b=normalized(lateral-a*np.dot(a,lateral))
    if b is None:
        b=normalized(np.cross(anterior,a))
    if b is None:
        hint=np.eye(3)[np.argmin(np.abs(a))]
        b=normalized(hint-a*np.dot(a,hint))
    c=np.cross(a,b)
    if np.dot(c,anterior)<0:
        b,c=-b,-c
    return np.stack((a,b,c))


def source_anchors():
    # The source has a shared x-left, y-posterior, z-superior frame.
    # These are end-slice centroid proxies from the original full STL,
    # not surface-bounded or clinically measured joint centers.
    shoulder=np.array([SOURCE_ENDS[id]["centers"][0] for id in ("23131","23130")])
    hips=np.array([SOURCE_ENDS[id]["centers"][0] for id in ("24475","24474")])
    return shoulder,hips


def frame_from_trunk(shoulders,hips):
    if not np.isfinite(shoulders).all() or not np.isfinite(hips).all():
        return None
    shoulder,hip=shoulders.mean(axis=0),hips.mean(axis=0)
    widths=np.array([np.linalg.norm(shoulders[0]-shoulders[1]),np.linalg.norm(hips[0]-hips[1])])
    length=float(np.linalg.norm(hip-shoulder))
    if min(float(widths.min()),length)<=np.finfo(float).eps:
        return None
    lateral=shoulders[0]-shoulders[1]+hips[0]-hips[1]
    anterior=normalized(np.cross(lateral,shoulder-hip))
    if anterior is None:
        return None
    axes=axes_for(hip-shoulder,lateral,anterior)
    return shoulder,axes,length,widths


def mapped_reference(structures,joints,cancel):
    """Use actual anatomical component geometry in supported pose domains."""
    from dataclasses import replace
    source=source_parts()
    source_frame=frame_from_trunk(*source_anchors())
    target_frame=frame_from_trunk(joints[[11,12]],joints[[23,24]])
    mapped=[]
    for s in structures:
        check_cancel(cancel)
        selected=[]
        if s.profile is None:
            mapped.append(s)
            continue
        if s.name in TORSO_IDS and target_frame is not None and source_frame is not None:
            origin,A,length,width=target_frame
            ref,B,span,reference_width=source_frame
            axial_scale=length/span
            for id in TORSO_IDS[s.name]:
                p=source[id]
                local=(p.vertices-ref)@B.T
                t=local[:,0]/span
                lateral_scale=np.interp(t,[0,1],width/reference_width)
                # Subject internal AP dimensions are not observed. Preserve
                # reference proportions using an inferred size scale.
                scale=np.column_stack((np.full(len(local),axial_scale),lateral_scale,
                                       np.sqrt(axial_scale*lateral_scale)))
                v=origin+(local*scale)@A
                selected.append(replace(p,vertices=v))
        elif s.name in LIMB_IDS and not s.inferred:
            ids=LIMB_IDS[s.name]
            begin,end=np.asarray(SOURCE_ENDS[ids[0]]["centers"],float)
            B=axes_for(end-begin,np.array([1.,0.,0.]),np.array([0.,-1.,0.]))
            span=np.linalg.norm(end-begin)
            scale=np.linalg.norm(s.end-s.start)/span
            if B is not None and np.isfinite(scale) and scale>0:
                for id in ids:
                    p=source[id]
                    local=(p.vertices-begin)@B.T
                    v=s.start+(local*scale)@s.axes
                    selected.append(replace(p,vertices=v))
        mapped.append(replace(s,reference_parts=tuple(selected)))
    return mapped


def support_scores(points,group,structures,cancel):
    """Approximate proximity to actual mapped bone/muscle mesh samples.

    Scale is derived from the subject profile, not a generic tissue thickness.
    The scores are soft guidance only; they do not prove an anatomical contact.
    """
    bone=np.zeros(len(points));tissue=np.zeros(len(points))
    for k,s in enumerate(structures):
        check_cancel(cancel)
        ids=np.flatnonzero(group==k)
        if not len(ids) or not s.reference_parts:
            continue
        width=max(float(np.mean(s.scales[1:]))*.5,np.finfo(float).eps)
        for kind,out in (("bone",bone),("muscle",tissue)):
            clouds=[p.vertices for p in s.reference_parts if p.kind==kind]
            if not clouds:
                continue
            tree=cKDTree(np.concatenate(clouds))
            for start in range(0,len(ids),BLOCK):
                check_cancel(cancel)
                chosen=ids[start:start+BLOCK]
                distance=tree.query(points[chosen],k=1)[0]
                out[chosen]=np.exp(-.5*(distance/width)**2)
    return bone,tissue


def structural_mesh(structures,kind,coefficients=None,features=10):
    """Inspectable reference with per-face FMA ownership and source metadata.

    Bone adaptation uses the fitted segment endpoints (pose/axial scale);
    it does not apply soft-tissue deformation or replace any subject triangles.
    """
    vertices=[];faces=[];owners=[];parts=[];offset=0
    for i,s in enumerate(structures):
        for p in s.reference_parts:
            if p.kind!=kind:
                continue
            v=p.vertices.copy()
            if coefficients is not None:
                c=coefficients[i*features:(i+1)*features]
                if kind=="bone":
                    ends=np.stack((s.start,s.end))
                    after=ends+s.basis(ends)[:,:2]@c[:2]
                    direction=after[1]-after[0]
                    axes=axes_for(direction,s.axes[1],s.axes[2])
                    if axes is not None:
                        local=(v-s.start)@s.axes.T
                        local[:,0]*=np.linalg.norm(direction)/np.linalg.norm(s.end-s.start)
                        v=after[0]+local@axes
                else:
                    v+=s.basis(v)@c
            vertices.append(v);faces.append(p.faces+offset)
            owners.append(np.full(len(p.faces),int(p.id),np.int32))
            parts.append(p);offset+=len(v)
    if not vertices:
        return None
    return (np.concatenate(vertices),np.concatenate(faces).astype(np.int32)),np.concatenate(owners),parts


def reference_arrays(structures):
    vo=[0];fo=[0];v=[];f=[];ids=[];names=[];kinds=[];blobs=[];counts=[];owners=[]
    for i,s in enumerate(structures):
        for p in s.reference_parts:
            v.append(p.vertices);f.append(p.faces)
            vo.append(vo[-1]+len(p.vertices));fo.append(fo[-1]+len(p.faces))
            ids.append(p.id);names.append(p.name);kinds.append(p.kind);blobs.append(p.source_blob)
            counts.append(p.source_triangles);owners.append(i)
    return dict(reference_vertices=np.concatenate(v) if v else np.empty((0,3)),
                reference_faces=np.concatenate(f) if f else np.empty((0,3),np.int32),
                reference_vertex_offsets=np.asarray(vo),reference_face_offsets=np.asarray(fo),
                reference_structure=np.asarray(owners,np.int32),reference_ids=np.asarray(ids,dtype=str),
                reference_names=np.asarray(names,dtype=str),reference_kinds=np.asarray(kinds,dtype=str),
                reference_source_blobs=np.asarray(blobs,dtype=str),reference_source_triangles=np.asarray(counts,np.int64),
                reference_source_revision=np.asarray(SOURCE_REVISION))


def read_reference(data,i):
    if "reference_structure" not in data:
        return ()
    result=[]
    for j in np.flatnonzero(data["reference_structure"]==i):
        a,b=data["reference_vertex_offsets"][j:j+2]
        c,d=data["reference_face_offsets"][j:j+2]
        result.append(ReferencePart(str(data["reference_ids"][j]),str(data["reference_names"][j]),
                                    str(data["reference_kinds"][j]),data["reference_vertices"][a:b],
                                    data["reference_faces"][c:d],str(data["reference_source_blobs"][j]),
                                    int(data["reference_source_triangles"][j])))
    return tuple(result)
