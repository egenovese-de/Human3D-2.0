# URP experiments

## Native runtime parity (URP1/URP2)

Actual Windows CPU PIFuHD, identical pinned smoke target, grid 128. Lab run 48354146105 (c0c0968); artifact 16307744808. Legacy and URP both 21,372 vertices / 42,740 triangles, exact coordinates and faces, zero array distance. Total times 35.68 / 39.27 seconds; peak inference-process RSS 3,683,393,536 / 3,699,257,344 bytes. Front/back normal arrays each [1,3,512,512], captured in approximately 3.46 ms without repeating inference. This verifies native parity only.

## Camera solver

33 synthetic noncoplanar points, scale 225, image translation (181,98), orientations 0/35/90/150/180 degrees yaw with 12/-7 degrees additional rotation. Weighted RMS 4.0874e-14, 3.4589e-14, 1.9202e-14, 2.1918e-14, 6.4769e-14 pixels respectively; maximum rotation-element error 4.45e-16. Two displaced observations yielded RMS 25.5150. Exact crop roundtrip (including negative origin) passed; coplanar reference rejected as unidentifiable. This does not qualify real-photo registration.

## Controlled geometric ablations

Executed repository tools/qualify_urp_full.py --controlled --implicit-grid 64 locally from the downloaded lab source package, with only the committed JSON integer serialization correction (b5e623a). Two analytic ellipsoids, distorted native input, separate imperfect analytic prior, ground-truth mask and normals. Distances are nearest sampled vertex RMS in normalized coordinates, not exact point-to-surface or millimeters.

| Case | Silhouette IoU | Candidate-to-truth RMS | Truth-to-candidate RMS | Vertices |
|---|---:|---:|---:|---:|
| U00 native anchor | 0.788188 | 0.045557 | 0.046832 | 2212 |
| U01 photo global | 0.815482 | 0.039924 | 0.041006 | 2212 |
| U02 photo + anatomy global | 0.819182 | 0.039063 | 0.040073 | 2212 |
| U03 regional basis | 0.823494 | 0.038807 | 0.039699 | 2212 |
| U04 full objective | 0.934334 | 0.030205 | 0.031574 | 2212 |
| U05 topology | 0.934334 | 0.030205 | 0.031574 | 2212 |
| Photo only, full DOF | 0.920921 | 0.034876 | 0.036569 | 2212 |
| Photo + anatomy, full DOF | 0.934134 | 0.030260 | 0.031613 | 2212 |
| Implicit | 0.828829 | 0.046492 | 0.039464 | 7840 |
| Hybrid | 0.934535 | 0.037909 | 0.028465 | 8304 |

All cases: two components, no boundary/nonmanifold edges, no zero-area/duplicate faces, no false foreground in measured negative space. U04 residual 9.31e-7. U05 reduces candidate RMS by 33.7% relative to U00. Matched DOF anatomy contribution improves RMS and IoU; front-normal detail produces a small additional gain on this fixture. Hybrid improves reverse RMS but worsens forward RMS and remeshes; retain explicit as default. These are synthetic data, not evidence of human anatomical fidelity. No claim that normal detail is robust to real-model prediction error.

## Actual full comparison

tools/qualify_urp_full.py runs actual PIFuHD, URP, B00 and U00–U05 ablations from stored evidence, optionally B01 Cut & Replace, B02 Shrinkwrap and B03 AGE with their existing dependencies. Separate lab/urp-full workflow on identical smoke fixture and grid 128. Run 48358239131 failed during Windows USDZ test cleanup due to open package mapping; fixed via disposable verification process. Run 48358787085 passed 206 regression tests and executed geometric variants but failed while serializing NumPy implicit grid integers. Corrected in b5e623a and lab 78faff1. Retest run 48359627467 started; full actual-model comparison has not yet been verified. Private real-photo ground truth is unavailable.

## Controlled sensitivity checks

Same ellipsoid fixture and objective settings; local execution of the integrated solver.

| Condition | Initial IoU | Final IoU | Initial candidate RMS | Final candidate RMS |
|---|---:|---:|---:|---:|
| Distorted native, no prior | 0.788188 | 0.923023 | 0.045557 | 0.034796 |
| Prior displaced +0.15 X/+0.10 Z (segments unchanged) | 0.788188 | 0.899599 | 0.045557 | 0.045265 |
| Exact native reference, imperfect prior | 1.000000 | 0.984221 | 0 | 0.006389 |
| Missing normal map | 0.788188 | 0.934134 | 0.045557 | 0.030260 |

A badly registered prior can nearly eliminate the geometric benefit even as silhouette agreement improves. An initially exact surface can be degraded by regularized photo/prior constraints. This is a material limitation of one-pass correspondence and imperfect prior evidence. No universal improvement claim or runtime quality gate follows from these experiments; assess actual input cases and retain independently inspectable native geometry.

## Windows integration retest

Run 48359627467 completed controlled explicit/implicit/hybrid comparisons successfully, matching the local numerical results. Actual-model step stopped at native worker launch: a relative job directory was interpreted twice after changing the child process working directory. Fixed in f615a80 (resolve job directory and harness output root), with a dedicated locally passing regression in 7f4f247. Corrected lab run 48360783588 started. No final actual-model geometry score from this failed run.


## P0-P2 real-photo regression reference

Run 0a7050c5 (application revision 5e161ceb, single target, grid 1024) is the user-supplied pre-revision reference. Native/final silhouette IoU 0.8896063791 / 0.9554281782, unchanged vertex/face counts 756438 / 1512872. Re-run the same target with URP-P0-P1-P2-v2; use the manifest's initial/final region counts, per-area objective diagnostics, prior mesh, fixed initial-observation normal angle metrics and outer residuals. Do not equate silhouette fit or inferred normal compatibility with individual 3D anatomy. Ground truth was not supplied. Preserve earlier artifacts and compare the same viewport detail mode.

Controlled priority experiment, Windows run 48364945390 (1d8bbae): U00/U05 IoU .7881881882/.9490490490, candidate-to-truth vertex RMS .0455570419/.0265005586, truth-to-candidate .0468315653/.0269507534. Final vertex and triangle counts identical (2212/4416). Real model fixture front/rear identity convention supported on held-out native orientations (.8813/.8972 cosine); actual anatomical prior unavailable due pose-only installation, fixed in setup. No real-photo 3D fidelity claim.


## Structural recovery experiment
Use the same target photo, native grid and immutable PIFuHD checkpoint as the prior user runs. Compare native, previous URP result and URP-AGE-structural-local-v1. Inspect scaffold plus separate structural and muscle atlas references, protected/changed vertex counts, directional support and per-region displacement. Native connectivity and coordinates outside the active correction region must remain unchanged before any strictly structural topology cleanup. No measured full-body ground truth is implied. Do not select a prior winner automatically without comparative evidence.


### Direct multiview ablation
The qualification harness now produces `without_support_full` and U04 with the same target, scaffold and solver settings. Compare them on the posterior and the target-observed front; the actual published U04 is not substituted with a synthetic solve. Manifest reports source-native/registered IDs, per-photo visible and posterior counts, strongest source attribution, changed vertex counts and fixed-initial-ray RMS before/after. The latter is agreement with the second model's photo-conditioned estimate, not proof of anatomical truth.


## Regional recovery
Compare independently generated source surfaces against the same source, settings and original postXP `solve_chart` baseline, not just silhouette or vertex count. U04/U05 remain the pre-assembly native controls; U06_regional_assembly is the actual final published mesh. Inspect each independent chart, anatomical excerpt, registered chart, cut/stitch checkpoint and final surface. Report inserted and transition triangle counts, unmatched boundary edges, native protection and geometry differences. Historical postXP results remain immutable in their existing store.
