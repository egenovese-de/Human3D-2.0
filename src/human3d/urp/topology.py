"""Conservative topology completion: remove structurally degenerate faces and
split disconnected vertex fans. No smoothing, arbitrary component deletion,
hole filling, or automatic reduction of valid geometric detail.
"""
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from ..xp.backend import check_cancel


def disconnected_fans(vertices,faces,cancel):
    if not len(faces):
        return vertices,faces,np.arange(len(vertices),dtype=np.int64),0
    f=np.asarray(faces)
    corners=np.arange(f.size,dtype=np.int64).reshape(-1,3)
    a=np.concatenate([f[:,k] for k in (0,1,2)])
    b=np.concatenate([f[:,k] for k in (1,2,0)])
    ca=np.concatenate([corners[:,k] for k in (0,1,2)])
    cb=np.concatenate([corners[:,k] for k in (1,2,0)])
    low,high=np.minimum(a,b),np.maximum(a,b)
    cl,ch=np.where(a<=b,ca,cb),np.where(a<=b,cb,ca)
    order=np.lexsort((high,low))
    low,high,cl,ch=low[order],high[order],cl[order],ch[order]
    equal=(low[1:]==low[:-1])&(high[1:]==high[:-1])
    rows=np.r_[cl[:-1][equal],ch[:-1][equal]]
    cols=np.r_[cl[1:][equal],ch[1:][equal]]
    check_cancel(cancel)
    graph=coo_matrix((np.ones(len(rows),dtype=np.uint8),(rows,cols)),shape=(f.size,f.size)).tocsr()
    count,labels=connected_components(graph,directed=False)
    check_cancel(cancel)
    _,first=np.unique(labels,return_index=True)
    by_component=f.ravel()[first]
    _,first_component=np.unique(by_component,return_index=True)
    extra=np.ones(count,bool)
    extra[first_component]=False
    if not extra.any():
        return vertices,faces,np.arange(len(vertices),dtype=np.int64),0
    mapping=by_component.copy().astype(np.int64)
    mapping[extra]=np.arange(len(vertices),len(vertices)+extra.sum())
    source=np.r_[np.arange(len(vertices),dtype=np.int64),by_component[extra]]
    return vertices[source],mapping[labels].reshape(f.shape),source,int(extra.sum())


def complete(vertices,faces,cancel):
    points=np.asarray(vertices,dtype=float)
    f=np.asarray(faces)
    if f.ndim!=2 or f.shape[1]!=3 or not np.isfinite(points).all() or (f<0).any() or (f>=len(points)).any():
        raise ValueError("Invalid finite triangle representation.")
    check_cancel(cancel)
    a,b,c=f.T
    valid=(a!=b)&(a!=c)&(b!=c)
    # Exact zero-area triangles have no geometric surface contribution.
    for start in range(0,len(f),65536):
        check_cancel(cancel)
        block=f[start:start+65536]
        x,y,z=points[block].transpose(1,0,2)
        valid[start:start+len(block)] &= np.any(np.cross(y-x,z-x)!=0,axis=1)
    bad=int((~valid).sum())
    ids=np.flatnonzero(valid)
    _,unique=np.unique(np.sort(f[ids],axis=1),axis=0,return_index=True)
    kept=ids[np.sort(unique)]
    duplicates=len(ids)-len(kept)
    selected=f[kept]
    if not len(selected):
        # Preserve a finite representable native mesh even when every face
        # is diagnostically degenerate; do not suppress a result.
        return points,f,np.arange(len(points)),np.arange(len(f)),{"status":"partial","reason":"All faces degenerate; retained input",
                       "zero_area_or_repeated":bad,"duplicate_faces":duplicates}
    points,selected,source,split=disconnected_fans(points,selected,cancel)
    return points,selected,source,kept,{"status":"complete","zero_area_or_repeated_removed":bad,
        "duplicate_faces_removed":duplicates,"disconnected_vertex_fans_split":split,
        "unresolved":"No unsupported bridge deletion, hole filling or nonmanifold edge repair",
        "surface_detail":"No valid triangle decimation or smoothing"}
