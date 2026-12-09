# Unified Reconstruction Pipeline — current architecture
Reference: pre-URP 291fa44ec55d1154668bfc40969d78bba3645da1. Development branch development/urp. Previous URP revisions remain in Git and their results remain readable.

## URP-AGE-structural-local-v1

The previous P0-P2 revision used a population skin prior and degraded the user's real-photo result. It is superseded. No MakeHuman asset, morph fitting, generic rig or generic skin attraction is allowed in the URP execution path. Existing legacy engines remain unchanged. The native PIFuHD cache identity is unchanged.

1. Input / compute: verified original photos; CPU/CUDA native inference, dynamic query batching, explicit device telemetry.
2. Photo observations: cached MediaPipe pose, subject mask, contour and negative space; single-photo ambiguities retained.
3. Native surface: immutable full-resolution PIFuHD occupancy extraction and both same-inference normal maps.
4. Registration: observed crop XY, learned relative depth, common torso interval depth gauge and inferred joint containment. Not metric anatomy; direct supporting surface transfer remains unavailable.
5. AGE structure: reuse age.scaffold, age_profiles.build_profiles, and atlas_reference_mesh. Native face attribution follows supported articulated segments. Shared 19 x 24 asymmetric trunk profiles and actual BodyParts3D vertebral transition levels and pectoral/gluteal windows guide local corrections. The 9 structural and 4 muscle proxies are inspectable independently, not measured internal tissue or outer-skin targets. Profiles are native-derived correlated observations.
6. Evidence: directly sampled silhouette/normal constraints; profile radial excess only beyond a local variation band and corroborated by contour or weak normal evidence. Muscle attachment windows protect individual variation. No generic point-to-plane skin attraction.
7. Local surface correction: initial disagreement seeds, fixed physical graph-neighborhood support; protected native vertices have exactly zero displacement. No global translation/scale or regional template fit. Area/length-normalized positive definite objective, original native anchor, optional relinearization (two outer steps default), local face orientation step damping. Unsupported profile sectors do not generate fabricated radial targets. This is conservative correction, not hidden-surface ground truth.
8. Topology: structural cleanup only; no mandatory decimation, smoothing, arbitrary bridge deletion or template replacement.
9. Publication: native mesh, AGE scaffold, structural atlas, soft-tissue atlas, final mesh; immutable evidence, timings, active/protected counts, convergence, orientation-step control and provenance. OBJ/USD/USDZ; atlas artifacts retain attribution.

## Limits

The existing BodyParts3D subset is not a complete skeleton or full muscle system. Its historical STL conversion and derived data retain CC BY-SA 2.1 JP; see AGE_V3.md for source provenance. The native model retains its original license and runtime. No new dataset is required. Additional anatomy references require demonstrated regional gaps and separate validation. Neither frontal silhouette, native-normal compatibility nor convergence proves true 3D anatomy. Private photograph fidelity, direct articulated multiview and actual GPU remain unqualified. Finite results remain publishable; numerical constraints preserve unsupported geometry, not an anatomical acceptance gate.


## URP-AGE-multiview-v1
Every included, distinct supporting photograph has independent full native PIFuHD reconstruction using the existing immutable cache. The supporting native crop and its own pose are associated to the detected subject. AGE joint depth gauges are resolved separately in each native surface. A right-handed torso frame maps the target into each supporting camera, with anatomical left/right distinguishing a rear observation. Per-domain pose agreement and surface visibility restrict transfer. Only front-visible supporting depth, inside its observed mask and compatible anatomical domain, contributes a direct directional geometric constraint. The target's observed front has priority; supporting rays replace the target model's inferred backside detail where available. Supporting-view residuals form a separate SPD term with vertex provenance and per-photo counts. Registered supporting surface checkpoints remain inspectable. This version does not claim full articulated retargeting, absolute metric depth or real-photo anatomical accuracy. Failed support is explicitly recorded, not silently counted as fused. No template fitting is involved.

Supporting depth interpolation additionally suppresses local depth jumps at occlusion boundaries. The manifest includes fixed-initial-ray residuals and actual displacement for supported vertices, grouped by strongest source. The offline qualification compares an otherwise identical target-only reconstruction against the actual multi-photo geometry.
