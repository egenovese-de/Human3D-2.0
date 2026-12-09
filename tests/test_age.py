"""AGE numerical fixtures. These are geometric, not anatomical quality tests."""
import unittest
from threading import Event

import numpy as np
from scipy.sparse.csgraph import connected_components

from human3d.xp.age import (Observation, scaffold, solve, influence_weights,
                             cage_mesh, observations, attachments, anatomical_edge_weights, design, fit_field)
from human3d.xp.postxp_views import REGIONS


def torso_fixture():
    """Connected asymmetric geometric envelope; no photo or anatomy ground truth."""
    y=np.linspace(-.65,.65,13)
    angle=np.arange(20)*2*np.pi/20
    points=[]
    for h in y:
        rx=.30-.045*np.exp(-(h/.22)**2)+.018*h
        rz=.20+.025*np.cos(h*4)
        points.extend(np.column_stack((rx*np.cos(angle),np.full(len(angle),h),
                                      rz*np.sin(angle)*(1+.12*np.cos(angle)))))
    faces=[]
    n=len(angle)
    for k in range(len(y)-1):
        for j in range(n):
            a=k*n+j;b=k*n+(j+1)%n
            faces.extend(((a,a+n,b+n),(a,b+n,b)))
    v=np.asarray(points,float);f=np.asarray(faces,np.int32)
    center=v[f].mean(axis=1)
    labels=np.where(center[:,1]>.22,REGIONS.index("chest"),
                    np.where(center[:,1]<-.28,REGIONS.index("pelvis/gluteal"),REGIONS.index("abdomen/waist")))
    joints=np.full((33,3),np.nan)
    joints[[11,12,23,24]]=[[.30,.65,0],[-.30,.65,0],[.27,-.65,0],[-.27,-.65,0]]
    ids=np.flatnonzero((v[:,2]>.07)&(v[:,1]>.20))
    delta=np.zeros((len(ids),3))
    delta[:,2]=.04+.08*(v[ids,0]+.30)/.60+.08*v[ids,2]
    normals=np.broadcast_to([.28,.16,1.],delta.shape).copy()
    normals/=np.linalg.norm(normals,axis=1)[:,None]
    entry=Observation(ids.astype(np.int32),delta,normals,np.ones(len(ids)),
                      "fixture","thorax",np.array([0.,0.,1.]),np.zeros(len(ids)))
    return v,f,joints,labels,[entry]


class AgeTests(unittest.TestCase):
    def setUp(self):
        self.v,self.f,self.j,self.labels,self.entries=torso_fixture()
        self.cancel=Event()
        self.scaffold=scaffold(self.v,self.f,self.j,self.labels,self.cancel)

    def run_field(self,**kwargs):
        return solve(self.v,self.f,*self.scaffold,self.entries,self.cancel,**kwargs)

    def test_scaffold_coordinate_roundtrip_and_pose(self):
        structures,group,edges,lengths,graph=self.scaffold
        self.assertEqual({s.name for s in structures},{"thorax","abdomen","pelvis"})
        self.assertEqual(len(attachments(structures)),2)
        for s in structures:
            np.testing.assert_allclose(s.world(s.coordinates(self.v)),self.v,atol=1e-12)
            np.testing.assert_allclose(s.axes@s.axes.T,np.eye(3),atol=1e-12)
            self.assertAlmostEqual(np.linalg.det(s.axes),1.)
        angle=.71
        R=np.array([[np.cos(angle),-np.sin(angle),0],[np.sin(angle),np.cos(angle),0],[0,0,1.]])
        offset=np.array([.12,-.3,.4])
        rotated=scaffold(self.v@R.T+offset,self.f,self.j@R.T+offset,self.labels,self.cancel)
        np.testing.assert_array_equal(group,rotated[1])
        for a,b in zip(structures,rotated[0]):
            np.testing.assert_allclose(a.coordinates(self.v),b.coordinates(self.v@R.T+offset),atol=1e-10)
        # Raised-arm landmarks change a limb frame with the pose, not with a global axis.
        pose=self.j.copy()
        pose[[13,15,17,19,21]]=[[.48,.85,0],[.55,1.1,0],[.56,1.2,0],[.56,1.22,0],[.54,1.2,0]]
        raised=scaffold(self.v,self.f,pose,self.labels,self.cancel)[0]
        arm=next(s for s in raised if s.name=="left upper arm")
        np.testing.assert_allclose(arm.axes[0],(pose[13]-pose[11])/np.linalg.norm(pose[13]-pose[11]))
        self.assertTrue(np.isfinite(cage_mesh(raised)[0]).all())

    def test_influence_partition_and_attachment_ablation(self):
        structures,group,edges,lengths,graph=self.scaffold
        w=influence_weights(*self.scaffold,self.cancel)
        unlinked=influence_weights(*self.scaffold,self.cancel,relations=False)
        np.testing.assert_allclose(np.asarray(w.sum(axis=1)).ravel(),1)
        self.assertGreater(w.nnz,unlinked.nnz)
        names=[s.name for s in structures]
        # There is no direct thorax-to-pelvis attachment.
        self.assertFalse((w[group==names.index("thorax"),names.index("pelvis")].toarray()>0).any())
        self.assertEqual(connected_components(graph,directed=False)[0],1)

    def test_constructive_three_dimensional_field_and_ablation(self):
        final,data,stats=self.run_field()
        no_normal,_,_=self.run_field(normal_term=False)
        no_relation,_,_=self.run_field(relations=False)
        np.testing.assert_allclose(final-self.v,data["applied_displacement"],atol=1e-12)
        np.testing.assert_allclose(data["volumetric_displacement"]+data["residual_displacement"],
                                   data["applied_displacement"],atol=1e-12)
        np.testing.assert_allclose(np.linalg.norm(data["anatomical_displacement_components"],axis=1),
                                   np.linalg.norm(data["applied_displacement"],axis=1),atol=1e-12)
        self.assertEqual(stats["solver_status"],0)
        self.assertGreater(stats["observed_vertices"],0)
        self.assertGreater(stats["inferred_changed_vertices"],0)
        self.assertGreater(np.linalg.norm(data["applied_displacement"][:,:2]),1e-8)
        self.assertGreater(np.linalg.norm(final-no_normal),1e-8)
        self.assertGreater(np.linalg.norm(final-no_relation),1e-8)
        hidden=data["observation_weight"]==0
        self.assertGreater(np.linalg.norm((final-self.v)[hidden]),1e-8)
        # Asymmetric evidence is not averaged by bilateral symmetry.
        left=self.v[self.entries[0].ids,0]>0
        applied=data["applied_displacement"][self.entries[0].ids,2]
        self.assertGreater(applied[left].mean(),applied[~left].mean())
        repeated,_,_=self.run_field()
        np.testing.assert_allclose(final,repeated,atol=1e-12)

    def test_elastic_field_resists_homogeneous_normal_collapse(self):
        structures,group,edges,lengths,graph=self.scaffold
        w=influence_weights(*self.scaffold,self.cancel)
        B=design(self.v,structures,w,self.cancel)
        mass,delta,normals,owner,precision,force=observations(len(self.v),self.entries)
        _,strain=anatomical_edge_weights(self.v,edges,lengths,structures,group,True)
        _,unregularized=fit_field(self.v,B,structures,mass,delta,normals,edges,precision,force,self.cancel)
        _,regularized=fit_field(self.v,B,structures,mass,delta,normals,edges,precision,force,self.cancel,strain=strain)
        i,j=edges.T
        def energy(d):
            return float(np.sum(strain*np.sum((d[j]-d[i])**2,axis=1)))
        self.assertLess(energy(regularized),energy(unregularized))
        final,data,stats=self.run_field()
        self.assertTrue(stats["elastic_total_displacement"])
        # The normal term remains constructive, not removed or conditionally suppressed.
        without,_,_=self.run_field(normal_term=False)
        self.assertGreater(np.linalg.norm(final-without),1e-8)

    def test_missing_pose_and_evidence_is_explicit(self):
        inferred=scaffold(self.v,self.f,np.full_like(self.j,np.nan),self.labels,self.cancel)
        self.assertEqual([s.name for s in inferred[0]],["unassigned"])
        final,data,stats=solve(self.v,self.f,*inferred,[],self.cancel)
        np.testing.assert_array_equal(final,self.v)
        self.assertEqual(stats["observed_vertices"],0)
        self.assertFalse(data["vertex_kind"].any())

    def test_directional_observations_do_not_impose_missing_lateral_zero(self):
        mass,delta,normals,owner,precision,force=observations(len(self.v),self.entries)
        ids=self.entries[0].ids
        np.testing.assert_allclose(precision[ids,2,2],1)
        np.testing.assert_array_equal(precision[ids,:2,:],0)
        np.testing.assert_allclose(delta[ids],self.entries[0].displacement)
        np.testing.assert_allclose(force[ids],delta[ids])


if __name__=="__main__":
    unittest.main()
