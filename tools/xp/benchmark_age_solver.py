"""Controlled AGE residual benchmark; not a reconstruction-quality experiment."""
import json
from pathlib import Path
import sys
from threading import Event,Thread
from time import perf_counter
import argparse

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import cg,LinearOperator

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tests"))
from test_age_solver import system
from human3d.xp.age_solver import solve_blocks,block_matrix,RTOL,SolverProgress
from human3d.process_resources import ProcessTreeSampler
from human3d.xp.highpoly_settings import logical_cpus

def measured(action):
    sampler=ProcessTreeSampler()
    stop=Event()
    def sample():
        while not stop.is_set():
            sampler.sample()
            stop.wait(.1)
    thread=Thread(target=sample,daemon=True)
    thread.start()
    start=perf_counter()
    try:
        result=action()
    finally:
        stop.set()
        thread.join()
    return result,perf_counter()-start,sampler.peak

def reference(node,edges,weights,rhs):
    # Recreate the original scalar sparse Laplacian + directional normal
    # operator, and use SciPy CG with scalar diagonal preconditioning.
    n=len(node)
    i,j=edges.T
    normal=np.array([.3,.4,np.sqrt(.75)])
    scalar=np.where((i%11==0)|(j%11==0),200.,2.)
    G=sparse.coo_matrix((np.tile(scalar,2),(np.r_[i,j],np.r_[j,i])),shape=(n,n)).tocsr()
    degree=np.asarray(G.sum(axis=1)).ravel()
    L=sparse.diags(degree)-G
    m=len(edges)
    D=sparse.coo_matrix((np.r_[-np.ones(m),np.ones(m)],(np.tile(np.arange(m),2),np.r_[i,j])),shape=(m,n)).tocsr()
    diag=degree[:,None]+np.diagonal(node,axis1=1,axis2=2)
    for endpoint in (i,j):
        np.add.at(diag,endpoint,2*np.broadcast_to(normal**2,(m,3)))
    def mv(flat):
        x=flat.reshape(n,3)
        y=L@x+np.einsum("ijk,ik->ij",node,x)
        dot=(D@x)@normal
        y+=D.T@(2*dot[:,None]*normal)
        return y.ravel()
    A=LinearOperator((3*n,3*n),matvec=mv,dtype=float)
    M=LinearOperator(A.shape,matvec=lambda x:x/diag.ravel(),dtype=float)
    iterations=0
    def callback(_):
        nonlocal iterations
        iterations+=1
    x,status=cg(A,rhs,M=M,rtol=RTOL,atol=0.,callback=callback)
    return x,dict(iterations=iterations,solver_status=int(status),
                  relative_residual=float(np.linalg.norm(A@x-rhs)/np.linalg.norm(rhs)))

def run(rows,cols,compare,threads):
    points,edges,node,weights,rhs=system(rows,cols)
    out=dict(vertices=len(points),edges=len(edges),unknowns=len(rhs),logical_cpus=logical_cpus(),runs={})
    expected=None
    if compare:
        (expected,report),duration,peak=measured(lambda:reference(node,edges,weights,rhs))
        out["runs"]["original_scipy_cg"]={**report,"wall_seconds":duration,"sampled_peak_working_set_bytes":peak}
    for mode,workers in (("multilevel",1),("multilevel",threads)) if compare and threads!=1 else (("multilevel",threads),):
        def progress(e):
            if isinstance(e,SolverProgress) and e.iteration>0:
                print(str(e),flush=True)
        (solution,report),duration,peak=measured(lambda:solve_blocks(node,edges,weights,rhs,Event(),progress,threads=workers,mode=mode))
        key="multilevel_"+("auto" if not workers else str(workers))
        out["runs"][key]={**report,"wall_seconds":duration,"sampled_peak_working_set_bytes":peak}
        if expected is not None:
            out["runs"][key]["relative_solution_difference"]=float(np.linalg.norm(solution-expected)/np.linalg.norm(expected))
    return out

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--rows",type=int,default=200)
    p.add_argument("--cols",type=int,default=200)
    p.add_argument("--threads",type=int,default=0)
    p.add_argument("--compare",action="store_true")
    args=p.parse_args()
    print("AGE_SOLVER_BENCHMARK "+json.dumps(run(args.rows,args.cols,args.compare,args.threads)),flush=True)
