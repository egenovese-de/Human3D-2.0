# Procedural XP implementation report

## Source identity

- Human3D 2.0 target baseline on `development/m8-regional-xp` [9ec0ea6192e56273194e87ae5610443ea47bab89](https://github.com/egenovese-de/Human3D-2.0/commit/9ec0ea6192e56273194e87ae5610443ea47bab89).
- Original Human3D `main` [4bc980c4cfe5325c507f35ad653b8f42a7581d86](https://github.com/egenovese-de/Human3D/commit/4bc980c4cfe5325c507f35ad653b8f42a7581d86).

Reviewed `geometry/mesh.py` for ordered rings, strips and directed boundaries, `canonical.py` for tube lofts and branching junctions, `proportions.py` for its separation of geometry from construction, and `resolution.py` for configurable section density. The private source has no root license at that revision. This change uses independently implemented equivalents of the topology mechanisms. No original source, coordinate tables, templates or assets from that repository are imported or copied.

## Implementation

- Generate Experimental XP reuses the existing XP cache, cleaning and skeleton fit. The fitted torso axis and joints help place cutting planes. Secondary bone-local contours are extracted from each side independently for inspection. Rings come from the intersection with the cleaned XP triangles.
- Shared plane intersections and directed boundary walks make the cut mesh conforming. Annular patches are replaced with new ordered lofts. Adjacent sampled rings are aligned cyclically. Intermediate loft rings are projected back to the original local XP patch. Unequal vertex counts connect through mixed-polygon transitions. Branching and terminal patches, including shoulder sockets, crotch and distal extremities, retain the corresponding local XP connectivity and pair suitable neighboring triangles. Their boundary edges are shared with the new lofts.
- Inspect Raw XP, Cleaned XP, Anatomical Sections, Procedural XP and, when available, Rigged XP. The section view displays contours and estimated bone references. Wireframe uses the actual output edges. The USD writer emits actual triangle and quad arities, without preview padding. The existing weights are recalculated on the new connectivity. The mesh remains exportable as static USD if the skeleton or binding is unavailable. Previously saved results retain their original stage names.
- Optional environment variables `HUMAN3D_XP_SLICES` and `HUMAN3D_XP_RING_VERTICES` control initial sweep density and the size of resampled rings. Defaults are 36 and 24. Branch and terminal patch density depends on XP and is not capped by these values.

## Local functional evidence

Cached `01_frontale.png`, Linux Qt offscreen, CPU, all five stages inspected, with USD export through the desktop action. No MakeHuman base mesh or morph targets were installed for this test. Only the existing pose asset and MakeHuman skeleton definition were available.

| Measurement | Result |
| --- | ---: |
| Desktop processing and stage checks | about 4 s |
| Output vertices | 9,158 |
| Quads | 7,069 |
| Triangles | 4,194 |
| Edge-connected components | 1 |
| Rig | 36 bones |
| USD export and Blender 4.5.3 import | Passed |
| Vertices moved after rotating an upper-arm bone in Blender | 2,416 |

## Limits

The construction uses a torso-axis sweep so heavily bent limbs can retain more native patch detail than longitudinal quad strips. Bone-local oblique contours aid inspection but do not independently loft every appendage. The shoulder and crotch junction connectivity follows the observed XP surface. Fused parts in XP can remain fused. Hands and feet retain native branch information, without explicit digit loops or digit bones. The existing skeletal fit and skin weights remain approximate. Linux desktop and Blender were exercised. The Windows 11 workstation is still to be tested empirically.
