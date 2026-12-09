# Unified Reconstruction Pipeline — baseline

Reference: 291fa44ec55d1154668bfc40969d78bba3645da1.
Branch: development/urp. XP, postXP, AGE and legacy result stores remain unchanged.

## Dependencies and contracts

01 ReconstructionContext: source identity, device, units, cancellation, run identity.
02 PhotographicEvidence: immutable observation arrays with source/model/frame,
confidence, visibility and correlation group; no chart mesh.
03 NativeGeometry: native PIFuHD surface and reusable internal predictions.
04 RegisteredEvidence: coherent camera/pose transforms, correspondences, uncertainty.
05 AnatomicalRepresentation: independent articulated prior, adapted to observations.
06 UnifiedEvidenceModel: direct numerical observations with explicit provenance.
07 ReconstructedGeometry: joint global / regional / detail objective.
08 FinalGeometry: only necessary topology changes, no mandatory smoothing.
09 Publication: immutable artifacts, run manifest, shared inspector/export.

URP implements an isolated native-only geometry reference, not Stages 05–08.
The existing HighPoly raw-only adapter is used with repair/anatomy/refine
disabled, separate urp-native-results, and a per-run urp-runs manifest.
Stage 02 caches MediaPipe pose observations for target and support, with
support segmentation from the same MediaPipe inference. The raw adapter
provides the target mask in Stage 03. Contours and bracketed negative-space
rasters remain in original oriented pixel coordinates. Stage 03 retains full native arrays and a representable
mesh, with the existing display-only proxy. Stage 09 publishes only that
native checkpoint, explicitly marked partial. Stage 04 currently exposes
exact native crop projection and a provisional global learned-pose frame;
absolute depth gauge, visibility, articulated registration and transfer
correspondences remain unresolved. No anatomical quality gate.

## Baseline audit

HighPolyService.generate(raw_only=True) stops before the legacy process
method. LocalPIFuHD runs in an isolated CPU runtime; highpoly.json removes
the legacy timeout. Existing batch reduction handles allocation errors.
postXP builds normal-integrated charts, triangulates them and publishes
regional artifacts; its AGE path still collects chart evidence before
deformation. Neither path is a required URP dependency. AGE v3 uses
BodyParts3D reference proxies but its subject profiles depend on raw native
geometry; the documented chart agreement regression is not anatomical
qualification. BodyParts3D data licensing must remain separate from code.

## Numerical direction

Use native and direct photograph observations as correlated evidence.
Fit an independent articulated surface prior globally before regional
morphology and detail. Compare explicit, implicit and hybrid representations
on identical fixtures before selecting the default. Do not prescribe a
solver or a fixed topology before experiments. CPU/GPU must share objectives.
URP1 uses a separate device-aware model worker without changing the XP
runtime files. The actual model interpreter resolves AUTO to CUDA:0 when
available, otherwise CPU. Explicit GPU fails without CUDA; execution
failures do not silently fall back. The network and query tensors share
the selected device; CPU segmentation, occupancy storage and marching
cubes are common. The model's existing netG.nmlF/nmlB predictions are
persisted directly, with shared PIFuHD provenance (not independent or
registered evidence). Device and worker identity participate in the
native cache key. GPU support remains hardware-unqualified.
