# Generate Experimental XP HighPoly

**Baseline** `c40351967083bf4d2a85c5afea8da084294dad4c` on `development/m8-regional-xp`. The desktop action uses the local CPU XP model and the original selected photograph. It runs independently of MakeHuman assets. Previous procedural results and reconstruction actions remain accessible through their existing paths.

## Run on Windows

From a clean checkout after the standard desktop setup, run the XP setup once if the XP CPU runtime is missing. Review [the XP model terms](M7_XP_BACKENDS.md) before installing that runtime.

```powershell
git switch development/m8-regional-xp
git pull --ff-only origin development/m8-regional-xp
$env:PYTHONPATH = "$PWD/src"
& .\.venv\Scripts\python.exe tools/setup_xp.py --accept-noncommercial
.\Launch-Human3D.cmd
```

Open **Diagnostics & Settings** and select **HighPoly grid**. Import and select the photograph, then use **Generate Experimental XP**. The result list shows stage, grid, target and attempt ID. Select a stage to inspect and export it as triangular OBJ or USD. **Display proxy** only changes the viewport. **Native detail** draws the complete stored mesh asynchronously. Blender OBJ import uses Forward **−Z** and Up **Y**. USD carries the Y-up declaration and a polygon mesh with subdivision disabled.

Raw, Repaired, Anatomical and Refined stages each commit to a separate directory. A stage can be exported as soon as it appears, including during processing. Parent IDs identify the actual predecessor even when an optional stage was skipped. Cancellation and failures retain stages already published. Partial evidence and optional failures appear in the diagnostics.

## Settings

**HighPoly options** accepts JSON overrides. The default grid is 512. The 128, 256, 512 and 1024 choices select the extraction grid, independent of the model's 512 and 1024 pixel tensors.

| Setting | Default | Effect |
|---|---:|---|
| `coarse`, `tolerance`, `margin` | `64`, `0.05`, `0.05` | Initial power-of-two grid and adaptive field thresholds. Set tolerance to zero to query the interior grid densely. |
| `batch`, `threads` | `0`, `0` | Automatic memory-based query batch and available logical CPUs. Positive overrides select explicit values. Use `{"batch":8192,"threads":6}` with the defaults above for the historical experiment settings. |
| `confidence`, `ambiguity_margin` | `0.60`, `0.15` | Detector confidence floor and score gap used to flag ambiguous detections. |
| `subject_index`, `crop`, `mask` | `null` | Zero-based detector preference, explicit source-image `[left, top, right, bottom]` crop or path to an oriented mask with the original dimensions. A crop can be combined with a mask. |
| `mask_threshold`, `padding`, `detector_size` | `0.50`, `0.16`, `1024` | Mask evidence threshold, proportional square padding and detector working size. |
| `unmasked_fallback` | `false` | Use the full image when no subject is detected. An ambiguous detection still requires a selection, crop or mask. |
| `repair`, `anatomy`, `refine` | `true` | Enable the respective stages. |
| `repair_connectivity`, `repair_denoise`, `repair_self_intersections` | `true`, `true`, `false` | Independent connectivity repair, local denoising and optional triangle-contact scan. The scan can be expensive at 1024. |
| `repair_strength`, `anatomy_strength`, `photo_strength` | `0.55`, `0.65`, `0.65` | Correction strengths. |
| `deformation_sweeps`, `photo_solver_tolerance`, `photo_solver_iterations` | `8`, `1e-5`, `null` | Numerical step reduction and optional solver controls. |
| `photo_raster`, `normal_fov` | `768`, `45` | Working-raster maximum size and assumed crop field of view for DSINE. |

The full original is preserved. Masking and model-specific resizing apply to model inputs. Optional landmark, depth and normal inference uses unmasked RGB and independent confidence or visibility conditioning. The pinned XP setup validates weights. Raw cache identity captures the photograph digest, optional mask digest, inference implementation, model identities, supported runtime packages and effective inference settings. Raw cache files are hash-checked before reuse.

## Optional photographic models

Put the verified MediaPipe model `pose.task` in the XP runtime or use the normal desktop pose model. See [the existing pose manifest](manifests/m7-pose-model.json). The anatomy stage records a partial result if landmarks cannot be matched to the chosen subject.

Depth Anything V2 Small uses the [G5 ONNX checkpoint](https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/4472b7362082/onnx/model.onnx) as `g5-depth.onnx` in the XP runtime. Install CPU `onnxruntime` in the desktop Python environment.

DSINE uses the [G5 normal checkpoint](https://huggingface.co/camenduru/DSINE/resolve/eb7c7991e19351cef4ead99811fc1117595b6bff/dsine.pt) as `g5-dsine.pt`. If you accept the [DSINE source terms](https://github.com/baegwangbin/DSINE/blob/ef0c2afa32b4dd19cb8ca4567c652802cd92591c/LICENSE), put that revision of the source at `dsine/` in the XP runtime and install `geffnet==1.0.2` in XP's isolated Python. Checkpoints and source stay local. The adapters validate pinned weights and run on CPU. When an optional predictor fails or is absent, its status appears in diagnostics and the available evidence still drives refinement.

## Remaining constraints

| Type | Disposition |
|---|---|
| Technical invariants | Pinned model tensors, normalized XP coordinates, foreground isovalue 0.5 and upstream open-grid boundary. The native marching-cubes arrays are saved in full. An exportable copy requires finite vertices and valid indices. OBJ numeric serialization and USD's standard float points and signed-integer indices are format requirements. |
| Algorithm parameters | The coarse field approximation can miss isolated changes between queries. Processing uses local mesh operations, landmark-centered regional profiles and the native orthographic crop. The depth fit is relative, normals assume a camera field of view, and projection evidence describes the visible surface. Backtracking reduces unstable proposed steps. |
| Removed restrictions | HighPoly bypasses fixed 128 resolution, the inference timeout, the fixed CPU thread cap, pre-inference photo thumbnailing, exactly-one-person admission, forced largest component, global Taubin smoothing, low-density lofts, rigging and quality-based publication checks. |
| Resource constraints | 1024 requires roughly 4 GiB temporary disk for the field plus working memory and artifacts. Disk and RAM are checked and query batches may shrink after allocation errors. The requested grid stays fixed. The viewport defaults to an explicitly identified proxy when the stored mesh is dense. |
| Repair limitations | Exact degenerates and duplicate faces can be removed in Repaired. Detached components and holes are retained. The scan reports transverse contacts when enabled. Projected gap candidates are ambiguous. This workflow does not automatically separate fused parts, close unobserved holes or remesh anatomical regions. |
| Project Lead review | Inspect the regional corrections, the assumed native camera and the balance between silhouette, landmarks, inverse depth and normals. Diagnostic residuals and orientation warnings do not determine whether a stage is exportable or whether the shape is satisfactory. |
