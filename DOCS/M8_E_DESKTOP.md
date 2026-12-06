# M8-E experimental desktop delivery

**Generate Experimental** uses the selected photograph. It validates and reuses a digest-verified local XP result, or starts PIFuHD on CPU when a compatible result is unavailable. The project still offers Generate 3D, Generate XP and Generate Hybrid as separate actions. M8-E uses the M8-R screened sparse surface-anchor solver.

The Photo–XP registration uses the verified crop transform, the estimated camera and pose, and a torso depth anchor. Visible MediaPipe points and XP-local depth help define the source guides before matching. The fitting stage recomputes correspondence on actual triangles in both directions. It uses barycentric anchors, anatomical overlap, reciprocal and normal checks, area weights, robust residuals, and decreasing sparse regularization. It preserves low-confidence extremities, retracts conflicting updates locally, and keeps the best structural state. A pose-conditioned displacement is transferred into canonical coordinates through the skin matrices. This is an experimental shape-and-pose separation with estimated scale. Locator extrapolation is bounded by the local observed surface displacement envelope.

Open sections can lack reliable compartment measurements. The fitting reports these as unavailable and stores accepted section changes in template units. The acceptance residual is a fixed-sample robust XP surface residual, not ground-truth error. Inherited contact pairs are separated from new measured intersections. The application rejects candidates with new transverse crossings or normal reversals relative to the starting canonical and target representations. Large pose errors and unreliable XP depth still limit transfer.

## Inspect and export

Use **Import Photos**, select the target, and choose **Generate Experimental**. The viewport and inspection menu show the raw XP, registered XP, initial template and accepted previews. The progress panel reports XP completion, the current iteration, residual, coverage, section changes and validity. When available, select **Canonical** or **Target Pose** to enable **Export 3D**. **Export Evidence** bundles the hash-checked XP, registration, correspondence, optimization and USD artifacts. The original photograph is optional. Cancellation after a structurally valid update retains the accepted result and labels it partial. Cancellation before an accepted update retains available diagnostics without publishing a rigged result. A change to the target or photo set invalidates the attempt.

Supported mode is single-target. Multi-view evidence fusion and pause/resume are deferred. R2, R3, R4, and original G1–G4 retain the prior qualification status. A successful experimental publication is independent of those gates.

## Update the existing Windows worktree

Run in the VS Code PowerShell terminal. The worktree remains detached and existing runtime assets, XP environment, weights and project caches remain in place. The explicit source path prevents an older installed application package from shadowing the checkout.

```powershell
Set-Location 'C:\Users\Asus\Documents\GitHub\Human3D-M8'
git fetch origin development/m8-regional-xp
git switch --detach FETCH_HEAD
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
$env:HUMAN3D_ROOT = (Get-Location).Path
$env:HUMAN3D_REVISION = (git rev-parse HEAD).Trim()
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
& .\.venv\Scripts\python.exe -m human3d.empirical_desktop
```

The diagnostic metadata records the application revision. Keep any existing `HUMAN3D_XP_HOME` override if that is how this worktree locates its XP runtime.

## Reproduce the qualification

```bash
export QT_QPA_PLATFORM=offscreen PYTHONPATH=src OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
python tools/xp1/qualify_regional_desktop.py runtime xp evidence/fixtures/heavy-front/target.png \
  qualification "$(git rev-parse HEAD)" --archive-case evidence/fixtures/heavy-front
```

The archived lane verifies the photo digest, XP OBJ hash and backend provenance before exposing the same cached mesh to the real application action. Omit `--archive-case` with an existing installed local XP runtime to exercise fresh inference. Add `--cancel-after-fit` to exercise recovery after an accepted preview. The runner imports the photograph, invokes the actual Qt action, observes published previews, exports the currently selected representation through the UI and verifies the evidence archive. The only dialog substitution supplies the export destination.

## Observed end-to-end results

The Linux application executed the actual action with locally verified archived PIFuHD meshes on two photographic fixtures. Both published canonical and target representations after two accepted deformation iterations. The initial template, historical Hybrid and M8-E were evaluated in target pose against the same registered XP source using 12,000 area-weighted symmetric triangle-BVH samples. All error values are relative to initial height.

| Fixture | Initial mean / P95 | Legacy Hybrid mean / P95 | M8-E mean / P95 | Desktop time | Sampled app RSS peak |
| --- | ---: | ---: | ---: | ---: | ---: |
| heavy-front | 3.14% / 6.84% | 2.75% / 7.38% | 2.15% / 5.42% | 115.1 s | 736 MiB |
| female-front | 3.17% / 6.82% | 2.59% / 6.73% | 2.62% / 5.72% | 143.7 s | 744 MiB |

These figures measure agreement with XP geometry. They do not measure independently verified anatomical dimensions. On female-front, M8-E lowers the tail error while Hybrid has a slightly lower mean. Both M8-E runs introduced zero measured transverse crossing pairs and zero triangle reversals. Inherited neutral/target pairs were 56/56 for heavy-front and 56/57 for female-front. Bounds on locator extrapolation narrowed an earlier large internal locator displacement without limiting the body surface to an arbitrary small deformation.

The Qt cancellation run stopped on the first accepted heavy-front update, retained a partial result and exported USD and evidence in 31.4 seconds at 702 MiB sampled app RSS. Blender 4.5.3 imported the canonical and target USDs from both completed cases, deformed the body through the armature and reopened the edited file. The USD validation checked 13,380 body vertices, 13,378 body faces, 53,512 indexed UV corners and the 163-joint hierarchy with unchanged skin associations.

The Linux suite passed 123 tests. Windows Server 2022 CI is separate from target-workstation execution. [Cross-platform regressions](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47666495195) · [Windows desktop, CPU XP and Blender workflow](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47666495173)
