"""Subject-derived cross-sectional envelopes and attributed atlas reference.

Profiles are computational shape coordinates inferred from native geometry,
not CT-derived internal anatomy. Atlas geometry is a separate prior/inspection
reference, never a replacement shell.
"""
from dataclasses import dataclass
import numpy as np

from .age_atlas_data import ATLAS, SOURCE_REVISION
from .backend import check_cancel

ANGLES=24
STATIONS=19
TAU=2*np.pi
# Proximal superior extrema of the paired humeri and femora in the same
# BodyParts3D 3.0 coordinate system (verified binary STL triangle vertices).
# They are approximate axial landmarks, not measured joint centres.
SOURCE_SHOULDER_Z=1346.94
SOURCE_HIP_Z=843.105
SOURCE_SPAN=SOURCE_SHOULDER_Z-SOURCE_HIP_Z
# Exact source blobs for the additional axial landmark proxies. Extrema are
# taken from the original full-resolution STL triangle vertices.
AXIAL_SOURCE_BLOBS={
    "23130":"64fe01d3cde7968c55ece5efec913250e36e110f",
    "23131":"3ebc938bcfef968a884b6249cd57ba6bd730fbf5",
    "24474":"ded8f431bee150b6828c531f6014a280634dc47b",
    "24475":"665670a8bc085616d5ed9da7f4789f1af8e1dd8b",
}
TORSO_IDS=("thorax","abdomen","pelvis")
# T12 and L5 centres define atlas-informed anatomical transition levels.
# No source absolute body length or circumference enters the final mesh.
THORAX_END=(SOURCE_SHOULDER_Z-ATLAS["10081"]["source_mean"][2])/SOURCE_SPAN
ABDOMEN_END=(SOURCE_SHOULDER_Z-ATLAS["13076"]["source_mean"][2])/SOURCE_SPAN
TORSO_BOUNDS=np.array([0.,THORAX_END,ABDOMEN_END,1.])
STRUCTURAL_IDS=("9165","10081","13072","13076","7487","16586","16587","8175","8202")
TISSUE_IDS=("79980","79979","22329","22328")
ATLAS_NOTE="BodyParts3D 3.0; attributed reference proxies; no measured subject bones or muscles."


def torso_parameters(joints):
    if not np.isfinite(joints[[11,12,23,24]]).all():
        return None
    shoulder=joints[[11,12]].mean(axis=0)
    hip=joints[[23,24]].mean(axis=0)
    axis=hip-shoulder
    length=float(np.linalg.norm(axis))
    if length<=np.finfo(float).eps:
        return None
    return shoulder,hip,axis/length,length


def torso_pairs(joints):
    params=torso_parameters(joints)
    if params is None:
        return {}
    shoulder,hip,axis,length=params
    centers=shoulder+TORSO_BOUNDS[:,None]*(hip-shoulder)
    return {name:(centers[i],centers[i+1]) for i,name in enumerate(TORSO_IDS)}


def torso_domains(points,group,names,joints):
    params=torso_parameters(joints)
    if params is None or any(name not in names for name in TORSO_IDS):
        return group
    shoulder,hip,axis,length=params
    ids=np.array([names.index(name) for name in TORSO_IDS])
    selected=np.flatnonzero(np.isin(group,ids))
    # Only existing torso attribution is reclassified. Never absorb arms or
    # thighs by Euclidean proximity; disconnected unassigned parts stay so.
    t=(points[selected]-shoulder)@axis/length
    group=group.copy()
    group[selected]=ids[np.searchsorted([THORAX_END,ABDOMEN_END],t,side="right")]
    return group


def interpolate_rows(stations,values,t):
    t=np.asarray(t)
    return np.column_stack([np.interp(t,stations,values[:,k]) for k in range(values.shape[1])])


@dataclass(frozen=True)
class Profile:
    stations: np.ndarray
    centers: np.ndarray
    radii: np.ndarray
    support: np.ndarray
    bounds: np.ndarray
    tissue_windows: np.ndarray

    def center(self,t):
        return interpolate_rows(self.stations,self.centers,t)

    def section(self,t):
        return self.center(t),interpolate_rows(self.stations,self.radii,t)

    def coordinates(self,local):
        t=local[:,0]
        centers=interpolate_rows(self.stations,self.centers,t)
        # Directional radii at the four cardinal angles, independently for
        # anterior/posterior and left/right. Other angles are preserved in
        # the actual cross-section inspection mesh.
        cardinal=interpolate_rows(self.stations,self.radii[:,[0,ANGLES//4,ANGLES//2,3*ANGLES//4]],t)
        d=local[:,1:]-centers
        u=d[:,0]/np.where(d[:,0]>=0,cardinal[:,0],cardinal[:,2])
        v=d[:,1]/np.where(d[:,1]>=0,cardinal[:,1],cardinal[:,3])
        # Bounded basis coordinates outside a region, not displacement or
        # geometry limits. This avoids polynomial blow-up across attachments.
        u=2*u/(1+np.abs(u))
        v=2*v/(1+np.abs(v))
        lo,hi=self.bounds
        axial=2*(t-lo)/max(hi-lo,np.finfo(float).eps)-1
        axial=np.clip(axial,-1.,1.)
        return axial,u,v

    def sector_windows(self,t):
        result=np.ones((len(t),4))
        for k,(lo,hi) in enumerate(self.tissue_windows):
            if np.isfinite([lo,hi]).all():
                # Smooth axial support from the actual atlas muscle extent.
                # Other surface evidence remains active outside this window.
                width=max((hi-lo)/2,np.finfo(float).eps)
                outside=np.maximum(np.maximum(lo-t,t-hi),0.)
                result[:,k]=np.exp(-.5*(outside/width)**2)
        return result

    def ring_mesh(self,origin,axes):
        # Shared torso profiles are sampled at the exact same boundary station.
        lo,hi=self.bounds
        axial=np.unique(np.r_[lo,self.stations[(self.stations>lo)&(self.stations<hi)],hi])
        if len(axial)<2:
            axial=np.array([lo,hi+np.finfo(float).eps])
        centers,radii=self.section(axial)
        angle=np.arange(ANGLES)*TAU/ANGLES
        ring=centers[:,None,:]+radii[:,:,None]*np.column_stack((np.cos(angle),np.sin(angle)))[None,:,:]
        local=np.concatenate((np.broadcast_to(axial[:,None,None],(*ring.shape[:2],1)),ring),axis=2).reshape(-1,3)
        f=[]
        for i in range(len(axial)-1):
            a=i*ANGLES
            for k in range(ANGLES):
                j=(k+1)%ANGLES
                f.extend(((a+k,a+j,a+k+ANGLES),(a+j,a+j+ANGLES,a+k+ANGLES)))
        return local@axes+origin,np.asarray(f,np.int32)


def fit_sections(local,floor,cancel):
    """Robust asymmetric cross-sections, with explicit angular sample support.

    All attributed vertices contribute; nearest-station bins avoid repeated
    full-volume searches. Empty angular bins/sections are interpolated and
    explicitly retain zero observed support. The profile is a reference
    envelope, not a reconstruction resolution limit.
    """
    if len(local)<3:
        return None
    lo,hi=np.percentile(local[:,0],[1,99])
    if hi-lo<floor:
        lo,hi=float(local[:,0].min())-floor/2,float(local[:,0].max())+floor/2
    stations=np.linspace(lo,hi,STATIONS)
    step=max((hi-lo)/(STATIONS-1),floor)
    global_limits=np.percentile(local[:,1:],[5,95],axis=0)
    global_center=global_limits.mean(axis=0)
    global_width=np.maximum((global_limits[1]-global_limits[0])/2,floor)
    centers=np.empty((STATIONS,2))
    radii=np.empty((STATIONS,ANGLES))
    support=np.zeros((STATIONS,ANGLES),np.int32)
    centers[:]=np.nan
    radii[:]=np.nan
    order=np.argsort(local[:,0],kind="stable")
    axial=local[order,0]
    angles=np.arange(ANGLES)
    for k,t in enumerate(stations):
        check_cancel(cancel)
        a,b=np.searchsorted(axial,[t-step,t+step])
        sample=local[order[a:b],1:]
        if len(sample)<3:
            continue
        limits=np.percentile(sample,[5,95],axis=0)
        center=limits.mean(axis=0)
        centers[k]=center
        d=sample-center
        rho=np.linalg.norm(d,axis=1)
        sector=np.rint(np.mod(np.arctan2(d[:,1],d[:,0]),TAU)*ANGLES/TAU).astype(int)%ANGLES
        for j in range(ANGLES):
            values=rho[sector==j]
            support[k,j]=len(values)
            if len(values):
                radii[k,j]=max(float(np.percentile(values,90)),floor)
        valid=np.flatnonzero(np.isfinite(radii[k]))
        if len(valid)>=3:
            radii[k]=np.interp(angles,valid,radii[k,valid],period=ANGLES)
        else:
            width=np.maximum((limits[1]-limits[0])/2,floor)
            phi=angles*TAU/ANGLES
            fallback=1/np.sqrt((np.cos(phi)/width[0])**2+(np.sin(phi)/width[1])**2)
            radii[k]=np.where(np.isfinite(radii[k]),radii[k],fallback)
    valid=np.flatnonzero(np.isfinite(centers[:,0]))
    if len(valid):
        centers=interpolate_rows(stations[valid],centers[valid],stations)
        radii=interpolate_rows(stations[valid],radii[valid],stations)
    else:
        centers[:]=global_center
        phi=angles*TAU/ANGLES
        radii[:]=1/np.sqrt((np.cos(phi)/global_width[0])**2+(np.sin(phi)/global_width[1])**2)
    return Profile(stations,centers,np.maximum(radii,floor),support,np.array([lo,hi]),np.full((4,2),np.nan))


def source_fraction(z):
    return (SOURCE_SHOULDER_Z-np.asarray(z))/SOURCE_SPAN


def tissue_windows(name,origin,axes,joints):
    windows=np.full((4,2),np.nan)
    params=torso_parameters(joints)
    if params is None or name not in ("thorax","pelvis"):
        return windows
    shoulder,hip,axis,length=params
    ids=("79980","79979") if name=="thorax" else ("22329","22328")
    for k,id in enumerate(ids):
        a=ATLAS[id]
        t=source_fraction([a["source_max"][2],a["source_min"][2]])
        world=shoulder+t[:,None]*(hip-shoulder)
        windows[k+(0 if name=="thorax" else 2)]=np.sort((world-origin)@axes[0])
    return windows


def build_profiles(structures,points,group,joints,floor,cancel):
    """Use a shared trunk section field, then pose-relative limb sections."""
    from dataclasses import replace
    names=[s.name for s in structures]
    torso=[i for i,n in enumerate(names) if n in TORSO_IDS]
    common=None
    if len(torso)==3 and torso_parameters(joints) is not None:
        reference=structures[names.index("thorax")]
        ids=np.flatnonzero(np.isin(group,torso))
        common=fit_sections((points[ids]-reference.origin)@reference.axes.T,floor,cancel)
    result=[]
    for k,s in enumerate(structures):
        check_cancel(cancel)
        s=replace(s,profile_mode=True)
        sample=points[group==k]
        if len(sample)<3:
            result.append(s)
            continue
        if common is not None and k in torso:
            # The three trunk domains have the same atlas-informed axis and
            # orientation. Translate the one measured profile to each frame.
            offset=(reference.origin-s.origin)@s.axes.T
            stations=common.stations+offset[0]
            centers=common.centers+offset[1:]
            lo,hi=np.sort((np.stack((s.start,s.end))-s.origin)@s.axes[0])
            if s.name=="thorax":
                lo=min(lo,stations[0])
            if s.name=="pelvis":
                hi=max(hi,stations[-1])
            profile=Profile(stations,centers,common.radii,common.support,np.array([lo,hi]),
                            tissue_windows(s.name,s.origin,s.axes,joints))
        else:
            profile=fit_sections((sample-s.origin)@s.axes.T,floor,cancel)
        if profile is not None:
            # Radius scales derive from the subject within this domain, not a
            # single regional extremum or an atlas circumference.
            lo,hi=profile.bounds
            _,r=profile.section(np.linspace(lo,hi,7))
            widths=np.median((r[:,[0,ANGLES//4]]+r[:,[ANGLES//2,3*ANGLES//4]])/2,axis=0)
            s=replace(s,profile=profile,scales=np.r_[s.scales[0],np.maximum(widths,floor)])
        result.append(s)
    return result


def profile_arrays(structures):
    n=len(structures)
    present=np.array([s.profile is not None for s in structures])
    stations=np.zeros((n,STATIONS))
    centers=np.zeros((n,STATIONS,2))
    radii=np.zeros((n,STATIONS,ANGLES))
    support=np.zeros((n,STATIONS,ANGLES),np.int32)
    bounds=np.zeros((n,2))
    windows=np.full((n,4,2),np.nan)
    for i,s in enumerate(structures):
        if s.profile is None:
            continue
        p=s.profile
        stations[i],centers[i],radii[i],support[i],bounds[i],windows[i]=p.stations,p.centers,p.radii,p.support,p.bounds,p.tissue_windows
    return dict(profile_mode=np.array([s.profile_mode for s in structures]),profile_present=present,profile_stations=stations,profile_centers=centers,
                profile_radii=radii,profile_angular_support=support,profile_bounds=bounds,
                profile_tissue_windows=windows)


def read_profile(data,i):
    if "profile_present" not in data or not bool(data["profile_present"][i]):
        return None
    return Profile(data["profile_stations"][i],data["profile_centers"][i],data["profile_radii"][i],
                   data["profile_angular_support"][i],data["profile_bounds"][i],data["profile_tissue_windows"][i])


def trunk_reference_field(points,structures,coefficients,features):
    """Continuous diagnostic extension of fitted bases through trunk sections.

    Native geometry uses geodesic weights. Atlas/envelope points are not native
    vertices, so evaluate a smooth axial approximation to the same field.
    """
    names=[s.name for s in structures]
    members=[names.index(name) for name in TORSO_IDS]
    ref=structures[members[0]]
    axial=(points-ref.origin)@ref.axes[0]
    values=[]
    weights=[]
    distances=[]
    for i in members:
        s=structures[i]
        if s.profile is None:
            continue
        offset=(s.origin-ref.origin)@ref.axes[0]
        lo,hi=s.profile.bounds+offset
        width=float(np.mean(s.scales[1:]))
        outside=np.maximum(np.maximum(lo-axial,axial-hi),0.)
        distances.append(outside)
        x=np.clip(1-outside/max(width,np.finfo(float).eps),0,1)
        w=x*x*(3-2*x)
        values.append(s.basis(points)@coefficients[i*features:(i+1)*features])
        weights.append(w)
    if not values:
        return np.zeros_like(points)
    weights=np.stack(weights,axis=1)
    total=weights.sum(axis=1)
    # Atlas parts may extend beyond the observed trunk. The nearest terminal
    # domain supplies only an inferred reference displacement in that case.
    missing=total==0
    if missing.any():
        nearest=np.argmin(np.stack(distances,axis=1)[missing],axis=1)
        weights[np.flatnonzero(missing),nearest]=1.
        total=weights.sum(axis=1)
    return np.einsum("ni,nij->nj",weights/total[:,None],np.stack(values,axis=1))


def atlas_reference_mesh(structures,joints,kind="structural",coefficients=None,features=10):
    """Place actual low-resolution atlas proxies in the subject trunk frame.

    This is an inferred, nonclinical reference, not a fitted skeleton. Source
    transverse positions are normalized to the subject envelope; no atlas
    triangles enter the final native mesh.
    """
    params=torso_parameters(joints)
    names=[s.name for s in structures]
    if params is None or any(name not in names for name in TORSO_IDS):
        return None
    ref=structures[names.index("thorax")]
    if ref.profile is None:
        return None
    shoulder,hip,axis,length=params
    # Use the actual source proxy extrema as envelope normalization, not
    # generic anthropometric values.
    source_min=np.min([ATLAS[id]["source_min"] for id in STRUCTURAL_IDS+TISSUE_IDS],axis=0)
    source_max=np.max([ATLAS[id]["source_max"] for id in STRUCTURAL_IDS+TISSUE_IDS],axis=0)
    source_center=(source_min+source_max)/2
    source_half=(source_max-source_min)/2
    parts=STRUCTURAL_IDS if kind=="structural" else TISSUE_IDS
    vertices=[];faces=[];owners=[];offset=0
    for id in parts:
        a=ATLAS[id]
        p=np.asarray(a["vertices"],float)
        t=source_fraction(p[:,2])
        centerline=shoulder+t[:,None]*(hip-shoulder)
        axial=(centerline-ref.origin)@ref.axes[0]
        center,r=ref.profile.section(axial)
        u=(p[:,0]-source_center[0])/source_half[0]
        v=-(p[:,1]-source_center[1])/source_half[1]
        xy=center+np.column_stack((u*np.where(u>=0,r[:,0],r[:,ANGLES//2]),
                                    v*np.where(v>=0,r[:,ANGLES//4],r[:,3*ANGLES//4])))
        world=np.column_stack((axial,xy))@ref.axes+ref.origin
        if coefficients is not None:
            world+=trunk_reference_field(world,structures,coefficients,features)
        f=np.asarray(a["faces"],np.int32)
        vertices.append(world);faces.append(f+offset)
        owners.append(np.full(len(f),int(id),np.int32))
        offset+=len(world)
    return (np.concatenate(vertices),np.concatenate(faces)),np.concatenate(owners)
