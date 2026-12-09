"""Restore original postXP photographic surfaces in URP.

The independent chart solver and cut/stitch implementation are the existing
postXP implementations, not new approximations. Build source-local charts
against each immutable native result; publish them before integration. Keep
the pre-assembly native fusion available as a separate checkpoint.
"""
from dataclasses import dataclass,asdict
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import numpy as np
from PIL import Image
from ..xp.backend import check_cancel,sha
from ..xp.service import verified
from ..xp.highpoly_photo import project,rasterize
from ..xp.postxp import PostXPSettings,LABELS,compact
from ..xp.postxp_artifacts import INDEPENDENT,REGISTERED,FULL
from ..xp.postxp_views import REGIONS,UNASSIGNED,segments
from ..xp.postxp_supermesh import region_map
from ..xp.postxp_replace import layers,solve_chart
from ..xp.postxp_trim import clip_and_replace
from ..xp.postxp_fusion import observe,pixel_depth_range
from ..xp.postxp_evidence import cached,normal_evidence
from ..originals import OriginalStore
from .multiview import domain_labels
from .registration import selected_pose,to_native_xy
from .anatomy import vertex_normals

NAMES=(*REGIONS,UNASSIGNED)
FULL_SOURCE="Target visible surface"


@dataclass
class Chart:
    points: np.ndarray
    faces: np.ndarray
    absolute: np.ndarray
    details: dict
    result: str
    support: object=None


def source_pose(store,view,crop):
    """Reuse the already associated photographic landmarks in native XY."""
    try:
        pixels,confidence,_=selected_pose(store,view)
        xy=to_native_xy(pixels,crop)
        xy[~np.isfinite(confidence)|(confidence<=0)]=np.nan
        return xy
    except (OSError,ValueError,TypeError,KeyError,IndexError):
        return np.full((33,2),np.nan)


def source_mask(raw,size,front):
    isolation=raw.metadata["diagnostics"]["backend"]["subject_isolation"]
    crop=tuple(isolation["crop_xyxy"])
    wh=raw.metadata["diagnostics"].get("preprocessing",{}).get("oriented_wh") or isolation.get("source_wh")
    if wh is None:
        raise ValueError("Source size unavailable for chart registration.")
    # Same nearest mask sampling as the existing postXP View.raster.
    frame=Image.new("L",tuple(wh),255)
    observed=np.asarray(frame.crop(crop).resize((size,size),Image.Resampling.NEAREST))!=0
    if "subject-mask.png" not in raw.metadata["artifacts"]:
        return observed&np.isfinite(front)
    with Image.open(verified(raw,"subject-mask.png")) as source:
        coverage=np.asarray(source.convert("L").crop(crop).resize((size,size),Image.Resampling.NEAREST))
    return observed&(coverage!=0)&(coverage>=isolation.get("mask_threshold",.5)*255)


def normals_for(raw,photo,source_name,native,cache,job,cancel,progress):
    # The original S1 netF output is already available in the URP native
    # inference. Reuse its exact crop raster and model channels, which are
    # the coordinate convention of the legacy S1 chart solver.
    if source_name=="S1":
        item=raw.metadata["diagnostics"].get("backend",{}).get("native_normals",{}).get("front",{})
        name=item.get("artifact")
        if name and name in raw.metadata["artifacts"]:
            vectors=np.load(verified(raw,name),allow_pickle=False)
            if vectors.ndim==4 and vectors.shape[:2]==(1,3):
                vectors=np.moveaxis(vectors[0],0,-1)
            if vectors.ndim==3 and vectors.shape[2]==3 and np.any(np.linalg.norm(vectors,axis=2)>0):
                return vectors,{"source":"cached native PIFuHD netF","native_result":raw.id,
                    "artifact":name,"cache_asset":raw.metadata["artifacts"][name]["sha256"],
                    "coordinates":"native PIFuHD outward XP camera frame","cache_status":"native_inference"}
    # S2/S3 retain the existing predictor/cache, without changing their
    # algorithm or pretending that their CPU predictor is GPU-qualified.
    isolation=raw.metadata["diagnostics"]["backend"]["subject_isolation"]
    mask=verified(raw,"subject-mask.png").read_bytes() if "subject-mask.png" in raw.metadata["artifacts"] else None
    source=OriginalStore(native.directory).path(photo.digest)
    if getattr(native.provider,"root",None) is None:
        raise ValueError("No compatible normal map or configured photographic predictor.")
    folder=job/photo.digest
    folder.mkdir(exist_ok=True)
    return normal_evidence(cache,source,photo,isolation,mask,folder,source_name,native,cancel,progress)


def build_charts(native,raw,photo,vertices,faces,store,view,settings,cancel,progress,publish,*,support=None,is_target=False):
    """Same full/override partition and same independent solver as postXP."""
    cache=native.directory/"postxp-cache"
    cache.mkdir(parents=True,exist_ok=True)
    crop=raw.metadata["diagnostics"]["backend"]["subject_isolation"]["crop_xyxy"]
    xy=source_pose(store,view,crop)
    parts=segments(xy)
    overrides={name:settings.for_region(name) for name in settings.regional if name in NAMES}
    results=[];reports=[];rasters={};predictions={}
    from ..xp import postxp,postxp_fusion,postxp_replace
    revision=[sha(Path(module.__file__)) for module in (postxp,postxp_fusion,postxp_replace)]
    with TemporaryDirectory(prefix=".urp-regional-",dir=native.results_directory) as work:
        for name,options in [*overrides.items(),(FULL_SOURCE,settings)]:
            check_cancel(cancel)
            row={"photo_digest":photo.digest,"photo_name":photo.name,"region":name,
                 "native_result":raw.id,"role":"target" if is_target else "support"}
            try:
                size=options.resolution
                if size not in rasters:
                    front,behind=layers(vertices,faces,size,cancel)
                    fg=source_mask(raw,size,front)
                    ownership=region_map(np.where(fg,0.,np.nan),parts)
                    rasters[size]=(front,behind,fg,ownership)
                front,behind,fg,ownership=rasters[size]
                domain=fg&(ownership==NAMES.index(name)) if name in overrides else fg&~np.isin(
                    ownership,[NAMES.index(key) for key in overrides])
                if not domain.any():
                    raise ValueError("No observed photographic domain.")
                source_name=options.sources[0]
                if source_name not in predictions:
                    predictions[source_name]=normals_for(raw,photo,source_name,native,cache,Path(work),cancel,progress)
                vectors,normal_info=predictions[source_name]
                progress(f"URP independent surface · {photo.name} · {name} · {LABELS[source_name]}")
                opt=asdict(options);opt["regional"]={}
                opt.pop("surface_application_method",None)
                identity=["urp-original-postxp-chart-v1",revision,photo.digest,crop,
                          raw.metadata["artifacts"]["vertices.npy"]["sha256"],
                          raw.metadata["artifacts"]["faces.npy"]["sha256"],
                          sha256(vectors.tobytes()).hexdigest(),opt,
                          sha256(domain.tobytes()+front.tobytes()+behind.tobytes()).hexdigest()]
                def build():
                    stats={}
                    v,f,field,absolute=solve_chart(front,behind,domain,vectors,options,cancel,diagnostics=stats)
                    return dict(vertices=v,faces=f,field=field,absolute=absolute,
                                statistics=np.asarray(json.dumps(stats)))
                asset,data=cached(cache,"replacement-chart",identity,
                                  ("vertices","faces","field","absolute","statistics"),build,cancel)
                points,triangles=data["vertices"],data["faces"]
                detail=dict(**row,experimental_method="postXP",architecture="URP regional recovery",
                    source_photo=photo.name,source_photo_sha256=photo.digest,configuration=source_name,
                    depth_reference_weight=options.weights[0],depth_filter=options.depth_filter,
                    surface_resolution=size,native_depth_interval_connectivity=options.native_depth_interval_connectivity,
                    normal_prediction=normal_info,evidence_cache=asset.name,
                    chart_statistics=json.loads(data["statistics"].item()),
                    absolute_samples=int(data["absolute"].sum()),
                    relative_only_samples=int(np.isfinite(data["field"]).sum()-data["absolute"].sum()),
                    geometry_frame="target camera" if is_target else "source camera",
                    reference_result=raw.id,debug_artifact=True,outcome="partial")
                independent=publish(photo,INDEPENDENT,(points,triangles),detail,raw.id)
                row.update(status="available",independent_result=independent.id,regional_results={},
                           absolute_samples=detail["absolute_samples"],vertices=len(points),triangles=len(triangles),
                           configuration=source_name,surface_resolution=size)
                if name==FULL_SOURCE:
                    centers=project(points[triangles].mean(axis=1),size)
                    cols,rows=np.clip(np.rint(centers).astype(int),0,size-1).T
                    owners=ownership[rows,cols]
                    for k,region in enumerate(REGIONS):
                        check_cancel(cancel)
                        selected=triangles[owners==k]
                        if len(selected):
                            excerpt=publish(photo,"Individual anatomical region",compact(points,selected),
                                {**detail,"region":region,"chart_artifact":independent.id},independent.id)
                            row["regional_results"][region]=excerpt.id
                if support is not None:
                    aligned=support.inverse(points)
                    registered=publish(photo,REGISTERED,(aligned,triangles),
                        {**detail,"geometry_frame":"target camera","registration":support.metadata,
                         "chart_artifact":independent.id},independent.id)
                    row["registered_result"]=registered.id
                results.append(Chart(points,triangles,data["absolute"],detail,independent.id,support))
            except (OSError,ValueError,RuntimeError,TypeError,KeyError,IndexError,ArithmeticError,MemoryError) as error:
                check_cancel(cancel)
                row.update(status="unavailable",reason=str(error))
            reports.append(row)
    return results,reports


@dataclass
class Assembly:
    vertices: np.ndarray
    faces: np.ndarray
    vertex_native: np.ndarray
    face_native: np.ndarray
    face_source: np.ndarray
    face_kind: np.ndarray
    reports: list

    @property
    def changed(self):
        return any(r.get("inserted_faces",0)>0 for r in self.reports)


def assemble(vertices,faces,raw_vertices,raw_faces,target,charts,cancel,progress,debug=None):
    """Use the existing geometric cut and attachment routine exactly once.

    Do not deform inserted chart triangles after assembly. Existing chart
    triangles are never eligible for a subsequent cut. Support is restricted
    to visible and pose-compatible native domains not observed by target.
    """
    base=np.asarray(vertices,dtype=float)
    points=base
    triangles=np.asarray(faces)
    vertex_native=np.arange(len(points),dtype=np.int64)
    face_native=np.arange(len(triangles),dtype=np.int64)
    face_source=np.full(len(triangles),-1,np.int32)
    face_kind=np.zeros(len(triangles),np.uint8)
    reports=[]
    # Stable original target-side priority is independent of later edits.
    with np.errstate(invalid="ignore"):
        variation=pixel_depth_range(target.front)
        front_owner=np.zeros(len(raw_faces),bool)
        for start in range(0,len(raw_faces),65536):
            check_cancel(cancel)
            f=raw_faces[start:start+65536]
            _,(y,x),visible,in_frame=observe(raw_vertices[f],target.front,target.back,variation)
            observed=target.observed[y,x]
            if target.foreground is not None:
                observed=observed&target.foreground[y,x]
            front_owner[start:start+len(f)]=visible&observed
    for source_index,chart in enumerate(charts):
        check_cancel(cancel)
        detail=chart.details
        support=chart.support
        row={"source_index":source_index,"photo_digest":detail["photo_digest"],"region":detail["region"],
             "independent_result":chart.result,"role":detail["role"],"inserted_faces":0}
        try:
            if detail["role"]=="support" and support is None:
                raise ValueError("Independent source surface retained; no reliable registration.")
            size=len(chart.absolute)
            camera=points if support is None else support.transform(points)
            front,behind=layers(camera,triangles,size,cancel)
            eligible=face_native>=0
            xy=np.clip(np.rint(project(chart.points,size)).astype(int),0,size-1)
            x,y=xy.T
            use=chart.absolute[y,x][chart.faces].all(1)
            if support is not None:
                ids=np.flatnonzero(eligible)
                eligible[ids]&=~front_owner[face_native[ids]]
                ids=np.flatnonzero(eligible)
                # Compare the source and target anatomical domains before
                # allowing chart insertion in a different pose or limb.
                for start in range(0,len(ids),32768):
                    check_cancel(cancel)
                    sel=ids[start:start+32768]
                    target_centers=points[triangles[sel]].mean(1)
                    source_centers=camera[triangles[sel]].mean(1)
                    a=domain_labels(target_centers,support.target_joints,cancel)
                    b=domain_labels(source_centers,support.source_joints,cancel)
                    eligible[sel]&=(a==b)&(support.region_confidence[a]>.1)
                if not eligible.any():
                    raise ValueError("No compatible native complementary domain.")
                # Limit inserted source triangles to pixels actually visible
                # on eligible target geometry, never to a hidden inferred sheet.
                f_eligible=rasterize(camera,triangles[eligible],size,cancel)
                with np.errstate(invalid="ignore"):
                    overlap=np.isfinite(f_eligible)&np.isfinite(front)&(
                        abs(f_eligible-front)<=pixel_depth_range(front)+4/size)
                use&=overlap[y,x][chart.faces].all(1)
            if not use.any():
                raise ValueError("No absolutely placed chart triangles on eligible geometry.")
            if debug:
                debug(chart,"Native geometry before trimming",points,triangles[eligible])
            patch=chart.points if support is None else support.inverse(chart.points)
            selected=chart.faces[use]
            if debug:
                debug(chart,"Clipped photographic surface",patch,selected)
            progress(f"URP cut and stitch · {detail['photo_name']} · {detail['region']}")
            def inspect(stage,v,f):
                if debug and len(f):
                    debug(chart,stage,v,f)
            replacement=clip_and_replace(points,triangles,camera,patch,chart.points,selected,
                eligible,front,np.where(np.isfinite(behind),behind,front),cancel,artifact=inspect)
            if replacement is None or not replacement.chart_faces:
                raise ValueError("Independent surface retained; no corresponding visible shell cut.")
            old_count=len(points)
            parents=replacement.owners
            kinds=face_kind[parents].copy()
            kinds[replacement.clipped&(face_native[parents]>=0)]=1
            added=replacement.chart_faces+replacement.transitions
            new_face_native=np.r_[face_native[parents],np.full(added,-1,np.int64)]
            new_face_source=np.r_[face_source[parents],np.full(replacement.chart_faces,source_index,np.int32),
                                 np.full(replacement.transitions,source_index,np.int32)]
            new_face_kind=np.r_[kinds,np.full(replacement.chart_faces,2,np.uint8),
                              np.full(replacement.transitions,3,np.uint8)]
            all_native=np.r_[vertex_native,np.full(len(replacement.vertices)-old_count,-1,np.int64)]
            used,reindex=np.unique(replacement.faces,return_inverse=True)
            points=replacement.vertices[used]
            triangles=reindex.reshape(replacement.faces.shape).astype(np.int32)
            vertex_native=all_native[used]
            face_native,face_source,face_kind=new_face_native,new_face_source,new_face_kind
            row.update(status="applied",inserted_faces=int(replacement.chart_faces),
                       transition_faces=int(replacement.transitions),removed_native_faces=int(replacement.removed.sum()),
                       unmatched_boundary_edges=int(replacement.unmatched))
            if debug:
                debug(chart,"Regional replacement result",points,triangles)
        except (OSError,ValueError,RuntimeError,TypeError,KeyError,IndexError,ArithmeticError,MemoryError) as error:
            check_cancel(cancel)
            row.update(status="not_applied",reason=str(error))
        reports.append(row)
    return Assembly(points,triangles,vertex_native,face_native,face_source,face_kind,reports)
