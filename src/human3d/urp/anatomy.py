"""Subject-derived AGE anatomy for URP. No population skin template.

The generic analytic reference helpers below are retained for controlled
experiments only. Production uses StructuralReference and direct profiles.
"""
from dataclasses import dataclass
import numpy as np
from scipy.spatial import cKDTree
from ..xp.backend import check_cancel
from ..xp.age import scaffold,cage_mesh,attachments,Structure
from ..xp.age_profiles import (profile_arrays,atlas_reference_mesh,ATLAS_NOTE,
    SOURCE_REVISION,STRUCTURAL_IDS,TISSUE_IDS,ANGLES,TAU,read_profile)
from ..xp.postxp_views import segments,label_points
from .visibility import sample
from ..xp.highpoly_photo import project

REGIONS = ("head/face", "neck", "thorax", "abdomen", "pelvis",
           "left upper arm", "right upper arm", "left forearm/hand", "right forearm/hand",
           "left thigh", "right thigh", "left calf/foot", "right calf/foot", "unassigned")


def vertex_normals(vertices, faces):
    normals = np.zeros_like(vertices, dtype=float)
    for start in range(0, len(faces), 65536):
        f = faces[start:start+65536]
        a, b, c = vertices[f].transpose(1, 0, 2)
        n = np.cross(b-a, c-a)
        for col in f.T:
            np.add.at(normals, col, n)
    length = np.linalg.norm(normals, axis=1)
    return normals / np.maximum(length[:, None], 1e-15)


@dataclass
class AnatomicalRepresentation:
    vertices: np.ndarray
    faces: np.ndarray
    membership: np.ndarray
    segments: tuple
    metadata: dict

    def persist(self, path):
        np.savez_compressed(path, vertices=self.vertices, faces=self.faces, membership=self.membership,
                            segment_groups=np.asarray([g for g,_ in self.segments],dtype=np.int16),
                            segments=np.asarray([s for _,s in self.segments],dtype=float).reshape(-1,2,3))


def surface_samples(prior):
    """Use actual posed skin surface, not region-normalized skeleton distance."""
    v,f=prior.vertices,prior.faces
    n=vertex_normals(v,f)
    a,b,c=v[f].transpose(1,0,2)
    cross=np.cross(b-a,c-a)
    lengths=np.linalg.norm(cross,axis=1)
    good=lengths>1e-12
    # Centroids and edge midpoints reduce tessellation-density bias.
    face=f[good]
    edge=np.unique(np.sort(np.concatenate((face[:,[0,1]],face[:,[1,2]],face[:,[2,0]])),axis=1),axis=0)
    points=np.vstack((v,v[face].mean(1),v[edge].mean(1)))
    normals=np.vstack((n,cross[good]/lengths[good,None],n[edge].mean(1)))
    normals/=np.maximum(np.linalg.norm(normals,axis=1)[:,None],1e-12)
    weights=np.vstack((prior.membership,prior.membership[face].mean(1),prior.membership[edge].mean(1)))
    return points,normals,weights


def correspondence(vertices, faces, prior, cancel):
    """Soft semantic transfer from one globally posed anatomical surface.

    Candidate selection uses absolute physical distance on the surface.
    Orientation only ranks nearby samples; it cannot attract a hand into
    a large, distant torso region. Labels are continuous skin memberships.
    """
    normals=vertex_normals(vertices,faces)
    p,pn,pm=surface_samples(prior)
    tree=cKDTree(p)
    height=max(float(np.ptp(prior.vertices,axis=0).max()),1e-8)
    n=len(vertices)
    points=np.empty_like(vertices,dtype=float)
    directions=np.empty_like(vertices,dtype=float)
    confidence=np.zeros(n)
    membership=np.zeros((n,len(REGIONS)),np.float32)
    k=min(12,len(p))
    for start in range(0,n,32768):
        check_cancel(cancel)
        sl=slice(start,min(start+32768,n))
        q=vertices[sl]
        distance,ids=tree.query(q,k=k)
        distance=distance.reshape(len(q),k)
        ids=ids.reshape(len(q),k)
        alignment=np.clip(np.einsum("ijk,ik->ij",pn[ids],normals[sl]),-1,1)
        # Softmin in physical units: distance dominates; orientation resolves
        # nearby facing surfaces without allowing distant semantic matches.
        scale=np.maximum(distance[:,0],height*.006)
        cost=(distance-distance[:,0,None])/scale[:,None]+.6*(1-alignment)
        w=np.exp(-3*(cost-cost.min(1)[:,None]))
        w/=w.sum(1)[:,None]
        mix=np.einsum("ij,ijk->ik",w,pm[ids])
        group=mix.argmax(1)
        # Geometry attraction comes from a single coherent region (with
        # overlapping soft skin weights), not an average of opposing limbs.
        gw=w*pm[ids,group[:,None]]
        gw=np.where(gw.sum(1)[:,None]>1e-12,gw,w)
        gw/=gw.sum(1)[:,None]
        points[sl]=np.einsum("ij,ijk->ik",gw,p[ids])
        direction=np.einsum("ij,ijk->ik",gw,pn[ids])
        norm=np.linalg.norm(direction,axis=1)
        directions[sl]=direction/np.maximum(norm[:,None],1e-12)
        membership[sl]=mix
        top=np.sort(mix,axis=1)
        ambiguity=top[:,-1]-top[:,-2]
        gap=np.linalg.norm(points[sl]-q,axis=1)
        facing=np.clip(np.einsum("ij,ij->i",normals[sl],directions[sl]),0,1)
        confidence[sl]=facing**2*(.25+.75*ambiguity)*np.exp(-.5*(gap/(height*.045))**2)
    groups=membership.argmax(1).astype(np.int16)
    return points,directions,confidence,membership,groups


def volumetric_constraints(vertices,prior,groups,cancel):
    """Independent posed prior's radial section envelopes.

    Each major region uses a continuous principal skeleton/surface axis
    and a local angular/axial radial neighborhood. These are constructive
    radial distance targets, not claims about measured internal tissue.
    Limbs, thorax, abdomen and pelvis only: hands/head/neck need a different
    representation. No independent mesh or region stitching.
    """
    n=len(vertices)
    directions=np.zeros((n,3))
    offsets=np.zeros(n)
    weights=np.zeros(n)
    summaries={}
    height=max(float(np.ptp(prior.vertices,axis=0).max()),1e-8)
    for group,name in enumerate(REGIONS):
        if name in ("head/face","neck","unassigned"):
            continue
        check_cancel(cancel)
        ids=np.flatnonzero(groups==group)
        p=prior.vertices[prior.membership[:,group]>.5]
        pairs=[pair for g,pair in prior.segments if g==group]
        if len(p)<12 or not len(ids) or not pairs:
            continue
        # Restrict combined forearm/hand and calf/foot to the long-bone
        # shaft support; small articulated extremities are not tubes.
        shaft="hand" in name or "foot" in name
        if shaft:
            lengths=np.asarray([np.linalg.norm(pair[1]-pair[0]) for pair in pairs])
            pairs=[pair for pair,length in zip(pairs,lengths) if length>=.65*lengths.max()]
        skeleton=np.asarray(pairs).reshape(-1,3)
        center=skeleton.mean(0)
        if name in ("thorax","abdomen","pelvis"):
            axis=np.array([0.,1.,0.])
        else:
            _,_,vt=np.linalg.svd(skeleton-center,full_matrices=False)
            axis=vt[0]
        u=np.cross(axis,np.eye(3)[np.argmin(np.abs(axis))])
        u/=np.linalg.norm(u)
        w=np.cross(axis,u)
        def local(q):
            q=q-center
            t=q@axis
            radial=q-t[:,None]*axis
            radius=np.linalg.norm(radial,axis=1)
            angle=np.column_stack((radial@u,radial@w))/np.maximum(radius[:,None],1e-12)
            return t,radial,radius,angle
        t,_,r,angle=local(p)
        if shaft:
            shaft_t=(skeleton-center)@axis
            known=(t>=shaft_t.min())&(t<=shaft_t.max())
            t,r,angle=t[known],r[known],angle[known]
            p=p[known]
            if len(p)<12:
                continue
        radius=max(float(np.median(r)),height*.005)
        # Same physical axial and angular distances. Match radial envelope
        # independently of the current native radius.
        tree=cKDTree(np.column_stack((t,angle*radius)))
        count=0
        for start in range(0,len(ids),32768):
            check_cancel(cancel)
            select=ids[start:start+32768]
            qt,rad,qr,qa=local(vertices[select])
            distance,which=tree.query(np.column_stack((qt,qa*radius)),k=min(8,len(p)))
            distance=distance.reshape(len(select),-1)
            which=which.reshape(len(select),-1)
            bandwidth=max(height*.012,radius*.18)
            kernel=np.exp(-.5*(distance/bandwidth)**2)
            total=kernel.sum(1)
            target=np.divide((kernel*r[which]).sum(1),total,out=qr.copy(),where=total>1e-12)
            error=target-qr
            valid=(qr>height*1e-5)&(qt>=t.min()-bandwidth)&(qt<=t.max()+bandwidth)
            confidence=valid*np.exp(-.5*(distance[:,0]/bandwidth)**2)
            directions[select]=rad/np.maximum(qr[:,None],1e-12)
            offsets[select]=error
            weights[select]=confidence
            count+=int((confidence>.05).sum())
        summaries[name]={"supported_vertices":count,"prior_radius":radius,
                         "axial_extent":float(np.ptp(t))}
    return directions,offsets,weights,summaries


# AGE retains finer limb identities internally. Mapping to the historic URP
# report names is for reporting only, never for a nearest-surface attraction.
def report_region(name):
    if name=="skull":
        return "head/face"
    if name in REGIONS:
        return name
    for side in ("left","right"):
        if name==side+" shoulder":
            return side+" upper arm"
        if name in (side+" forearm",side+" hand"):
            return side+" forearm/hand"
        if name in (side+" lower leg",side+" foot"):
            return side+" calf/foot"
    return "unassigned"


def place_joints(registration,target):
    """Use observed XY and learned relative depth, with a single native gauge.

    Clamp only an inferred joint depth to an observed local shell interval.
    The subject mesh is never displaced by this operation. Missing joints
    remain missing; neither atlas dimensions nor a skin template set size.
    """
    pose=registration.get("target_pose",{})
    if pose.get("status")!="provisional":
        raise ValueError("No registered target pose for anatomical scaffold.")
    def array(rows,n):
        return np.asarray([row if row is not None else [np.nan]*n for row in rows],float)
    learned=array(pose["learned_joints_xyz"],3)
    xy=array(pose["observed_native_xy"],2)
    if learned.shape!=(33,3) or xy.shape!=(33,2):
        raise ValueError("Invalid pose dimensions.")
    valid=np.isfinite(learned).all(1)&np.isfinite(xy).all(1)
    ids=np.asarray(pose["fit"]["correspondence_ids"],dtype=int)
    valid &= np.isin(np.arange(33),ids)
    joints=np.column_stack((xy,learned[:,2]))
    joints[~valid]=np.nan
    # Prefer interval medians over nearest single pixel; registration is a
    # geometric inference, not a medical estimate of a bone centre.
    intervals={}
    def interval(point):
        pixel=np.rint(project(point[None],target.size)[0]).astype(int)
        x,y=pixel
        radius=max(1,int(round(target.size*.008)))
        if not (0<=x<target.size and 0<=y<target.size):
            return None
        sl=(slice(max(0,y-radius),min(target.size,y+radius+1)),
            slice(max(0,x-radius),min(target.size,x+radius+1)))
        f,b=target.front[sl],target.back[sl]
        good=np.isfinite(f)&np.isfinite(b)&(f>=b)&target.observed[sl]
        if target.foreground is not None:
            good &= target.foreground[sl]
        if not good.any():
            return None
        return float(np.median(b[good])),float(np.median(f[good]))
    # Torso centre is less likely to intersect an unrelated limb than
    # an individual shoulder/hip landmark.
    gauges=[]
    if valid[[11,12,23,24]].all():
        shoulder=learned[[11,12]].mean(0)
        hip=learned[[23,24]].mean(0)
        shoulder[:2]=xy[[11,12]].mean(0)
        hip[:2]=xy[[23,24]].mean(0)
        for t in (.15,.35,.55,.75,.9):
            point=shoulder*(1-t)+hip*t
            span=interval(point)
            if span is not None:
                gauges.append((span[0]+span[1])/2-point[2])
    if not gauges:
        raise ValueError("No supported torso depth intervals for scaffold placement.")
    gauge=float(np.median(gauges))
    joints[:,2]+=gauge
    for i in np.flatnonzero(valid):
        span=interval(joints[i])
        if span is None:
            continue
        lo,hi=span
        old=float(joints[i,2])
        # Do not place an internal reference exactly on the outer skin.
        margin=.12*(hi-lo)
        joints[i,2]=np.clip(old,lo+margin,hi-margin)
        intervals[str(i)]={"interval":[lo,hi],"depth_adjustment":float(joints[i,2]-old)}
    return joints,{"method":"observed native XY; learned relative Z; common torso interval gauge and local depth bounds",
                   "translation":gauge,"gauge_samples":gauges,"local_intervals":intervals,
                   "metric_calibration":False}


@dataclass
class StructuralReference:
    vertices: np.ndarray
    faces: np.ndarray
    structures: tuple
    native_groups: np.ndarray
    joints: np.ndarray
    metadata: dict
    atlas: dict

    def persist(self,path):
        np.savez_compressed(path,vertices=self.vertices,faces=self.faces,
            native_groups=self.native_groups,landmarks=self.joints,
            names=np.asarray([s.name for s in self.structures]),
            origins=np.asarray([s.origin for s in self.structures]),
            axes=np.asarray([s.axes for s in self.structures]),
            endpoints=np.asarray([[s.start,s.end] for s in self.structures]),
            scales=np.asarray([s.scales for s in self.structures]),
            inferred=np.asarray([s.inferred for s in self.structures]),
            mobility=np.asarray([s.mobility for s in self.structures]),
            attachments=np.asarray(attachments(self.structures),dtype=np.int32).reshape(-1,2),
            **profile_arrays(self.structures))


    @classmethod
    def restore(cls,data,metadata):
        structures=tuple(Structure(str(name),data["origins"][i],data["axes"][i],
            data["scales"][i],data["endpoints"][i,0],data["endpoints"][i,1],
            bool(data["inferred"][i]),float(data["mobility"][i]),
            read_profile(data,i),bool(data["profile_mode"][i]))
            for i,name in enumerate(data["names"]))
        return cls(data["vertices"],data["faces"],structures,data["native_groups"],
                   data["landmarks"],metadata,{})


def fit_prior(vertices,faces,registration,target,cancel,progress):
    """Reuse the actual AGE scaffold, shared profiles and atlas references.

    This is not a separate reconstruction of the skin: native-derived profile
    radii are correlated geometric evidence. Atlas geometry supplies region
    transitions and attachment windows, never outer skin targets.
    """
    progress("URP: placing pose-relative anatomical scaffold")
    joints,gauge=place_joints(registration,target)
    parts=segments(joints)
    if not parts:
        raise ValueError("No supported anatomical segments.")
    labels=np.empty(len(faces),np.int16)
    for start in range(0,len(faces),32768):
        check_cancel(cancel)
        f=faces[start:start+32768]
        labels[start:start+len(f)]=label_points(vertices[f].mean(1),parts)
    structures,groups,edges,lengths,graph=scaffold(vertices,faces,joints,labels,cancel)
    del edges,lengths,graph
    geometry=cage_mesh(structures)
    if not len(geometry[1]):
        raise ValueError("No supported subject cross-sections.")
    atlas={}
    for kind in ("structural","soft tissue"):
        check_cancel(cancel)
        reference=atlas_reference_mesh(structures,joints,kind)
        if reference is not None:
            atlas[kind]=reference
    info={"status":"available","source":"AGE v3 pose-relative subject profiles + BodyParts3D",
          "representation":"native-derived asymmetric scaffold, not generic skin",
          "anatomical_atlas_revision":SOURCE_REVISION,"anatomical_atlas_license":"CC-BY-SA-2.1-JP",
          "anatomical_atlas_attribution":"BodyParts3D, © The Database Center for Life Science",
          "atlas_source_ids":list(STRUCTURAL_IDS+TISSUE_IDS),
          "profile_scope":ATLAS_NOTE,"depth_gauge":gauge,
          "structures":[{"name":s.name,"vertices":int((groups==k).sum()),
            "profile":s.profile is not None,"inferred":bool(s.inferred),
            "supported_sectors":int((s.profile.support>0).sum()) if s.profile is not None else 0}
            for k,s in enumerate(structures)],
          "atlas_parts_published":{kind:int(len(np.unique(value[1]))) for kind,value in atlas.items()},
          "individual_internal_anatomy":"not measured","fallback":None}
    return StructuralReference(*geometry,tuple(structures),groups,joints,info,atlas)


def profile_constraints(vertices,prior,photo,photo_weight,normals,normal_weight,cancel,*,native_normals=None):
    """Anatomical envelope regularizer only where evidence indicates a defect.

    Preserve the local native radius inside a robust tolerance band. Outside
    it, supported profile sectors can help a silhouette discrepancy or
    substantial learned-normal disagreement; unsupported/interpolated sectors
    cannot pull geometry. Atlas attachment windows protect anatomical bulges.
    """
    n=len(vertices)
    direction=np.zeros((n,3))
    offset=np.zeros(n)
    weight=np.zeros(n)
    groups=np.full(n,len(REGIONS)-1,np.int16)
    membership=np.zeros((n,len(REGIONS)),np.float32)
    height=max(float(np.ptp(vertices,axis=0).max()),1e-8)
    summaries={}
    for k,s in enumerate(prior.structures):
        check_cancel(cancel)
        ids=np.flatnonzero(prior.native_groups==k)
        group=REGIONS.index(report_region(s.name))
        groups[ids]=group
        membership[ids,group]=1
        # A radial tube is not an adequate reference for hands, feet,
        # the face or articulations. Their native geometry is preserved.
        if s.profile is None or s.inferred or s.name in ("skull","neck","unassigned") or s.name.endswith((" hand"," foot"," shoulder")):
            continue
        profile=s.profile
        supported=0
        for start in range(0,len(ids),32768):
            check_cancel(cancel)
            sel=ids[start:start+32768]
            local=(vertices[sel]-s.origin)@s.axes.T
            axial=local[:,0]
            center,radii=profile.section(axial)
            radial=local[:,1:]-center
            r=np.linalg.norm(radial,axis=1)
            angle=np.mod(np.arctan2(radial[:,1],radial[:,0]),TAU)*ANGLES/TAU
            k0=np.floor(angle).astype(int)%ANGLES
            k1=(k0+1)%ANGLES
            fraction=angle-np.floor(angle)
            row=np.arange(len(sel))
            target_r=radii[row,k0]*(1-fraction)+radii[row,k1]*fraction
            station=np.clip(np.searchsorted(profile.stations,axial),1,len(profile.stations)-1)
            previous=station-1
            near=np.where(abs(axial-profile.stations[previous])<abs(axial-profile.stations[station]),previous,station)
            # Observed sector support is required at both neighboring angles.
            counts=np.minimum(profile.support[near,k0],profile.support[near,k1])
            confidence=np.minimum(counts/8.,1.)
            inside=(axial>=profile.stations[0])&(axial<=profile.stations[-1])&(r>height*1e-6)
            # Near the atlas's actual attachment windows, allow larger
            # individual soft-tissue variation rather than flatten a bulge.
            sector=np.where(radial[:,1]>=0,np.where(radial[:,0]>=0,0,1),np.where(radial[:,0]>=0,2,3))
            windows=profile.sector_windows(axial)
            anatomical_window=np.isfinite(profile.tissue_windows[sector]).all(1)
            protection=np.where(anatomical_window,windows[row,sector],0.)
            tolerance=np.maximum(.12*target_r,height*.0025)*(1+.75*protection)
            error=target_r-r
            # Only the excess beyond the native variation band is corrected.
            excess=np.sign(error)*np.maximum(abs(error)-tolerance,0.)
            radial_unit=radial/np.maximum(r[:,None],1e-12)
            world=radial_unit@s.axes[1:]
            # The correction must agree with the silhouette direction.
            # Native-derived profiles alone never assert a wrong 3D volume.
            xy_force=np.einsum("ij,ij->i",world[:,:2],photo[sel])
            agreement=np.sign(excess)*xy_force
            evidence=np.clip(photo_weight[sel]*np.maximum(agreement,0)/(height*.0025),0,1)
            if native_normals is not None:
                # A profile outlier with a predicted normal that agrees more
                # with the local anatomical radial direction than with the
                # existing surface provides weak interior evidence.
                # This is not a measured radial displacement.
                predicted=normals[sel]
                radial_agreement=np.einsum("ij,ij->i",world,predicted)
                native_agreement=np.einsum("ij,ij->i",native_normals[sel],predicted)
                corroboration=np.clip((radial_agreement-native_agreement-.1)/.4,0,1)
                evidence=np.maximum(evidence,.25*normal_weight[sel]*corroboration)
            confidence*=inside*evidence*(1-.5*protection)
            direction[sel]=world
            offset[sel]=excess
            weight[sel]=confidence*(abs(excess)>0)
            supported+=int((weight[sel]>1e-8).sum())
        summaries[s.name]={"supported_vertices":supported,"source":"observed AGE radial sectors; contour or weak normal corroboration"}
    return direction,offset,weight,membership,groups,summaries
