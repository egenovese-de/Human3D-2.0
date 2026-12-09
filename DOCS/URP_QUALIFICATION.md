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
