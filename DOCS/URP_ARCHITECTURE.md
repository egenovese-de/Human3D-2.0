# Unified Reconstruction Pipeline — experimental architecture

Reference: 291fa44ec55d1154668bfc40969d78bba3645da1.
Branch: development/urp. XP, postXP, AGE and legacy result stores retain their existing paths.

## Sequence

1. ReconstructionContext — identity, device, units, cancellation and run.
2. PhotographicEvidence — source-frame observations, confidence, masks, contours, negative space and model correlation. MediaPipe supporting masks reuse pose inference; target mask comes from the native worker.
3. NativeGeometry — existing PIFuHD raw-only adapter with repair/anatomy/refine disabled. Persist native mesh and both model normal predictions; no repeated model encoding for normals.
4. RegisteredEvidence — exact native crop projection, front/back depth visibility, provisional learned-pose camera registration.
5. AnatomicalRepresentation — independently sourced MakeHuman neutral surface, rig and native morph basis. Fit common canonical shape and articulated cameras to photographic observations. Resolve common depth translation from supported native torso intervals; this gauge is not independently measured.
6. UnifiedEvidenceModel — numerical contour, confidence-weighted anatomical point/normal correspondences, visibility and front-normal observations. Opposing or ambiguous region matches contribute less. Supporting photos adapt the canonical prior; direct articulated surface transfer remains unqualified and disabled.
7. ReconstructedGeometry — one linearized quadratic displacement objective with native anchor, photographic XY contour, anatomical normal-plane, graph displacement continuity and visible normal tangent constraints. Solve global translation/scale, regional skin basis and full vertex degrees of freedom. Default weights 0.25/1/0.2/0.8/0.35 respectively; relative residual tolerance 1e-6. Preserve finite nonconverged results with a warning.
8. FinalGeometry — remove exact degenerate and duplicate faces and split disconnected vertex fans. No smoothing, arbitrary bridge deletion, hole filling, component pruning or decimation.
9. Publication — independent native/final results, shared inspector and full-resolution OBJ/USD/USDZ. Persist numerical checkpoint deltas, per-vertex provenance and atomic run manifests. Export region subsets on demand, not mandatory render grids.

## Representation and device

The controlled two-component experiment favors the explicit solution over approximate implicit and hybrid extraction: comparable silhouette to hybrid without remeshing or vertex inflation, lower candidate-to-reference sampled RMS. This is a fixture-based default, not a proof of human anatomical fidelity. Implicit/hybrid alternatives remain optional qualification paths.

The native worker probes the actual model interpreter, resolves AUTO to CUDA:0 when available, otherwise CPU. Explicit GPU fails without CUDA; execution failures do not silently fall back. The network and queries share the chosen device. Segmentation, field storage, marching cubes and the SciPy unified solver remain CPU. Existing runtime batching and memory telemetry are retained. GPU hardware execution is not yet qualified. Front/back normals share native PIFuHD provenance; only qualified front-coordinate observations are used in the objective, and backside predictions are retained without direct application.

## Assets and limitations

MakeHuman asset manifest: DOCS/manifests/makehuman-v1.3.0.json (CC0-1.0, pinned upstream 1f508f6083b2f823dab15de924b3bde72e08d77c); reuse existing checked neutral/rig/morph data. PIFuHD uses its existing noncommercial CC BY-NC 4.0 asset terms; redistribution/use must respect the upstream licenses and existing runtime provisioning rules. BodyParts3D (CC BY-SA 2.1 JP) is not incorporated into URP. No additional learned body model or gated SMPL-X assets are introduced.

URP is experimental. It does not infer individualized internal anatomy, measured absolute scale/depth or unseen surface detail. Fixed correspondences, orthographic projection and provisional cross-view association remain limitations. Optional unavailable evidence does not impose an anatomical acceptance gate. Cancellation and technical errors retain the immutable native checkpoint and any persisted numerical checkpoints.


## Checkpoint: URP-P0-P1-P2-v2 (after first real-photo run)

The real-photo run 0a7050c5 exposed misassigned regional vertices, saturated half-range canonical controls, weak resolution-dependent normal gradients and static correspondences. The revised path preserves the independent native checkpoint and uses:
- complete pinned rig semantics and soft posed-skin correspondence in absolute geometric distance;
- URP-only full signed range of existing morph controls, validated canonical body and inspectable prior artifact;
- area quadrature and physical characteristic lengths for edge continuity/normal residuals;
- radial section envelopes from the posed anatomical surface and long-bone axes; not measured internal tissue;
- outer relinearization with refreshed visibility and correspondence, fixed native anchor, first exact linearized step then damped updates, experimental default four outer steps;
- front/rear raster/channel hypotheses checked against the initial native surface using distinct spatial samples, fixed convention across outer iterations, inferred rear weight at most 0.25; ambiguous evidence remains unavailable;
- immutable initial and final evidence, total elapsed time, effective weights, region changes, and fixed-initial-observation angular residuals. All evidence is correlated or inferred from photos; no new final-quality gate.

The explicit native-connectivity solver remains the default. GPU reconstruction optimization and direct articulated multiview surface transfer remain outside qualified scope. The previous URP result remains readable.
