"""Actual BodyParts3D reference geometry, pose transfer and constructive use."""
from dataclasses import replace
from threading import Event
import unittest

import numpy as np

from test_age import torso_fixture
from human3d.xp.age import scaffold,solve,anatomical_edge_weights,Structure
from human3d.xp.age_profiles import fit_sections
from human3d.xp.age_structural import (source_parts, mapped_reference, support_scores, structural_mesh,
                                      reference_arrays,read_reference,LIMB_IDS,TORSO_IDS,SOURCE_ENDS)
from human3d.xp.age_solver import RTOL


class AgeStructuralTests(unittest.TestCase):
    def setUp(self):
        self.v,self.f,self.j,self.labels,self.entries=torso_fixture()
        self.cancel=Event()
        self.state=scaffold(self.v,self.f,self.j,self.labels,self.cancel)
        self.structures,self.group,self.edges,self.lengths,self.graph=self.state

    def test_all_reference_assets_and_actual_pose_mapping(self):
        parts=source_parts()
        self.assertEqual(len(parts),35)
        self.assertEqual(set(parts),set(sum((list(ids) for ids in TORSO_IDS.values()),[])+
                                       sum((list(ids) for ids in LIMB_IDS.values()),[])))
        self.assertTrue(all(len(p.source_blob)==40 and p.source_triangles>=len(p.faces) for p in parts.values()))
        mapped=[p for s in self.structures for p in s.reference_parts]
        self.assertEqual(len(mapped),23)
        for kind,count in (("bone",17),("muscle",6)):
            (v,f),owners,selected=structural_mesh(self.structures,kind)
            self.assertEqual(len(selected),count)
            self.assertEqual(set(owners),set(int(p.id) for p in selected))
            self.assertTrue(np.isfinite(v).all())
            self.assertLess(f.max(),len(v))
            self.assertLess(np.ptp(v,axis=0).max(),3*np.ptp(self.v,axis=0).max())

    def test_supported_limb_pose_transfer_and_missing_support(self):
        # A controlled pose-relative limb envelope; no inferred patient anatomy.
        begin=np.array([.5,.4,.1]);end=np.array([.8,-.1,.3])
        axis=(end-begin)/np.linalg.norm(end-begin)
        from human3d.xp.age import frame
        A=frame(axis,np.array([1.,0.,0.]),np.array([0.,0.,1.]))
        h=np.linalg.norm(end-begin)/2
        origin=(begin+end)/2
        theta=np.arange(24)*2*np.pi/24
        local=np.concatenate([np.column_stack((np.full(24,t),.09*np.cos(theta),.08*np.sin(theta)))
                              for t in np.linspace(-h,h,13)])
        profile=fit_sections(local,.005,self.cancel)
        s=Structure("left upper arm",origin,A,np.array([h,.09,.08]),begin,end,False,.75,profile,True)
        missing=replace(s,name="right upper arm",profile=None)
        result=mapped_reference([s,missing],self.j,self.cancel)
        self.assertEqual([p.id for p in result[0].reference_parts],["23131"])
        self.assertFalse(result[1].reference_parts)
        p=result[0].reference_parts[0]
        self.assertTrue(np.isfinite(p.vertices).all())
        # Reference long axis follows the raised/rotated target limb.
        along=(p.vertices-origin)@axis
        self.assertGreater(np.ptp(along),h)
        self.assertLess(np.ptp(along),3*h)
        # Uniform pose transformation of the same subject moves the reference
        # without altering its inferred component shape.
        angle=.63
        R=np.array([[np.cos(angle),-np.sin(angle),0],[np.sin(angle),np.cos(angle),0],[0,0,1.]])
        shift=np.array([.2,-.4,.1])
        transformed=replace(s,origin=origin@R.T+shift,axes=A@R.T,start=begin@R.T+shift,end=end@R.T+shift)
        other=mapped_reference([transformed],self.j@R.T+shift,self.cancel)[0].reference_parts[0]
        np.testing.assert_allclose(other.vertices,p.vertices@R.T+shift,atol=1e-12)

    def test_reference_has_constructive_effect_and_exact_replay(self):
        bone,muscle=support_scores(self.v,self.group,self.structures,self.cancel)
        self.assertGreater(bone.max(),0.)
        self.assertGreater(muscle.max(),0.)
        self.assertTrue(((bone>=0)&(bone<=1)&(muscle>=0)&(muscle<=1)).all())
        control=[replace(s,reference_parts=()) for s in self.structures]
        a,b=anatomical_edge_weights(self.v,self.edges,self.lengths,self.structures,self.group,True)
        c,d=anatomical_edge_weights(self.v,self.edges,self.lengths,control,self.group,True)
        self.assertGreater(np.linalg.norm(b-d),1e-8)
        actual,arrays,stats=solve(self.v,self.f,*self.state,self.entries,self.cancel)
        baseline,_,old=solve(self.v,self.f,control,*self.state[1:],self.entries,self.cancel)
        self.assertLessEqual(stats["relative_residual"],RTOL)
        self.assertLessEqual(old["relative_residual"],RTOL)
        self.assertGreater(np.linalg.norm(actual-baseline),1e-8)
        self.assertEqual(actual.shape,self.v.shape)
        np.testing.assert_array_equal(arrays["anatomical_bone_support"],bone)
        np.testing.assert_array_equal(arrays["anatomical_muscle_support"],muscle)
        data=reference_arrays(self.structures)
        restored=[replace(s,reference_parts=read_reference(data,i)) for i,s in enumerate(self.structures)]
        rebuilt,_,_=solve(self.v,self.f,restored,*self.state[1:],self.entries,self.cancel)
        np.testing.assert_allclose(rebuilt,actual,atol=1e-12)
        # No evidence means no forced atlas shape.
        initialization,_,_=solve(self.v,self.f,*self.state,[],self.cancel)
        np.testing.assert_array_equal(initialization,self.v)

    def test_pose_missing_and_historical_profile_control(self):
        unknown=scaffold(self.v,self.f,np.full_like(self.j,np.nan),self.labels,self.cancel)
        self.assertFalse(any(s.reference_parts for s in unknown[0]))
        baseline=scaffold(self.v,self.f,self.j,self.labels,self.cancel,structural=False)
        self.assertTrue(any(s.profile is not None for s in baseline[0]))
        self.assertFalse(any(s.reference_parts for s in baseline[0]))
        np.testing.assert_array_equal(baseline[1],self.group)


if __name__=="__main__":
    unittest.main()
