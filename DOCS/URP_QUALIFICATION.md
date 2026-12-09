# URP qualification

## Controlled checkpoint 311522c

Required checks run 48346185981: Ubuntu foundation PASS (197 tests, 7 URP
tests passed); Windows foundation PASS (197 tests, 7 URP tests passed);
security scan and required summary PASS. These are controlled
fixture tests and do not load PIFuHD model weights. The initial standalone
workflow and a later optional actual-model job both failed before scheduling
any jobs; the established Required checks workflow has been restored.
The later runtime telemetry and parity harness commits are not covered by
that completed run; run 48347078486 for ee29fbb is still in progress.

## Runtime checkpoint

The URP-native worker executes common CPU/CUDA model encoding and queries,
CPU segmentation and CPU field extraction. Device selection is probed in
the actual model interpreter; there is no silent fallback after a CUDA
execution failure. Existing CPU XP runtime remains the default. To use
a separate CUDA-enabled Python environment with compatible Torch,
Torchvision and XP image dependencies, set HUMAN3D_URP_PYTHON to its
absolute Python executable path before launching the desktop application.
Do not replace the legacy CPU environment. The existing pinned PIFuHD
assets and license terms still apply. CUDA hardware and PyTorch kernel
compatibility must be tested on the actual device.

```powershell
python tools/qualify_urp_native.py --runtime local-data/xp --photo local-data/xp/smoke-target.png --output qualification/urp-cpu --grid 128 --device CPU
```

Use a new output directory, and use GPU with a separately provisioned
CUDA-enabled interpreter only when hardware is available. The comparison
runs both actual model paths, not a mock. It has not been executed here.
Private photographs, model weights, a usable local checkout and GPU
hardware are unavailable to the connector execution environment. Stage 02
still lacks distinct photographic evidence and supporting-view extraction;
Stages 04–08 remain unimplemented. No geometric improvement is claimed.

## URP2 / initial URP3 checkpoint

Required checks run 48347078486 for ee29fbb completed successfully.
Source-frame pose and mask evidence are now integrated; URP2 tests are
in run 48352801927 (f4b0bac). At the observed checkpoint Ubuntu unittest
step passed and Windows tests were running. Local controlled SciPy camera
solver results are recorded in URP_EXPERIMENTS.md. Registration remains
provisional and unqualified against real images; support-to-native geometry
transfer is disabled. MediaPipe worker model reuse across uncached photos,
actual PIFuHD parity, visibility and articulated pose registration are open.
