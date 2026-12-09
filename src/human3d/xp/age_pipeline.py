"""Shared postXP evidence adapter and persistent AGE diagnostic stages."""
from dataclasses import asdict
from pathlib import Path
import numpy as np
from scipy import ndimage

from .age import REVISION, Observation, scaffold, solve, cage_mesh, FEATURE_NAMES, FEATURES, attachments
from .age_structural import reference_arrays, structural_mesh
from .age_profiles import (profile_arrays, atlas_reference_mesh, ATLAS_NOTE, SOURCE_REVISION,
                           STRUCTURAL_IDS,TISSUE_IDS)
from .age_atlas_data import ATLAS
from .backend import check_cancel
from .highpoly_mesh import BLOCK
from .highpoly_photo import project, rasterize
from .postxp_fusion import pixel_depth_range
from .postxp_replace import normal_domain
from .postxp_artifacts import FULL


def chart_observation(chart,camera,faces,candidate,front,foreground,normal_map,transform,cancel):
    """Sample actual placed chart triangles at native front-visible pixels.

    Depth constrains only the camera depth direction. A true foreground
    contour supplies separate lateral evidence at the native silhouette.
    Raster visibility and nearest contour association remain approximations.
    """
    points,_,triangles,field,absolute,details,_=chart
    size=len(field)
    xy=np.rint(project(points,size)).astype(int)
    placed=absolute[xy[:,1],xy[:,0]]
    use=placed[triangles].all(axis=1)
    if not use.any():
        return None
    depth=rasterize(points,triangles[use],size,cancel)
    eligible=np.zeros(len(camera),bool)
    for start in range(0,len(faces),BLOCK):
        check_cancel(cancel)
        selected=faces[start:start+BLOCK][candidate[start:start+BLOCK]]
        eligible[selected.ravel()]=True
    ids=np.flatnonzero(eligible)
    xy=project(camera[ids],size)
    pixels=np.rint(xy).astype(int)
    inside=((pixels>=0)&(pixels<size)).all(axis=1)
    ids,xy,pixels=ids[inside],xy[inside],pixels[inside]
    x,y=pixels.T
    native=front[y,x]
    observed=depth[y,x]
    variation=pixel_depth_range(front)[y,x]
    step=2/size
    with np.errstate(invalid="ignore"):
        error=np.abs(camera[ids,2]-native)
        tolerance=variation+step
        visible=np.isfinite(native)&np.isfinite(observed)&(error<=tolerance)
    ids,xy,pixels=ids[visible],xy[visible],pixels[visible]
    if not len(ids):
        return None
    x,y=pixels.T
    confidence=1/(1+(error[visible]/tolerance[visible])**2)
    delta=np.zeros((len(ids),3))
    delta[:,2]=depth[y,x]-camera[ids,2]
    lateral=np.zeros(len(ids))
    # Do not invent a silhouette at a cropped frame boundary or an entirely
    # foreground image. Regional chart boundaries are not body contours.
    if foreground.any() and (~foreground).any():
        native_mask=np.isfinite(front)
        native_boundary=native_mask&~ndimage.binary_erosion(native_mask,border_value=1)
        photo_boundary=foreground&~ndimage.binary_erosion(foreground,border_value=1)
        if photo_boundary.any():
            distance,nearest=ndimage.distance_transform_edt(~photo_boundary,return_indices=True)
            rim=native_boundary[y,x]
            if rim.any():
                target=nearest[:,y[rim],x[rim]][::-1].T
                shift=(target-xy[rim])*np.array([step,-step])
                delta[rim,:2]=shift
                # A distant contour association contributes softly; it is
                # never a region rejection or a fixed displacement cap.
                lateral[rim]=1/(1+distance[y[rim],x[rim]]*step)
    normals=np.zeros_like(delta)
    if normal_map is not None:
        resampled,valid=normal_domain(normal_map,size)
        normals=resampled[y,x].astype(float)
        normals[~valid[y,x]]=0
        length=np.linalg.norm(normals,axis=1)
        normals=np.divide(normals,length[:,None],out=np.zeros_like(normals),where=length[:,None]>0)
    axis=np.array([0.,0.,1.])
    if transform is not None:
        delta=delta@transform.rotation/transform.scale
        normals=normals@transform.rotation
        axis=axis@transform.rotation
    return Observation(ids.astype(np.int32),delta,normals,confidence,details["source_photo_sha256"],
                       details["region"],axis,lateral)


class AGEAttempt:
    """Collect all shared charts before fitting one connected native field."""
    def __init__(self,attempt,raw,vertices,faces,joints,labels,folder):
        self.attempt,self.raw=attempt,raw
        self.vertices,self.faces=vertices,faces
        self.folder=Path(folder)
        self.entries=[]
        self.joints=np.asarray(joints,float).copy()
        self.cancel=attempt.cancel
        attempt.progress("AGE: inferring pose-relative anatomical scaffold")
        self.structures,self.group,self.edges,self.lengths,self.graph=scaffold(
            vertices,faces,joints,labels,self.cancel)
        data=self.folder/"age-scaffold.npz"
        np.savez_compressed(data,names=np.array([s.name for s in self.structures]),
                            origins=np.stack([s.origin for s in self.structures]),
                            axes=np.stack([s.axes for s in self.structures]),
                            scales=np.stack([s.scales for s in self.structures]),
                            endpoints=np.array([[s.start,s.end] for s in self.structures]),
                            fallback_frame=np.array([s.inferred for s in self.structures]),
                            mobility=np.array([s.mobility for s in self.structures]),
                            anatomical_group=self.group,attachments=np.asarray(attachments(self.structures),dtype=np.int32).reshape(-1,2),
                            feature_names=np.array(FEATURE_NAMES),landmarks=joints,
                            **profile_arrays(self.structures),**reference_arrays(self.structures))
        self.initial=attempt.publish("postXP AGE · Initial anatomical scaffold",cage_mesh(self.structures),
                                     self.metadata(visualization_only=True),raw.id,[data],
                                     processing_stage="AGE initial anatomical scaffold")
        attempt.regional.append(self.initial.id)
        self.publish_atlas()

    def publish_atlas(self,coefficients=None):
        stage="Initial" if coefficients is None else "Adapted"
        for kind,part_kind in (("structural","bone"),("soft tissue","muscle")):
            check_cancel(self.cancel)
            reference=structural_mesh(self.structures,part_kind,coefficients,FEATURES)
            if reference is None:
                continue
            geometry,owners,parts=reference
            ids=[p.id for p in parts]
            path=self.folder/f"age-atlas-{kind.replace(' ','-')}-{stage.lower()}.npz"
            np.savez_compressed(path,face_fma_id=owners,source_ids=np.array(ids),
                                source_blob_sha=np.array([p.source_blob for p in parts]),
                                source_triangles=np.array([p.source_triangles for p in parts]),
                                source_revision=np.asarray(SOURCE_REVISION))
            artifact=self.attempt.publish(f"postXP AGE · {stage} {kind} atlas reference",geometry,
                                         self.metadata(visualization_only=True,reference_only=True,
                                                       atlas_reference_kind=kind,atlas_reference_stage=stage,
                                                       atlas_source_ids=ids),
                                         self.initial.id,[path],
                                         processing_stage=f"AGE {stage.lower()} {kind} atlas reference")
            self.attempt.regional.append(artifact.id)

    def metadata(self,**kwargs):
        return dict(experimental_method="postXP",architecture="AGE",region=FULL,
                    reference_result=self.raw.id,surface_application_revision=REVISION,
                    surface_resolution=self.attempt.settings.resolution,
                    geometry_frame="target camera",
                    anatomical_structures=[s.name for s in self.structures],
                    scaffold_note="Shared asymmetric subject-derived cross-sections. "+ATLAS_NOTE,
                    anatomical_atlas_revision=SOURCE_REVISION,
                    anatomical_atlas_parts=sum(len(s.reference_parts) for s in self.structures),
                    structural_reference_note="Inferred bone and muscle proxies posed by subject landmarks; not measured internal anatomy.",
                    anatomical_atlas_license="CC-BY-SA-2.1-JP",
                    anatomical_atlas_attribution="BodyParts3D, © The Database Center for Life Science",
                    **kwargs)

    def collect(self,chart,candidate,front,camera,foreground,normal_map,transform):
        self.attempt.progress("AGE: collecting directional photographic observations")
        entry=chart_observation(chart,camera,self.faces,candidate,front,foreground,normal_map,transform,self.cancel)
        details=chart[5]
        artifact=chart[6]
        if entry is None:
            self.attempt.warnings[artifact]="AGE: no native front-visible samples on an absolutely placed chart."
            return
        selected=np.zeros(len(self.vertices),bool)
        selected[entry.ids]=True
        face_ids=np.flatnonzero(selected[self.faces].any(axis=1))
        if not len(face_ids):
            return
        used,index=np.unique(self.faces[face_ids],return_inverse=True)
        local=np.array(self.vertices[used],dtype=float,copy=True)
        direct=selected[used]
        local[direct]+=entry.displacement[np.searchsorted(entry.ids,used[direct])]
        provenance=self.folder/f"age-observation-{len(self.entries)}.npz"
        np.savez_compressed(provenance,native_vertex_ids=entry.ids,native_face_ids=face_ids,
                            local_mesh_native_vertex_ids=used,displacement=entry.displacement,
                            normals=entry.normals,confidence=entry.confidence,camera_depth_axis=entry.direction,
                            lateral_weight=entry.lateral_weight,source_photo=np.asarray(entry.source),
                            source_region=np.asarray(entry.region))
        info={**details,"architecture":"AGE","reference_result":self.raw.id,
              "observation_vertices":len(entry.ids),"contour_vertices":int((entry.lateral_weight>0).sum()),
              "observation_frame":"target camera","note":"Minimum-norm directional observations, not final displacement."}
        result=self.attempt.publish(f"postXP AGE · {entry.region} · Directional observations",
                                    (local,index.reshape(-1,3)),info,artifact,[provenance],
                                    processing_stage="AGE directional observations")
        self.entries.append(entry)
        self.attempt.regional.append(result.id)
        self.attempt.group_info.append({**info,"source":entry.source,"surface_artifact":artifact,
                                        "observation_artifact":result.id})
        side="target" if entry.source==self.attempt.target.digest else "support"
        self.attempt.reference_use[side]+=len(face_ids)

    def finish(self,*,normal_term=True,relations=True):
        attempt=self.attempt
        field_result=None
        def persist_field(points,coefficients,influence):
            nonlocal field_result
            field=self.folder/"age-volumetric-field.npz"
            np.savez_compressed(field,coefficients=coefficients,influence_data=influence.data,
                                influence_indices=influence.indices,influence_indptr=influence.indptr,
                                influence_shape=np.array(influence.shape),anatomical_group=self.group,
                                feature_names=np.array(FEATURE_NAMES),displacement=points-self.vertices)
            field_result=attempt.publish("postXP AGE · Volumetric field surface",(points,self.faces),
                                         self.metadata(native_connectivity_preserved=True,
                                                       normal_term=normal_term,relational_guidance=relations),
                                         self.initial.id,[field],processing_stage="AGE volumetric field surface")
            attempt.regional.append(field_result.id)
            # Structural reference axes use only translation/longitudinal terms;
            # soft-tissue sectors deform the separate inferred volume cage.
            starts=[];ends=[]
            for i,s in enumerate(self.structures):
                c=coefficients[i*FEATURES:(i+1)*FEATURES]
                starts.append(s.start+s.basis(s.start[None])[0,:2]@c[:2])
                ends.append(s.end+s.basis(s.end[None])[0,:2]@c[:2])
            geometry=cage_mesh(self.structures,coefficients)
            path=self.folder/"age-adapted-scaffold.npz"
            np.savez_compressed(path,names=np.array([s.name for s in self.structures]),
                                adapted_axis_endpoints=np.stack((starts,ends),axis=1),
                                initial_axis_endpoints=np.array([[s.start,s.end] for s in self.structures]),
                                coefficients=coefficients,feature_names=np.array(FEATURE_NAMES))
            cage=attempt.publish("postXP AGE · Adapted anatomical scaffold",geometry,
                                 self.metadata(visualization_only=True,normal_term=normal_term,relational_guidance=relations),
                                 self.initial.id,[path],processing_stage="AGE adapted anatomical scaffold")
            attempt.regional.append(cage.id)
            self.publish_atlas(coefficients)
        points,arrays,stats=solve(self.vertices,self.faces,self.structures,self.group,self.edges,self.lengths,
                                   self.graph,self.entries,self.cancel,attempt.progress,normal_term=normal_term,
                                   relations=relations,on_field=persist_field,
                                   threads=attempt.highpoly.settings.threads)
        if not self.entries:
            attempt.warnings["AGE evidence"]="No placed photographic observations; computed field is initialization only."
        if not any(s.name in ("thorax","abdomen","pelvis") for s in self.structures):
            attempt.warnings["AGE scaffold"]="Torso anatomical landmarks unavailable; only supported frames and unassigned fallback used."
        if stats["solver_status"]!=0:
            attempt.warnings["AGE solver"]=f"Residual solver returned status {stats['solver_status']}; finite computed geometry retained."
        # Face owner is representative; vertex-level precision and weights are authoritative.
        owner=arrays["vertex_source"]
        arrays["final_face_source"]=owner[self.faces].max(axis=1)
        arrays["native_anatomical_face"]=self.group[self.faces[:,0]]
        arrays["final_native_face"]=np.arange(len(self.faces),dtype=np.int32)
        arrays["vertex_kind_labels"]=np.array(["initialization","photographically influenced","anatomically inferred"])
        provenance=self.folder/"postxp-face-provenance.npz"
        np.savez_compressed(provenance,**arrays)
        return attempt.publish("Experimental postXP · AGE" + (" (partial)" if attempt.warnings else ""),
                               (points,self.faces),self.metadata(native_connectivity_preserved=True,
                                   target_frame=attempt.target.digest,
                                   regional_results=attempt.regional,replacement_counts=attempt.reference_use,
                                   replacement_sources=attempt.group_info,warnings=attempt.warnings,
                                   postxp_settings=asdict(attempt.settings),
                                   supporting_photos=[p.digest for p in attempt.service.supporting],
                                   age_statistics=stats,outcome="partial" if attempt.warnings else "complete"),
                               field_result.id if field_result is not None else self.raw.id,[provenance],
                               processing_stage="Final SuperMesh")
