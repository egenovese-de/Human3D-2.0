"""Numerical equivalence and convergence reporting for AGE residual solver."""
from threading import Event
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import cg, LinearOperator

from human3d.xp.age_solver import (RTOL, I3, SolverProgress, convergence_fraction,
                                   pcg, block_matrix, aggregate, coarsen, Level, solve_blocks)
from human3d.xp.age import solve
from test_age import torso_fixture
from human3d.xp.age import scaffold


def grid(rows,cols):
    n=rows*cols
    ids=np.arange(n,dtype=np.int32).reshape(rows,cols)
    edges=np.column_stack((np.r_[ids[:,:-1].ravel(),ids[:-1,:].ravel(),ids[:-1,:-1].ravel()],
                           np.r_[ids[:,1:].ravel(),ids[1:,:].ravel(),ids[1:,1:].ravel()]))
    order=np.argsort(edges[:,0].astype(np.int64)*n+edges[:,1])
    edges=edges[order]
    x,y=np.meshgrid(np.linspace(0,1,cols),np.linspace(0,1,rows))
    points=np.column_stack((x.ravel(),y.ravel(),.05*np.sin(3*x.ravel())))
    return points,edges


def system(rows,cols):
    points,edges=grid(rows,cols)
    n=len(points)
    i,j=edges.T
    # Stiff local pairs simulate uneven sampling. Fully anisotropic
    # photographic precision and normal coupling are retained.
    strong=(i%11==0)|(j%11==0)
    weights=(np.where(strong,200.,2.))[:,None,None]*I3
    normal=np.array([.3,.4,np.sqrt(.75)])
    weights+=2*np.outer(normal,normal)
    node=np.broadcast_to(.08*I3,(n,3,3)).copy()
    observed=points[:,1]>.6
    node[observed]+=8*np.outer(normal,normal)
    rhs=np.column_stack((.03*np.sin(5*points[:,0]), .02*np.cos(4*points[:,1]), .01+points[:,0]*.05)).ravel()
    return points,edges,node,weights,rhs


class AgeSolverTests(unittest.TestCase):
    def test_exact_operator_and_galerkin(self):
        points,edges,node,weights,rhs=system(8,9)
        n=len(points)
        matrix,inverse=block_matrix(node,edges,weights)
        x=np.random.default_rng(42).normal(size=(n,3))
        y=np.einsum("ijk,ik->ij",node,x)
        i,j=edges.T
        flux=np.einsum("ijk,ik->ij",weights,x[i]-x[j])
        np.add.at(y,i,flux)
        np.add.at(y,j,-flux)
        np.testing.assert_allclose(matrix@x.ravel(),y.ravel(),rtol=1e-12,atol=1e-12)
        group,count=aggregate(n,edges,weights,Event())
        cn,ce,cw=coarsen(node,edges,weights,group,count,Event())
        coarse,_=block_matrix(cn,ce,cw)
        P=sparse.kron(sparse.coo_matrix((np.ones(n),(np.arange(n),group)),shape=(n,count)),I3,format="csr")
        np.testing.assert_allclose(coarse.toarray(),(P.T@matrix@P).toarray(),rtol=1e-12,atol=1e-12)

    def test_symmetric_positive_preconditioner(self):
        _,edges,node,weights,rhs=system(17,21)
        level=Level(node,edges,weights,1,Event(),lambda _:None)
        rng=np.random.default_rng(15)
        u,v=rng.normal(size=(2,len(rhs)))
        self.assertGreater(len(level.sizes()),1)
        mu,mv=level.cycle(u,None),level.cycle(v,None)
        self.assertGreater(np.dot(u,mu),0.)
        np.testing.assert_allclose(np.dot(u,mv),np.dot(v,mu),rtol=1e-10,atol=1e-10)

    def test_full_precision_and_telemetry(self):
        _,edges,node,weights,rhs=system(23,29)
        matrix,_=block_matrix(node,edges,weights)
        events=[]
        solution,stats=solve_blocks(node,edges,weights,rhs,Event(),events.append,threads=1,mode="multilevel")
        self.assertEqual(stats["solver_status"],0)
        self.assertLessEqual(np.linalg.norm(matrix@solution-rhs)/np.linalg.norm(rhs),RTOL)
        expected=sparse.linalg.spsolve(matrix.tocsr(),rhs)
        # Compare solutions on this known SPD fixture in addition to true residual.
        self.assertLess(np.linalg.norm(solution-expected)/np.linalg.norm(expected),1e-3)
        samples=[e for e in events if isinstance(e,SolverProgress)]
        self.assertEqual(samples[0].iteration,0)
        self.assertEqual(samples[0].convergence,0.)
        self.assertEqual(samples[-1].convergence,100.)
        self.assertEqual(samples[-1].iteration,stats["iterations"])
        self.assertLessEqual(samples[-1].relative_residual,RTOL)
        self.assertAlmostEqual(convergence_fraction(1.,1e-3),60.)
        self.assertEqual(convergence_fraction(1.,2.),0.)
        self.assertEqual(convergence_fraction(1.,0.),100.)
        zero,report=pcg(matrix.dot,lambda x:x,np.zeros_like(rhs),Event())
        np.testing.assert_array_equal(zero,0)
        self.assertEqual(report["iterations"],0)

    def test_cancellation(self):
        cancel=Event()
        _,edges,node,weights,rhs=system(10,11)
        matrix,_=block_matrix(node,edges,weights)
        def report(event):
            cancel.set()
        from human3d.xp.backend import Cancelled
        with self.assertRaises(Cancelled):
            pcg(matrix.dot,lambda x:x,rhs,cancel,report)

    def test_production_same_equations_and_low_memory(self):
        v,f,j,labels,entries=torso_fixture()
        cancel=Event()
        state=scaffold(v,f,j,labels,cancel)
        legacy,_,a=solve(v,f,*state,entries,cancel,solver_mode="legacy")
        with patch("human3d.xp.age.sufficient_memory",return_value=True):
            actual,_,b=solve(v,f,*state,entries,cancel,solver_mode="multilevel")
        with patch("human3d.xp.age.sufficient_memory",return_value=False):
            fallback,_,c=solve(v,f,*state,entries,cancel)
        self.assertEqual(a["solver_status"],0)
        self.assertEqual(b["solver_status"],0)
        self.assertEqual(c["solver_status"],0)
        self.assertLessEqual(b["relative_residual"],RTOL)
        self.assertLess(np.linalg.norm(actual-legacy)/np.linalg.norm(legacy-v),1e-3)
        np.testing.assert_array_equal(legacy,fallback)
        self.assertIn("available RAM",c["solver_fallback_reason"])

if __name__=="__main__":
    unittest.main()
