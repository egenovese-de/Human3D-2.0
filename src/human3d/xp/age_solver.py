"""Exact AGE residual operator, block multilevel PCG and convergence telemetry.

The hierarchy is a preconditioner only: no reduction of the reconstructed
mesh, no change to the fine-level objective, no new dependencies.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from time import perf_counter
import math

import numpy as np
from scipy import sparse
from scipy.linalg import cho_factor, cho_solve

from .backend import check_cancel
from .highpoly_settings import available_ram, logical_cpus

RTOL = 1e-5
REVISION = "block-galerkin-pcg-v1"
I3 = np.eye(3)


@dataclass(frozen=True)
class SolverProgress:
    iteration: int
    relative_residual: float
    tolerance: float
    convergence: float
    elapsed: float
    seconds_per_iteration: float | None
    eta: float | None
    backend: str

    def __str__(self):
        eta = "unavailable" if self.eta is None else f"{self.eta:.0f} s (estimate)"
        speed = "—" if self.seconds_per_iteration is None else f"{self.seconds_per_iteration:.3f} s/iteration"
        return (f"AGE residual · iteration {self.iteration:,} · {self.convergence:.1f}% numerical convergence · "
                f"relative residual {self.relative_residual:.3e} / {self.tolerance:.1e} · "
                f"{self.elapsed:.1f} s · {speed} · ETA {eta}")


def convergence_fraction(initial, current, tolerance=RTOL):
    if current <= tolerance:
        return 100.
    if initial <= tolerance or not np.isfinite(current):
        return 0.
    return float(np.clip(100*math.log(initial/current)/math.log(initial/tolerance),0,100))


class Telemetry:
    def __init__(self, progress, backend, initial, tolerance=RTOL):
        self.progress, self.backend = progress, backend
        self.initial, self.tolerance = initial, tolerance
        self.started = perf_counter()
        self.last = -math.inf
        self.samples = []
        self.last_event = None

    def due(self):
        return perf_counter()-self.started-self.last >= 1.

    def emit(self, iteration, relative, *, final=False):
        now=perf_counter()-self.started
        self.last=now
        self.samples.append((now, relative))
        self.samples=self.samples[-8:]
        recent=self.samples
        eta=None
        if not final and len(recent)>=3 and relative>self.tolerance:
            first,old=recent[0]
            if old>relative>0 and now>first:
                rate=math.log(old/relative)/(now-first)
                if rate>0 and np.isfinite(rate):
                    estimate=math.log(relative/self.tolerance)/rate
                    if np.isfinite(estimate):
                        eta=estimate
        event=SolverProgress(iteration,float(relative),self.tolerance,
                             convergence_fraction(self.initial,relative,self.tolerance),now,
                             now/iteration if iteration else None,eta,self.backend)
        self.last_event=event
        self.progress(event)


def norm(x):
    return float(np.sqrt(np.einsum("i,i->",x,x)))


def pcg(operator, precondition, rhs, cancel, progress=lambda _:None, *, backend=REVISION, rtol=RTOL):
    """PCG with a verified true residual; no production time/geometry cap.

    The iteration budget matches scipy.cg's default 10 * system size.
    A residual replacement/restart is used only if recursive and true
    convergence disagree. Periodic telemetry uses the actual residual,
    not an estimated iteration fraction.
    """
    b=np.asarray(rhs,dtype=np.float64).ravel()
    x=np.zeros_like(b)
    size=norm(b)
    telemetry=Telemetry(progress,backend,1. if size else 0.,rtol)
    telemetry.emit(0,1. if size else 0.)
    check_cancel(cancel)
    if size==0:
        telemetry.emit(0,0.,final=True)
        return x,dict(solver_status=0,iterations=0,residual_l2=0.,relative_residual=0.,
                      solver_seconds=telemetry.last_event.elapsed,solver_backend=backend,
                      solver_tolerance=rtol,convergence_percent=100.)
    r=b.copy()
    p=None
    previous=0.
    status=10*len(b)
    for iteration in range(1,status+1):
        check_cancel(cancel)
        z=precondition(r)
        rz=float(np.einsum("i,i->",r,z))
        if not np.isfinite(rz) or rz<=0:
            status=-1
            iteration-=1
            break
        if p is None:
            p=z
        else:
            p*=rz/previous
            p+=z
        q=operator(p)
        curvature=float(np.einsum("i,i->",p,q))
        if not np.isfinite(curvature) or curvature<=0:
            status=-1
            iteration-=1
            break
        alpha=rz/curvature
        x+=alpha*p
        r-=alpha*q
        relative=norm(r)/size
        previous=rz
        if relative<=rtol or telemetry.due():
            true=b-operator(x)
            actual=norm(true)/size
            if actual<=rtol:
                status=0
                break
            if telemetry.due():
                telemetry.emit(iteration,actual)
            if relative<=rtol:
                # Restore the actual residual and restart conjugacy.
                r=true
                p=None
    check_cancel(cancel)
    residual=norm(b-operator(x))
    relative=residual/size
    if relative<=rtol:
        status=0
    telemetry.emit(iteration,relative,final=True)
    return x,dict(solver_status=int(status),iterations=int(iteration),residual_l2=residual,
                  relative_residual=relative,solver_seconds=telemetry.last_event.elapsed,
                  solver_backend=backend,solver_tolerance=rtol,
                  convergence_percent=telemetry.last_event.convergence)


def block_matrix(node,edges,weights):
    """A = blockdiag(node) + graph Laplacian with symmetric PSD edge blocks."""
    n=len(node)
    i,j=edges.T
    diagonal=node.copy()
    np.add.at(diagonal,i,weights)
    np.add.at(diagonal,j,weights)
    # Construct one sorted BSR row per native vertex. No scalar CSR expansion.
    rows=np.r_[np.arange(n,dtype=np.int32),i,j]
    cols=np.r_[np.arange(n,dtype=np.int32),j,i]
    keys=rows.astype(np.int64)*n+cols
    order=np.argsort(keys,kind="stable")
    data=np.empty((len(order),3,3),float)
    for start in range(0,len(order),65536):
        stop=min(start+65536,len(order))
        index=order[start:stop]
        diagonal_index=index<n
        result=data[start:stop]
        result[diagonal_index]=diagonal[index[diagonal_index]]
        result[~diagonal_index]=-weights[(index[~diagonal_index]-n)%len(edges)] if len(edges) else 0.
    indptr=np.r_[0,np.cumsum(np.bincount(rows,minlength=n))].astype(np.int32)
    matrix=sparse.bsr_matrix((data,cols[order],indptr),shape=(3*n,3*n))
    inverse=np.empty_like(diagonal)
    for start in range(0,n,65536):
        inverse[start:start+65536]=np.linalg.inv(diagonal[start:start+65536])
    return matrix,inverse


def aggregate(n,edges,weights,cancel):
    """Deterministic heavy-edge matching, allowing unmatched singleton nodes."""
    if not len(edges):
        return np.arange(n,dtype=np.int32),n
    i,j=edges.T
    strength=np.trace(weights,axis1=1,axis2=2)
    # A globally consistent randomized ranking breaks equal-weight ties
    # without creating long row-order chains on regularly sampled meshes.
    # Fixed seed: repeatable numerical hierarchy, not stochastic geometry.
    priority=np.random.default_rng(0).permutation(len(edges))
    root=np.arange(n,dtype=np.int32)
    free=np.ones(n,bool)
    for _ in range(4):
        check_cancel(cancel)
        active=np.flatnonzero(free[i]&free[j]&(strength>0))
        if not len(active):
            break
        a,b=i[active],j[active]
        best=np.zeros(n)
        np.maximum.at(best,a,strength[active])
        np.maximum.at(best,b,strength[active])
        choice=np.full(n,len(edges),np.int64)
        selected=strength[active]==best[a]
        np.minimum.at(choice,a[selected],priority[active[selected]])
        selected=strength[active]==best[b]
        np.minimum.at(choice,b[selected],priority[active[selected]])
        rank=priority[active]
        match=active[(choice[a]==rank)&(choice[b]==rank)]
        if not len(match):
            break
        root[j[match]]=i[match]
        free[i[match]]=free[j[match]]=False
    unique,labels=np.unique(root,return_inverse=True)
    return labels.astype(np.int32),len(unique)


def coarsen(node,edges,weights,group,count,cancel):
    coarse=np.zeros((count,3,3))
    np.add.at(coarse,group,node)
    a,b=group[edges[:,0]],group[edges[:,1]]
    valid=a!=b
    keys=np.minimum(a[valid],b[valid]).astype(np.int64)*count+np.maximum(a[valid],b[valid])
    order=np.argsort(keys,kind="stable")
    keys=keys[order]
    unique,start=np.unique(keys,return_index=True)
    selected=np.flatnonzero(valid)[order]
    values=np.empty((len(unique),3,3),float)
    for k in range(3):
        for l in range(3):
            check_cancel(cancel)
            values[:,k,l]=np.add.reduceat(weights[selected,k,l],start) if len(start) else np.empty(0)
    return coarse,np.column_stack((unique//count,unique%count)).astype(np.int32),values


class Level:
    def __init__(self,node,edges,weights,workers,cancel,progress,depth=0):
        check_cancel(cancel)
        self.count=len(node)
        self.matrix,self.inverse=block_matrix(node,edges,weights)
        self.group=self.child=self.factor=None
        self.parts=[]
        # BSR row partitions share immutable matrix blocks. Matvec kernels
        # run in compiled SciPy code, not Python per-vertex loops.
        partitions=min(workers,max(1,self.count//32768))
        if partitions>1:
            bounds=np.linspace(0,self.count,partitions+1,dtype=int)
            for a,b in zip(bounds[:-1],bounds[1:]):
                lo,hi=self.matrix.indptr[[a,b]]
                self.parts.append((a,b,sparse.bsr_matrix(
                    (self.matrix.data[lo:hi],self.matrix.indices[lo:hi],
                     self.matrix.indptr[a:b+1]-lo),shape=(3*(b-a),3*self.count))))
        progress(f"AGE: preparing residual preconditioner · level {depth+1} · {self.count:,} vertices")
        if self.count<=128:
            self.factor=cho_factor(self.matrix.toarray(),lower=True,check_finite=False)
            return
        group,count=aggregate(self.count,edges,weights,cancel)
        if count>=.9*self.count:
            # No useful aggregation: block Jacobi is still SPD.
            return
        next_node,next_edges,next_weights=coarsen(node,edges,weights,group,count,cancel)
        self.group=group
        self.child=Level(next_node,next_edges,next_weights,workers,cancel,progress,depth+1)

    def matvec(self,x,pool):
        if not self.parts or pool is None:
            return self.matrix@x
        futures=[pool.submit(part.dot,x) for _,_,part in self.parts]
        return np.concatenate([future.result() for future in futures])

    def smooth(self,r):
        return (np.einsum("ijk,ik->ij",self.inverse,r.reshape(-1,3))*(2/3)).ravel()

    def cycle(self,r,pool):
        if self.factor is not None:
            return cho_solve(self.factor,r,check_finite=False)
        x=self.smooth(r)
        if self.child is None:
            return x
        residual=(r-self.matvec(x,pool)).reshape(-1,3)
        coarse=np.column_stack([np.bincount(self.group,weights=residual[:,k],minlength=self.child.count)
                                for k in range(3)]).ravel()
        x+=self.child.cycle(coarse,pool).reshape(-1,3)[self.group].ravel()
        x+=self.smooth(r-self.matvec(x,pool))
        return x

    def sizes(self):
        return [self.count]+(self.child.sizes() if self.child else [])


def solve_blocks(node,edges,weights,rhs,cancel,progress=lambda _:None,*,threads=0,mode="auto"):
    """Build the same fine operator and solve it with a symmetric V-cycle."""
    started=perf_counter()
    n=len(node)
    workers=max(1,min(threads or logical_cpus(),logical_cpus(),max(1,n//32768)))
    # Small problems use exact block Jacobi, avoiding hierarchy overhead.
    # A user-requested fixture mode can force either preconditioner.
    multilevel=mode=="multilevel" or (mode=="auto" and n>=2048)
    if multilevel:
        level=Level(node,edges,weights,workers,cancel,progress)
    else:
        matrix,inverse=block_matrix(node,edges,weights)
        level=None
    setup=perf_counter()-started
    backend=REVISION if multilevel else "block-jacobi-pcg"
    with ThreadPoolExecutor(max_workers=workers) as pool:
        if level is not None:
            operator=lambda x:level.matvec(x,pool)
            precondition=lambda x:level.cycle(x,pool)
        else:
            operator=matrix.dot
            precondition=lambda x:np.einsum("ijk,ik->ij",inverse,x.reshape(-1,3)).ravel()
        solution,stats=pcg(operator,precondition,rhs,cancel,progress,backend=backend)
    stats.update(solver_setup_seconds=setup,solver_threads=workers if multilevel else 1,
                 solver_parallel_partitions=len(level.parts) if level and level.parts else 1,
                 solver_levels=level.sizes() if level else [n])
    return solution,stats


def sufficient_memory(n,m):
    """Conservative setup estimate, not a reconstruction or allocation cap.

    If the optional block hierarchy does not fit currently available RAM,
    retain the exact matrix-free operator and use instrumented diagonal PCG.
    """
    ram=available_ram()
    estimate=1400*n+650*m
    return ram is None or ram>=estimate+512*1024**2
