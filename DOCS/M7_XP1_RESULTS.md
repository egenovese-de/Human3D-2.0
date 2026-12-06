# M7-XP.1 decision gate

**Functional qualification passed. Geometric recommendation D.** Hybrid delivers an editable rigged asset on admitted cases and improves on its initial MakeHuman template. Its measured gains fall short of promotion over the existing engines. In particular, it loses important shape agreement compared with native XP and inherits contacts from the anatomical template and target-pose estimation.

## Independent geometry

The original twelve M7-XP cases were executed. Hybrid published posed assets for nine. All three profiles stopped at photographic pose and mask admission, before volumetric fitting. Native XP reconstructed all twelve. The table compares the nine shared cases. Errors are normalized to reference height and averaged across cases. No correspondence warp or non-rigid alignment was used for these measurements.

| Variant | Mean | Median | P95 | Visible mean | Unobserved mean | Target IoU | Held-out IoU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Engine A | 2.59% | 2.05% | 7.19% | 2.56% | 2.61% | 0.558 | 0.582 |
| Engine B | 2.64% | 2.09% | 7.10% | 2.45% | 2.82% | 0.626 | 0.574 |
| Native XP | 1.63% | 1.09% | 5.24% | 1.60% | 1.65% | 0.938 | 0.683 |
| Initial template | 2.96% | 2.34% | 7.80% | 2.78% | 3.12% | 0.586 | 0.545 |
| Native fit | 2.71% | 2.09% | 7.30% | 2.52% | 2.89% | 0.626 | 0.570 |
| Coarse FFD | 2.65% | 2.00% | 7.23% | 2.41% | 2.87% | 0.625 | 0.580 |
| Fine FFD | 2.63% | 1.94% | 7.30% | 2.38% | 2.87% | 0.626 | 0.583 |
| Final Hybrid | 2.62% | 1.93% | 7.29% | 2.37% | 2.85% | 0.628 | 0.583 |

The mean fell by about 12% from the initial template. The difference from Engine A is 0.03 percentage points in the wrong direction. The difference from Engine B is about 0.02 percentage points. The held-out overlap improved over the initial template but remains about 0.10 below native XP.

| Heavier case | Initial | Native fit | Hybrid | Native XP |
| --- | ---: | ---: | ---: | ---: |
| Frontal | 1.82% | 1.73% | 1.78% | 1.34% |
| Articulated | 4.26% | 4.22% | 4.34% | 2.13% |
| Three-quarter | 3.27% | 3.12% | 3.12% | 2.85% |

## Transfer and failure isolation

| Heavier-case ablation | Frontal mean | Articulated mean |
| --- | ---: | ---: |
| Release pose-first, weighted | 1.78% | 4.34% |
| Unweighted samples | 1.76% | 4.21% |
| Weighted surface-only loss | 1.80% | 4.32% |
| Unfolded canonical proxy | 1.79% | 4.39% |
| Independent surface reference with the same photographic registration | 1.81% | 4.13% |

The confidence ablation did not improve independent error over unweighted evidence in this pair. The canonical proxy did not improve on pose-first in either case. The reference control remained poor in the articulated case. This identifies pose and registration as the earlier limitation, with correspondence errors and deformation guards limiting recovery after registration. A volume-only optimization lane remains unmeasured.

For the heavier frontal fixture, fitting lowered the runtime objective from 0.781 to 0.584. Yet independent error increased from native fit to final Hybrid, so XP agreement cannot serve as the acceptance criterion. The Blender rear and side renders show residual loss of the individual pelvis and torso profile. In the heavier articulated case the final result worsened relative to both the initial mesh and the native fit on independent geometry. The conservative profile stages improve some regions and leave others generic.

The runtime crossing check rejected both FFD stages on the female articulated, female three-quarter and heavier three-quarter cases. It introduced no new transverse crossing pairs on accepted FFD and local stages. Inherited contact remains. The native neutral fit had 56 measured nonadjacent transverse pairs on the admitted cases, and the final posed shape had between 56 and 121. A sampled Jacobian bound does not establish a globally intersection-free surface.

## Separate qualification outcomes

| Area | Outcome |
| --- | --- |
| Functional implementation | Passed on Linux and Windows Server 2022 CI. |
| Topology preservation | Passed exact frozen vertex ordering and body face connectivity. |
| Surface quality | Mixed. Blender shows a cleaner-looking usable surface than native XP on selected frontal cases. Flat-shaded close-ups and edge-normal metrics show remaining geometric variation. Positive visual impressions do not establish lower geometric roughness over the full cohort. |
| Volumetric transfer | Partial. The optimizer transfers reliable local profile evidence and improves average fit over initialization, with loss of characteristic volume on the heavier cases. |
| Anatomical accuracy | Gate failed against independent surface and silhouette comparisons. All three profiles failed pose admission. |
| Rigging and UV | Passed binding, joint articulation, UV and editable Blender roundtrip checks. Inherited intersections remain a separate geometric limitation. |
| Windows compatibility | Passed Windows Server 2022 CI. Physical Windows 11 evaluation remains open. |
| Empirical visual quality | Blocked for the Project Lead swimsuit set. The exact `01_frontale.png` and corresponding XP artifacts were unavailable. |

Raw XP, admitted sample evidence, stage meshes, section width/depth and area proxies, and visual comparisons are retained separately. The bench uses PIFuHD extraction at resolution 128 and compares flat and smooth rendering of unchanged geometry. Visible roughness survives changes in shading on representative models. The exact empirical concentric artifacts cannot be attributed separately to field learning, sampling or extraction from the available material. Absolute anatomical scale remains unknown.

## Next task

Obtain the exact empirical reference and resolve the target-pose and depth-registration failure before expanding deformation capacity. Verify posterior correspondence and target silhouette on that image, then compare the matched registered shape before and after the already implemented deformation stages.
