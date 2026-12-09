"""Experimental oriented-point implicit and hybrid surfaces.

This module is not a mandatory default URP stage. It compares alternatives
on the same evidence without re-running photo models. Marching cubes uses
the scikit-image dependency in the existing isolated XP interpreter.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import numpy as np
from scipy.spatial import cKDTree
from scipy import ndimage

from ..xp.backend import check_cancel
from .anatomy import vertex_normals
from .visibility import signed_distance


class OrientedField:
    def __init__(self,vertices,faces):
        v=np.asarray(vertices,dtype=float)
        f=np.asarray(faces)
        a,b,c=v[f].transpose(1,0,2)
        cross=np.cross(b-a,c-a)
        area=np.linalg.norm(cross,axis=1)
        good=area>0
        # Both samples retain actual surface orientation. No regional charts.
        self.points=np.vstack((v,(a[good]+b[good]+c[good])/3))
        self.normals=np.vstack((vertex_normals(v,f),cross[good]/area[good,None]))
        self.tree=cKDTree(self.points)
        self.k=min(8,len(self.points))

    def __call__(self,q):
        distance,ids=self.tree.query(q,k=self.k)
        if self.k==1:
            distance,ids=distance[:,None],ids[:,None]
        normals=self.normals[ids]
        offset=q[:,None,:]-self.points[ids]
        planes=np.einsum("ijk,ijk->ij",offset,normals)
        scale=np.maximum(distance[:,0],np.maximum(distance[:,-1]-distance[:,0],1e-10))
        weight=np.exp(-2*((distance-distance[:,0,None])/scale[:,None])**2)
        weight*=np.linalg.norm(normals,axis=2)>1e-8
        projected=np.divide((weight*planes).sum(1),weight.sum(1),
                            out=distance[:,0].copy(),where=weight.sum(1)>0)
        # Far field uses local orientation sign; near field uses tangent planes.
        # This is an approximate oriented-point field, not exact signed distance.
        return np.sign(projected)*np.minimum(distance[:,0],np.abs(projected)+.25*distance[:,0])


def extract_implicit(vertices,faces,grid,cancel,*,prior=None,prior_weight=.2,target=None,
                     progress=lambda _:None):
    from skimage.measure import marching_cubes
    if type(grid) is not int or grid<8 or not 0<=prior_weight<=1:
        raise ValueError("Invalid implicit grid or prior weight.")
    source=OrientedField(vertices,faces)
    other=OrientedField(*prior) if prior is not None else None
    all_points=vertices if prior is None else np.vstack((vertices,prior[0]))
    low,high=all_points.min(0),all_points.max(0)
    extent=float(np.ptp(all_points,axis=0).max())
    if not extent>0:
        raise ValueError("Degenerate implicit bounding domain.")
    h=extent/(grid-1)
    low=low-3*h
    high=high+3*h
    shape=tuple(np.ceil((high-low)/h).astype(int)+1)
    mask_distance=None
    if target is not None and target.foreground is not None and target.foreground.any() and (target.observed&~target.foreground).any():
        mask_distance=signed_distance(target.foreground)*(2/target.size)
    total=int(np.prod(shape))
    with TemporaryDirectory(prefix="urp-implicit-") as work:
        field=np.memmap(Path(work)/"field.f32",mode="w+",dtype=np.float32,shape=shape)
        try:
            flat=field.reshape(-1)
            for start in range(0,total,32768):
                check_cancel(cancel)
                ijk=np.column_stack(np.unravel_index(np.arange(start,min(start+32768,total)),shape))
                q=low+ijk*h
                sdf=source(q)
                if other is not None:
                    sdf=(1-prior_weight)*sdf+prior_weight*other(q)
                if mask_distance is not None:
                    xy=(q[:,:2]*[.5,-.5]+.5)*target.size-.5
                    j=np.rint(xy).astype(int)
                    valid=((j>=0)&(j<target.size)).all(1)
                    ids=np.flatnonzero(valid)
                    x,y=j[ids].T
                    known=target.observed[y,x]
                    outside=mask_distance[y,x]>0
                    select=ids[known&outside]
                    sdf[select]=np.maximum(sdf[select],mask_distance[j[select,1],j[select,0]])
                flat[start:start+len(q)]=sdf
                if start%(32768*32)==0:
                    progress(f"Implicit samples {min(start+len(q),total):,}/{total:,}")
            boundary=sum(int((plane<0).sum()) for plane in
                         (field[0],field[-1],field[:,0],field[:,-1],field[:,:,0],field[:,:,-1]))
            v,f,_,_=marching_cubes(field,level=0,spacing=(h,h,h),gradient_direction="ascent")
            v=v+low
            a,b,c=v[f].transpose(1,0,2)
            if np.einsum("ij,ij->i",a,np.cross(b,c)).sum()<0:
                f=f[:,::-1].copy()
        finally:
            field._mmap.close()
    return v,f,{"representation":"hybrid" if other is None else "anatomically guided implicit",
                "grid_shape":[int(x) for x in shape],"spacing":h,"samples":total,
                "negative_boundary_samples":boundary,"prior_weight":prior_weight if other is not None else 0,
                "field":"approximate oriented-point tangent field; sign unreliable in ambiguous concavities"}
