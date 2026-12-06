"""Analytical section controls and sparse displacement contract."""
import unittest
import numpy as np

from human3d.regional_xp.measure import Region
from human3d.regional_xp.recovery import DisplacementSolver
from human3d.regional_xp.recovery_measure import enclosed_volume, measure_compartment, measure_section


def extrusion(bottom, top):
    n = len(bottom)
    vertices = np.r_[np.c_[bottom[:,0],np.zeros(n),bottom[:,1]],
                     np.c_[top[:,0],np.full(n,2),top[:,1]]]
    triangles = []
    for i in range(n):
        j = (i+1)%n
        triangles.extend(((i,j,j+n),(i,j+n,i+n)))
    for i in range(1,n-1):
        triangles.extend(((0,i+1,i),(n,n+i,n+i+1)))
    return vertices,np.array(triangles)


class RecoveryMeasurements(unittest.TestCase):
    def setUp(self):
        self.region = Region("axial",np.array([0.,.125,0]),np.array([0.,1.875,0]))
        theta = np.linspace(0,2*np.pi,192,endpoint=False)
        self.circle = np.c_[np.cos(theta),np.sin(theta)]

    def check_analytical(self, observed, expected):
        self.assertLess(abs(observed/expected-1),.01)

    def test_curved_solids_and_remeshed_sections(self):
        for axes,ratio in (([1,1],1),([2,1],1),([1,1],.5)):
            bottom = self.circle*axes
            top = bottom*ratio
            vertices,triangles = extrusion(bottom,top)
            whole = 2*np.pi*np.prod(axes)*(1+ratio+ratio**2)/3
            radii = [1+(ratio-1)*y/2 for y in (.125,1.875)]
            expected = 1.75*np.pi*np.prod(axes)*(radii[0]**2+radii[0]*radii[1]+radii[1]**2)/3
            for stride in (1,3):
                vertices,triangles = extrusion(bottom[::stride],top[::stride])
                result = measure_compartment(vertices,triangles,self.region,intervals=16)
                self.check_analytical(result["volume"],expected)
                self.check_analytical(abs(enclosed_volume(vertices,triangles)),whole)
                if ratio==1:
                    perimeter = np.pi*(3*sum(axes)-np.sqrt((3*axes[0]+axes[1])*(axes[0]+3*axes[1])))
                    self.check_analytical(result["sections"][0]["boundary_length"],perimeter)

    def test_hole_and_open_source(self):
        outer,of = extrusion(self.circle,self.circle)
        inner,inf = extrusion(self.circle*.4,self.circle*.4)
        vertices = np.r_[outer,inner]
        n = len(self.circle)
        # Build one solid annulus with inward-directed inner wall and ring caps.
        caps = []
        for i in range(n):
            j = (i+1)%n
            caps.extend(((i,i+2*n,j+2*n),(i,j+2*n,j),
                         (i+n,j+n,j+3*n),(i+n,j+3*n,i+3*n)))
        faces = np.r_[of[:2*n],inf[:2*n,::-1]+2*n,np.array(caps)]
        result = measure_compartment(vertices,faces,self.region,intervals=4)
        self.check_analytical(result["volume"],1.75*np.pi*(1-.4**2))
        self.assertEqual(result["sections"][0]["holes"],1)
        self.assertIsNone(measure_compartment(vertices,faces[:-1],self.region,intervals=4)["volume"])

    def test_concavity(self):
        polygon = np.array([[-1,-1],[1,-1],[1,0],[0,0],[0,1],[-1,1]])
        vertices,faces = extrusion(polygon,polygon)
        result = measure_section(vertices,faces,1,tolerance=1e-6)
        self.assertAlmostEqual(result["area"],3)
        self.assertAlmostEqual(result["boundary_length"],8)

    def test_branched_sections(self):
        # A voxel union gives a single closed Y-like solid with two lower legs.
        occupied = {(x,y,0) for y in range(4) for x in range(3) if y>=2 or x!=1}
        points,indices,faces = [],{},[]
        faces_by_normal = (((0,0,0),(0,0,1),(0,1,1),(0,1,0)),
                           ((1,0,0),(1,1,0),(1,1,1),(1,0,1)),
                           ((0,0,0),(1,0,0),(1,0,1),(0,0,1)),
                           ((0,1,0),(0,1,1),(1,1,1),(1,1,0)),
                           ((0,0,0),(0,1,0),(1,1,0),(1,0,0)),
                           ((0,0,1),(1,0,1),(1,1,1),(0,1,1)))
        for cube in sorted(occupied):
            for face_no,corners in enumerate(faces_by_normal):
                neighbor = list(cube)
                neighbor[face_no//2] += -1 if face_no%2==0 else 1
                if tuple(neighbor) in occupied:
                    continue
                quad=[]
                for corner in corners:
                    point=tuple(np.array(cube)+corner)
                    if point not in indices:
                        indices[point]=len(points)
                        points.append(point)
                    quad.append(indices[point])
                a,b,c,d=quad
                faces.extend(((a,b,c),(a,c,d)))
        points,faces=np.array(points,dtype=float),np.array(faces)
        region=Region("branched",np.array([1.5,.125,.5]),np.array([1.5,3.875,.5]))
        report=measure_compartment(points,faces,region,intervals=32)
        self.assertEqual(report["sections"][0]["contours"],2)
        self.assertEqual(report["sections"][-1]["contours"],1)
        self.check_analytical(report["volume"],9.375)
        self.assertAlmostEqual(abs(enclosed_volume(points,faces)),10)

    def test_section_midrange_is_independent_of_depth_origin(self):
        polygon=np.array([[-1,-1],[1,-1],[1,1],[-1,1]],dtype=float)
        vertices,faces=extrusion(polygon,polygon)
        for shift in (-.4,.4):
            points=vertices+[0,0,shift]
            with self.subTest(shift=shift):
                row=measure_section(points,faces,1,tolerance=1e-6,quadrant=(1,-1),
                                    depth_divider="section_midrange")
                self.assertAlmostEqual(row["area"],1.)

    def test_short_cut_edges_are_not_welded(self):
        polygon=np.array([[0,0],[1e-5,0],[1e-5,1],[0,1]])
        vertices,faces=extrusion(polygon,polygon)
        result=measure_section(vertices,faces,1,tolerance=1e-4)
        self.assertAlmostEqual(result["area"],1e-5)


class RecoverySolver(unittest.TestCase):
    def test_regularized_constant_and_missing_anchor(self):
        solver = DisplacementSolver(np.array([[0,1,2],[0,2,3]]),5)
        observed = np.tile([0.,.3,-.25],(5,1))
        weights = np.array([1.,0.,1.,0.,0.])
        result = solver.fit(observed,weights,smoothness=.4)
        np.testing.assert_allclose(result[:4],observed[:4],atol=1e-7)
        np.testing.assert_array_equal(result[4],0.)


    def test_reference_weights_resist_stretching_short_edges(self):
        points = np.array([[0., 0, 0], [.05, 0, 0], [1, 1, 0]])
        faces = np.array([[0, 1, 2]])
        displacement = np.array([[0., 0, 0], [1, 0, 0], [1, 0, 0]])
        original = DisplacementSolver(faces, len(points)).fit(displacement, np.ones(3), smoothness=1.)
        weighted = DisplacementSolver(faces, len(points), reference=points).fit(
            displacement, np.ones(3), smoothness=1.)
        self.assertLess(abs(weighted[1, 0] - weighted[0, 0]), abs(original[1, 0] - original[0, 0]))


class TriangleCorrespondence(unittest.TestCase):
    def test_face_projection_and_edge_boundary(self):
        from human3d.regional_xp.surface_correspondence import TriangleSurface
        # The large triangle's centroid is farther away than the small triangle.
        vertices=np.array([[0,0,0],[20,0,0],[0,20,0],[.5,.5,2],[1,.5,2],[.5,1,2]],dtype=float)
        faces=np.array([[0,1,2],[3,4,5]])
        targets,ids,bary,dist=TriangleSurface(vertices,faces).closest(np.array([[.6,.6,1],[-1,3,0]]))
        np.testing.assert_array_equal(ids,[0,0])
        np.testing.assert_allclose(targets,[[.6,.6,0],[0,3,0]],atol=1e-10)
        np.testing.assert_allclose(np.einsum("ij,ijk->ik",bary,vertices[faces[ids]]),targets)
        np.testing.assert_allclose(dist,[1,1])

    def test_internal_locators_follow_affine_surface_motion(self):
        from human3d.regional_xp.surface_correspondence import extend_to_locators
        base=np.array([[0,0,0],[1,0,0],[0,1,0],[0,0,1],[.2,.3,.2]])
        shifted=base.copy()
        shifted[:4]+=np.array([.1,.2,-.12])+base[:4]*.1
        result=extend_to_locators(base,shifted,np.arange(4),np.array([4]))
        np.testing.assert_array_equal(result[:4],shifted[:4])
        np.testing.assert_allclose(result[4],base[4]*1.1+[.1,.2,-.12],atol=.001)


    def test_internal_locator_can_be_bounded_to_local_motion(self):
        from human3d.regional_xp.surface_correspondence import extend_to_locators
        base=np.array([[0,0,0],[1,0,0],[0,1,0],[0,0,1],[10.,10.,10.]])
        changed=base.copy()
        changed[:4] *= 1.2
        moved=extend_to_locators(base,changed,np.arange(4),np.array([4]),bound_to_observed=True)
        self.assertLessEqual(np.linalg.norm(moved[4]-base[4]),.35)
        np.testing.assert_array_equal(moved[:4],changed[:4])
