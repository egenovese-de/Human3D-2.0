"""AGE v3 subject-derived profile and anatomical atlas regression tests."""
import unittest
from threading import Event
import numpy as np
from scipy.sparse.csgraph import connected_components
from human3d.xp.age import scaffold,solve,cage_mesh
from human3d.xp.age_profiles import (ATLAS,SOURCE_REVISION,STRUCTURAL_IDS,TISSUE_IDS,
    THORAX_END,ABDOMEN_END,profile_arrays,read_profile,atlas_reference_mesh,ANGLES,
    trunk_reference_field)
from human3d.xp.age_solver import RTOL
from test_age import torso_fixture


class AgeProfileTests(unittest.TestCase):
    def setUp(self):
        self.v,self.f,self.j,self.labels,self.entries=torso_fixture()
        self.cancel=Event()
        self.state=scaffold(self.v,self.f,self.j,self.labels,self.cancel)
        self.structures=self.state[0]

    def test_atlas_provenance_and_meshes(self):
        self.assertEqual(len(ATLAS),13)
        self.assertEqual(sum(a["source_triangles"] for a in ATLAS.values()),309096)
        self.assertEqual(sum(len(a["faces"]) for a in ATLAS.values()),17350)
        self.assertEqual(len(SOURCE_REVISION),40)
        self.assertGreater(THORAX_END,.4)
        self.assertLess(THORAX_END,ABDOMEN_END)
        self.assertLess(ABDOMEN_END,1.)
        for kind,ids in (("structural",STRUCTURAL_IDS),("soft tissue",TISSUE_IDS)):
            (v,f),owners=atlas_reference_mesh(self.structures,self.j,kind)
            self.assertTrue(np.isfinite(v).all())
            self.assertGreater(len(f),0)
            self.assertLess(f.max(),len(v))
            self.assertEqual(set(owners),set(map(int,ids)))
            self.assertEqual(len(f),sum(len(ATLAS[id]["faces"]) for id in ids))

    def test_shared_profiles_and_asymmetric_sections(self):
        names=[s.name for s in self.structures]
        trunk=[self.structures[names.index(name)] for name in ("thorax","abdomen","pelvis")]
        for s in trunk:
            p=s.profile
            self.assertIsNotNone(p)
            self.assertGreater(float(np.ptp(p.radii[:,0])),.005)
            self.assertTrue((p.radii>0).all())
            self.assertGreater(np.count_nonzero(p.support),0)
        # Compare actual cross-section world coordinates at the shared boundary.
        for s,t in zip(trunk,trunk[1:]):
            a=s.profile.bounds[1];b=t.profile.bounds[0]
            ca,ra=s.profile.section(np.array([a]))
            cb,rb=t.profile.section(np.array([b]))
            np.testing.assert_allclose(np.r_[a,ca[0]]@s.axes+s.origin,
                                       np.r_[b,cb[0]]@t.axes+t.origin,atol=1e-12)
            np.testing.assert_allclose(ra,rb,atol=1e-12)
        v,f=cage_mesh(self.structures)
        from human3d.xp.age import graph_edges,graph_matrix
        edges=graph_edges(f,len(v))
        g=graph_matrix(edges,np.ones(len(edges)),len(v))
        self.assertEqual(connected_components(g,directed=False)[0],1)
        self.assertGreater(len(v),3*16)
        self.assertTrue(np.isfinite(v).all())

    def test_profile_roundtrip_and_constructive_effect(self):
        data=profile_arrays(self.structures)
        for i,s in enumerate(self.structures):
            p=read_profile(data,i)
            np.testing.assert_array_equal(p.radii,s.profile.radii)
            np.testing.assert_array_equal(p.support,s.profile.support)
            np.testing.assert_array_equal(p.tissue_windows,s.profile.tissue_windows)
        legacy=scaffold(self.v,self.f,self.j,self.labels,self.cancel,adaptive=False)
        old,_,oldstats=solve(self.v,self.f,*legacy,self.entries,self.cancel)
        new,arrays,stats=solve(self.v,self.f,*self.state,self.entries,self.cancel)
        self.assertEqual(new.shape,self.v.shape)
        self.assertTrue(stats["adaptive_profiles"])
        self.assertLessEqual(stats["relative_residual"],RTOL)
        self.assertLessEqual(oldstats["relative_residual"],RTOL)
        self.assertGreater(np.linalg.norm(new-old),1e-6)
        np.testing.assert_allclose(new-self.v,arrays["applied_displacement"],atol=1e-12)
        # Atlas and profile geometry are inspection references only.
        c,cf=cage_mesh(self.structures,arrays["coefficients"])
        self.assertTrue(np.isfinite(c).all())
        ref=atlas_reference_mesh(self.structures,self.j,"structural",arrays["coefficients"])
        self.assertTrue(np.isfinite(ref[0][0]).all())

    def test_atlas_extension_with_only_one_supported_profile(self):
        from dataclasses import replace
        structures=[s if s.name=="thorax" else replace(s,profile=None) for s in self.structures]
        coefficients=np.ones((len(structures)*10,3))*.001
        points=np.array([[0.,2.,0.],[0.,-2.,0.]])
        field=trunk_reference_field(points,structures,coefficients,10)
        self.assertTrue(np.isfinite(field).all())

    def test_reference_export_credit(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from human3d.xp.highpoly_mesh import write_obj,write_usd
        from pxr import Usd
        (v,f),owners=atlas_reference_mesh(self.structures,self.j,"structural")
        credit="BodyParts3D, Copyright (c) The Database Center for Life Science; CC BY-SA 2.1 Japan"
        with TemporaryDirectory() as work:
            folder=Path(work)
            obj=folder/"reference.obj"
            usd=folder/"reference.usda"
            write_obj(obj,v,f,attribution=credit)
            self.assertIn("# "+credit,obj.read_text(encoding="ascii"))
            write_usd(usd,v,f,attribution=credit)
            stage=Usd.Stage.Open(str(usd))
            self.assertIn(credit,stage.GetMetadata("comment"))

    def test_no_phantom_limb_profile(self):
        pose=self.j.copy()
        pose[[13,15,17,19,21]]=[[.48,.85,0],[.55,1.1,0],[.56,1.2,0],[.56,1.22,0],[.54,1.2,0]]
        state=scaffold(self.v,self.f,pose,self.labels,self.cancel)
        names=[s.name for s in state[0]]
        arm=state[0][names.index("left upper arm")]
        self.assertTrue(arm.profile_mode)
        self.assertIsNone(arm.profile)
        self.assertTrue(np.isfinite(cage_mesh(state[0])[0]).all())


if __name__=="__main__":
    unittest.main()
