"""Visibility and target-frame observations without regional mesh generation."""
from dataclasses import dataclass
from pathlib import Path
import numpy as np
from PIL import Image
from scipy import ndimage

from ..xp.backend import check_cancel
from ..xp.highpoly_photo import project, rasterize
from ..xp.service import verified


@dataclass
class TargetEvidence:
    size: int
    probability: np.ndarray | None
    observed: np.ndarray
    foreground: np.ndarray | None
    front: np.ndarray
    back: np.ndarray
    normals: np.ndarray | None
    crop: tuple
    grid: int

    back_normals: np.ndarray | None = None

    def reproject(self,vertices,faces,cancel):
        from dataclasses import replace
        check_cancel(cancel)
        return replace(self,front=rasterize(vertices,faces,self.size,cancel),
                       back=-rasterize(vertices*[1,1,-1],faces,self.size,cancel))

    def summary(self):
        return {"raster_size": self.size, "observed_pixels": int(self.observed.sum()),
                "mask_available": self.foreground is not None,
                "projected_pixels": int(np.isfinite(self.front).sum()),
                "front_normal_available": self.normals is not None,
                "back_normal_available": self.back_normals is not None,
                "visibility_source": "native triangle z-buffer, positive Z toward camera",
                "normal_source": "PIFuHD front prediction; correlated with native initialization",
                "support_geometry_transfer": "separate registered view observations"}

    def persist(self, path):
        arrays = {"observed": self.observed, "front_depth": self.front,
                  "back_depth": self.back}
        if self.probability is not None:
            arrays["subject_probability"] = self.probability
            arrays["foreground"] = self.foreground
        if self.normals is not None:
            arrays["front_normals"]=self.normals
        if self.back_normals is not None:
            arrays["back_normals"]=self.back_normals
        np.savez_compressed(path, **arrays)


def build_target(raw, vertices, faces, grid, cancel):
    backend = raw.metadata["diagnostics"].get("backend", {})
    isolation = backend.get("subject_isolation", {})
    crop = isolation.get("crop_xyxy")
    if crop is None:
        raise ValueError("Native crop unavailable.")
    left, top, right, bottom = map(int, crop)
    side = right - left
    if side <= 0 or bottom - top != side:
        raise ValueError("Native crop is not square.")
    size = max(2, min(grid, side))
    wh = raw.metadata["diagnostics"].get("preprocessing", {}).get("oriented_wh")
    if wh is None:
        wh = isolation.get("source_wh")
    if wh is None:
        raise ValueError("Oriented source size unavailable.")
    x = left + (np.arange(size) + .5) * side / size
    y = top + (np.arange(size) + .5) * side / size
    observed = ((x >= 0) & (x < wh[0]))[None, :] & ((y >= 0) & (y < wh[1]))[:, None]
    probability = foreground = None
    if "subject-mask.png" in raw.metadata["artifacts"]:
        with Image.open(verified(raw, "subject-mask.png")) as source:
            if tuple(source.size) != tuple(wh):
                raise ValueError("Native mask and source coordinates disagree.")
            probability = np.asarray(source.convert("L").crop(tuple(crop)).resize(
                (size, size), Image.Resampling.BILINEAR), dtype=np.float32) / 255.
        foreground = (probability >= isolation.get("mask_threshold", .5)) & observed
    check_cancel(cancel)
    front = rasterize(vertices, faces, size, cancel)
    back = -rasterize(vertices * [1, 1, -1], faces, size, cancel)
    def load_normal(side):
        name=backend.get("native_normals",{}).get(side,{}).get("artifact")
        if not name or name not in raw.metadata["artifacts"]:
            return None
        array=np.load(verified(raw,name),allow_pickle=False)
        if array.ndim==4 and array.shape[:2]==(1,3):
            array=np.moveaxis(array[0],0,-1)
        if array.ndim==3 and array.shape[2]==3 and np.isfinite(array).all():
            return array
        return None
    return TargetEvidence(size,probability,observed,foreground,front,back,
                          load_normal("front"),tuple(crop),grid,load_normal("back"))


def sample(array, xy, *, order=1, cval=0):
    return ndimage.map_coordinates(array, [xy[:, 1], xy[:, 0]], order=order,
                                   mode="constant", cval=cval, prefilter=False)


def vertex_visibility(vertices, evidence):
    xy = project(vertices, evidence.size)
    # Pixel-edge convention: a vertex at crop edge is outside sampled centers.
    ij = np.rint(xy).astype(np.int64)
    inside = ((ij >= 0) & (ij < evidence.size)).all(1)
    clipped = np.clip(ij, 0, evidence.size - 1)
    x, y = clipped.T
    valid = inside & evidence.observed[y, x]
    front, back = evidence.front[y, x], evidence.back[y, x]
    tolerance = 2 * max(2 / evidence.grid, 2 / evidence.size)
    visible = valid & np.isfinite(front) & (np.abs(front - vertices[:, 2]) <= tolerance)
    posterior = valid & np.isfinite(back) & (np.abs(back - vertices[:, 2]) <= tolerance)
    return xy, valid, visible, posterior


def signed_distance(mask):
    field = ndimage.distance_transform_edt(~mask) - ndimage.distance_transform_edt(mask)
    return field - .5 * np.sign(field)


def silhouette_constraints(vertices, evidence):
    xy, valid, visible, posterior = vertex_visibility(vertices, evidence)
    delta = np.zeros((len(vertices), 2), dtype=float)
    weight = np.zeros(len(vertices), dtype=float)
    mask = evidence.foreground
    predicted = np.isfinite(evidence.front)
    if mask is None or not mask.any() or not (evidence.observed & ~mask).any() or not predicted.any():
        return delta, weight, {"status": "unavailable", "reason": "No informative foreground/background mask"}
    field = signed_distance(mask)
    gy, gx = np.gradient(field)
    distance = sample(field, xy)
    gradient = np.column_stack((sample(gx, xy), sample(gy, xy)))
    length = np.linalg.norm(gradient, axis=1)
    good = valid & (visible | posterior) & (length > 1e-8)
    rim = np.abs(sample(signed_distance(predicted), xy))
    # Do not constrain cropped boundaries or match remote unrelated contours.
    # These are continuous weights, not a reconstruction acceptance gate.
    known_distance = sample(ndimage.distance_transform_edt(evidence.observed), xy)
    rim_band=max(1.,evidence.size*.003)
    weight[good] = np.exp(-.5 * (rim[good] / rim_band)**2) * np.minimum(1., known_distance[good] / max(1.,evidence.size*.003))
    weight /= 1 + (distance / max(2., evidence.size * .04))**2
    delta[good] = (-distance[good, None] * gradient[good] / length[good, None]) * [2/evidence.size, -2/evidence.size]
    union = (predicted | mask) & evidence.observed
    intersection = predicted & mask & evidence.observed
    return delta, weight, {"status": "available", "silhouette_iou": float(intersection.sum()/max(1,union.sum())),
                           "constrained_vertices": int(np.count_nonzero(weight > 1e-8)),
                           "mean_abs_contour_residual_px": float(np.average(abs(distance), weights=weight)) if weight.sum() else None}


def normal_observations(vertices, evidence):
    xy, valid, visible, _ = vertex_visibility(vertices, evidence)
    vectors = np.zeros((len(vertices), 3), dtype=float)
    weight = np.zeros(len(vertices), dtype=float)
    if evidence.normals is None or evidence.foreground is None:
        return vectors, weight
    height, width = evidence.normals.shape[:2]
    xy_model = (xy + .5) * [width/evidence.size, height/evidence.size] - .5
    vectors[:] = np.column_stack([sample(evidence.normals[:, :, i], xy_model) for i in range(3)])
    norm = np.linalg.norm(vectors, axis=1)
    good = valid & visible & (norm > 1e-5) & (sample(evidence.foreground.astype(np.float32), xy) > .9)
    vectors[good] /= norm[good, None]
    vectors[~good] = 0
    weight[good] = 1.
    return vectors, weight


def calibrated_normals(vertices,faces,evidence,cancel,*,calibration=None):
    """Choose rear raster/channel convention by held-out orientation agreement.

    Source predicts a rear image aligned to the input; training-camera
    convention is not established by the public inference implementation.
    Test horizontal raster reflection and sign conventions against native
    outward normals, using only clearly facing, interior samples.
    Compatibility is not independent photographic validation.
    """
    from .anatomy import vertex_normals
    vn=vertex_normals(vertices,faces)
    xy,valid,front,back=vertex_visibility(vertices,evidence)
    n=len(vertices)
    vectors=np.zeros((n,3))
    weight=np.zeros(n)
    side_ids=np.zeros(n,np.int8)
    records={}
    if evidence.foreground is None:
        return vectors,weight,side_ids,{"status":"mask unavailable"}
    interior=sample(evidence.foreground.astype(np.float32),xy)>.9
    for side,array,visible,sign,prior_weight,side_id in (
            ("front",evidence.normals,front,1,1.,1),
            ("back",evidence.back_normals,back,-1,.25,2)):
        check_cancel(cancel)
        if array is None:
            records[side]={"status":"unavailable"}
            continue
        h,w=array.shape[:2]
        def prediction(indices,flip,axes):
            q=(xy[indices]+.5)*[w/evidence.size,h/evidence.size]-.5
            if flip:
                q[:,0]=w-1-q[:,0]
            m=np.column_stack([sample(array[:,:,i],q) for i in range(3)])*axes
            length=np.linalg.norm(m,axis=1)
            return m/np.maximum(length[:,None],1e-12),length>1e-5
        if calibration is not None:
            # One immutable coordinate decision per run; changing the mesh
            # must not silently change the camera convention.
            record=dict(calibration.get(side,{"status":"unavailable"}))
            record["calibration_reused"]=True
            records[side]=record
            if record["status"]!="compatible":
                continue
            flip,axes=record["raster_horizontal_flip"],record["channel_signs"]
        else:
            ids=np.flatnonzero(valid&visible&interior&(vn[:,2]*sign>.45))
            if len(ids)<32:
                records[side]={"status":"insufficient_facing_samples","count":len(ids)}
                continue
            # Deduplicate projected pixels, then split spatial tiles.
            pixel=np.clip(np.rint(xy[ids]).astype(int),0,evidence.size-1)
            _,first=np.unique(pixel[:,1]*evidence.size+pixel[:,0],return_index=True)
            ids=ids[first]
            ids=ids[::max(1,len(ids)//24000)]
            tiles=np.floor(xy[ids]/max(1,evidence.size/16)).astype(int)
            split=(tiles[:,0]+tiles[:,1])%2==0
            train,test=ids[split],ids[~split]
            if min(len(train),len(test))<16:
                train,test=ids[::2],ids[1::2]
            if min(len(train),len(test))<8:
                records[side]={"status":"insufficient_distinct_pixels","count":len(ids)}
                continue
            choices=[]
            for flip in (False,True):
                for sx in (-1,1):
                    for sy in (-1,1):
                        for sz in (-1,1):
                            axes=(sx,sy,sz)
                            m,good=prediction(train,flip,axes)
                            score=float(np.sum(np.einsum("ij,ij->i",m,vn[train])*good)/len(train))
                            choices.append((score,flip,axes))
            choices.sort(key=lambda c:(c[0],not c[1],sum(x==1 for x in c[2])),reverse=True)
            score,flip,axes=choices[0]
            m,good=prediction(test,flip,axes)
            held=float(np.sum(np.einsum("ij,ij->i",m,vn[test])*good)/len(test))
            # Equivalent hypotheses (e.g. constant normal field reflected
            # horizontally) are not a material coordinate ambiguity.
            distinct=[]
            for other,of,oa in choices[1:]:
                om,og=prediction(test,of,oa)
                if float(np.mean(np.linalg.norm(m-om,axis=1)))>.08 or not np.array_equal(good,og):
                    distinct.append(other)
            margin=score-max(distinct) if distinct else 1.
            record={"status":"compatible" if held>.35 and margin>.005 else "ambiguous",
                    "fit_cosine":score,"heldout_cosine":held,"margin":margin,"fit_samples":len(train),
                    "heldout_samples":len(test),"raster_horizontal_flip":bool(flip),"channel_signs":list(axes),
                    "candidates":[{"cosine":float(s),"flip":bool(f),"signs":list(a)} for s,f,a in choices],
                    "source":"native compatibility, not measured backside"}
            records[side]=record
            if record["status"]!="compatible":
                continue
        select=np.flatnonzero(valid&visible&interior&(vn[:,2]*sign>.08))
        for start in range(0,len(select),65536):
            check_cancel(cancel)
            sel=select[start:start+65536]
            m,good=prediction(sel,flip,axes)
            # Do not impose opposite vectors or compare front/back across an
            # occlusion boundary. Back predictions remain low-confidence.
            dot=np.einsum("ij,ij->i",m,vn[sel])
            confidence=prior_weight*(.25+.75*np.clip(dot,0,1))*good*(m[:,2]*sign>0)
            take=confidence>weight[sel]
            chosen=sel[take]
            vectors[chosen]=m[take]
            weight[chosen]=confidence[take]
            side_ids[chosen]=side_id
        record["supported_vertices"]=int((side_ids==side_id).sum())
    return vectors,weight,side_ids,records
