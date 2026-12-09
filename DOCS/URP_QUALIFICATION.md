# URP qualification

## Status

* Windows and Ubuntu required checks run 48358763938 (d52d0dc): PASS, including 206 regression tests, compile, security/asset verification, packaging and Windows clean-install. This covers the full experimental CTA, numerical solver contracts, structural topology, finite partial behavior, provenance, OBJ/USD/USDZ and unchanged legacy regression coverage. Tests use controlled providers unless explicitly stated.
* Actual Windows CPU native parity run 48354146105: PASS, exact PIFuHD mesh equality and both normal maps captured in the same model execution.
* Controlled representation ablations: PASS, executed locally with repository harness and JSON correction b5e623a. See URP_EXPERIMENTS.md for exact metrics.
* Final JSON serialization fix: Windows and Ubuntu foundation jobs in run 48359605470 PASS. Controlled Windows ablation run 48359627467 PASS.
* Full actual CPU fixture comparison: run 48359627467 reached actual model launch but failed on relative child working directory. Fix f615a80 and locally passing targeted regression 7f4f247. Corrected lab run 48360783588 and required checks 48360756249 started; actual full geometry is not yet qualified. Private real-photo and GPU qualification remain open.

## Reproduce

From repository root, use the existing desktop asset setup and pinned XP runtime. CPU is the default when CUDA is unavailable. To use an independently provisioned compatible CUDA Python environment, set HUMAN3D_URP_PYTHON to its absolute Python executable path; do not replace the legacy CPU environment. Explicit GPU requires actual CUDA support. Respect upstream PIFuHD license.

```powershell
$env:PYTHONPATH = "src"
python tools/qualify_urp_native.py --runtime local-data/xp --photo local-data/xp/smoke-target.png --output qualification/urp-native --grid 128 --device CPU
python tools/qualify_urp_full.py --runtime local-data/xp --assets local-data/m7-runtime --photo local-data/xp/smoke-target.png --output qualification/urp-full --grid 128 --device CPU --legacy --legacy-grid 128
```

Use new output directories and actual installed asset paths. The controlled implicit/hybrid comparison needs scikit-image (available in the existing XP model interpreter). B02 needs Blender. B01/B02/B03 failures are recorded as unavailable, not fabricated scores.

Desktop: use Generate Unified 3D with target and selected supporting views, AUTO/CPU/GPU and URP grid setting. Native and final artifacts are independently selectable; export full resolution. Inspect the run manifest and numerical checkpoints before drawing conclusions about anatomical quality. Region checkpoint exporter accepts project and run ID.

## Remaining limits

Real-photo anatomical quality, high-resolution runtime/memory performance, actual articulated support-to-native geometry transfer, backside normal use and GPU hardware remain unqualified. The prior is image-adapted, not measured individual anatomy. A failed prior fit can still produce an experimental photo/native result, explicitly marked partial. No runtime anatomical quality gate is introduced. Existing pipeline behavior is not replaced.


## Real-photo audit and priority revision

First user Windows CPU run 0a7050c5: grid 1024, 756438 vertices / 1512872 triangles, 255.892 s total, native silhouette IoU 0.8896064, final 0.9554282; not a 3D quality pass. The report exposed missing/misclassified arm regions, six saturated 0.5 morph controls, negligible angular energy relative to positional terms, and one static correspondence solve. The P0-P2 revision implements the architecture checkpoint above; controlled regression and actual CPU fixture qualification are distinct from a new private real-photo test. A rear normal calibration may remain ambiguous: this is reported, not silently treated as a measured rear photograph.


### Priority revision controlled qualification

* Run 48364797693, commit 1d8bbae: Ubuntu foundation 213 tests PASS, including six new priority regressions. Windows source tests also reached wheel build. Earlier commit 6cb4b60 had 207 source tests PASS but its Windows installed-wheel test exposed the short/long temporary directory alias mismatch; fixed in 33225dd (normalize both paths).
* Windows actual CPU lab run 48364945390, code 1d8bbae: 213 regression tests, controlled experiment, real PIFuHD grid 128, OBJ/USD/USDZ export PASS. Native 21372 vertices / 42740 triangles, final same topology, target mask IoU .5316221223 -> .6022525193, 42.8304 s. Front 3751 and rear 3493 normal observations admitted; held-out native compatibility cosine .8813261 and .8972481, identity channel/raster convention in this fixture. Four outer iterations, inner linear solves converged, outer tolerance not reached. **The actual prior was unavailable** because the clean installer only provisioned pose assets. This is a partial execution, not full anatomical qualification. Setup now provisions the minimal verified prior by default; full historical assets remain optional.
* Analytic fixture (two ellipsoidal components, not human truth): 2212 vertices / 4416 triangles, native -> final sampled vertex RMS .04555704 -> .02650056 candidate-to-truth; .04683157 -> .02695075 truth-to-candidate; silhouette IoU .78818819 -> .94904905; two components retained. This qualifies the controlled geometry behavior only. Latest source extends independent prior morph range and uses matched outer-loop ablations; a separate lab verification is required for those exact changes.


## Superseding structural recovery revision
The second user real-photo result did not demonstrate a visual quality improvement. The generic skin fitting path is removed from URP. AGE scaffold/atlas construction is reused, and the surface correction is localized. Earlier numerical qualification applies only to its stated revision; do not treat it as qualification of this revision. Tests use actual bundled atlas geometry with a synthetic torso, verify no generic surface attraction, fixed protected vertices, radial corroboration and replay. No new anatomical assets were acquired. Actual CPU and private-photo tests remain necessary.


## Multiview recovery
The user observed that the added rear photograph did not contribute to URP-AGE-structural-local-v1. That implementation performed target-only geometry reconstruction. URP-AGE-multiview-v1 reconstructs each included source and transfers front-visible independent source geometry in compatible pose domains. Tests include a proper 180 degree rear registration, visible rear-depth observations and no support attraction of target front. The previous foundation suite passed; the Windows real-model lab run stopped on a legacy desktop test timeout/file-lock error before actual model qualification. New revision qualification is pending; direct articulated transfer remains unqualified.


## Regional recovery qualification
The user reported that useful independent surfaces had disappeared from URP. No legacy geometric engine source was removed; the URP path omitted its chart generator. Restore actual postXP chart generation and explicit assembly, retain independent surfaces even if registration/cut fails, and distinguish solver qualification from assembled geometry. Last preceding multiview foundation revision bd1396d passed both platforms. Revision 03ce483 passed Ubuntu and Windows source tests; Windows clean-wheel legacy postXP desktop test failed on a publication file lock/timeout. Do not equate any previous numerical result with real-photo quality. The new mixed-geometry path requires its own controlled and empirical qualification.

The controlled regional recovery test injects deterministic native surfaces, normals and pose only, and executes the original chart solver and actual cut/stitch path end to end. It checks exact source chart equality against the standalone legacy solver, actual inserted face provenance, preservation of independent charts, separate native fusion and independent rear photo triangle insertion. A Windows-specific bounded retry for transient atomic-publication sharing violations and worker-safe fixture timeout cleanup addresses the observed previous clean-install failure. This does not change legacy chart algorithms.
