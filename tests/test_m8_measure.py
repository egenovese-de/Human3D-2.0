"""Canonical analytic section controls and conservative invalid-volume behavior."""
import unittest
import numpy as np
from human3d.regional_xp.measure import Region, measure


class Sections(unittest.TestCase):
    def setUp(self):
        self.vertices=np.array([[-1,-1,-1],[1,-1,-1],[1,-1,1],[-1,-1,1],
                                [-1,1,-1],[1,1,-1],[1,1,1],[-1,1,1]],dtype=float)
        self.faces=np.array([[0,1,2],[0,2,3],[4,6,5],[4,7,6],[0,5,1],[0,4,5],
                             [1,6,2],[1,5,6],[2,7,3],[2,6,7],[3,4,0],[3,7,4]])
        self.region=Region("cube",np.array([0,-.8,0]),np.array([0,.8,0]))
    def test_exact_caps_section_integral(self):
        report=measure(self.vertices,self.faces,self.region)
        self.assertAlmostEqual(report["volume"],6.4)
        self.assertAlmostEqual(report["sections"][4]["circumference"],8.)
    def test_open_lateral_component_does_not_report_volume(self):
        self.assertIsNone(measure(self.vertices,self.faces[:-2],self.region)["volume"])
    def test_quadrants_are_geometric_compartments(self):
        region=Region("quadrant",self.region.start,self.region.stop,(1,-1))
        self.assertAlmostEqual(measure(self.vertices,self.faces,region)["volume"],1.6)
