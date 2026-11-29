# M7.1 qualification report — reviewed candidate

Baseline: `2a91df9f8dcab0279981e90a2a77c7ce7976bea9`.
Latest implementation candidate: `40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87`.
Status: **functional CI PASS; overall acceptance OPEN due to performance and residual test coverage**. CI is evaluated against the implementation SHA; documentation-only changes do not change execution code.

## Observed CI

| Revision | Run | Disposition |
|---|---|---|
| f8d402fafee27cd2a8b398b8c90ae97e86ff35b2 | [46283561737](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46283561737) | PASS on Windows and Ubuntu, including Windows setup and Blender roundtrip |
| 62dd42e1f15d87ec431b54d2825ea9c2f189c7a4 | [46284013720](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284013720) | FAIL: misplaced checkpoint caused NameError in Engine A |
| 5b633ee973170d1b8dbc4b13f6f0cce823d70db3 | [46284279954](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284279954) | FAIL: prior regression not yet corrected |
| 00669fc56677587f505e29932b5f4f3910128216 | [46284515847](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284515847) | Cancelled by newer revision; scope correction committed |
| df4de310707cceafc63cf41f68db9afbce1ddd20 | [46284634704](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284634704) | PASS on both runners, including paired benchmark |
| 40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87 | [46284859266](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859266) | PASS on both runners: empirical, paired benchmark, DPI, Windows upgrade and Blender |
| 40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87 | [46284859231](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859231) | PASS: Windows and Ubuntu 98/98; Windows clean wheel install and second 98/98; security/release boundary passed |

The root cause was a checkpoint call inserted in the scorer outside the scope of the checkpoint callback. The offending call was removed; checkpoints inside the actual optimization and refinement loops remain. The earlier green result must not be represented as qualification of the final implementation.

## Executed earlier revision: synthetic scenario wall time (seconds)

| Scenario | Windows | Linux |
|---|---:|---:|
| Single frontal | 38.20 | 42.27 |
| Multiple complementary references | 55.37 | 58.30 |
| Changed target A | 8.04 | 7.64 |
| Engine B | 20.74 | 18.97 |
| Changed target B | 7.61 | 7.60 |
| Cancel | 0.61 | 0.59 |
| Retry | 7.71 | 8.07 |
| Unsupported target with usable references | 50.63 | 55.18 |
| Unavailable optional garment | 1.92 | 1.67 |

These are actual CI log observations from f8d402f. They do not establish the requested before/after overhead or physical laptop performance. The candidate workflow runs the pinned baseline on the same runner using identical fixture hashes, interpreter/dependency set, runtime assets and scenario sequence, and writes `performance-comparison.json`. No paired measurement is claimed until produced and inspected.

## Artifacts and screenshots

Earlier qualified revision artifacts: [Windows](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46283561737/artifacts/15319855096) and [Linux](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46283561737/artifacts/15319217224). These contain actual Qt screenshots and the Windows artifact includes the source distribution. They are not evidence of the later revision.

The candidate harness captures real Qt windows during first startup, setup required, asset provisioning, empty project, import/target selection, processing, provisional geometry, completed/export-ready, cancellation/retry, failure and advanced settings. It additionally exercises verified repair, blocked-URL offline readiness, high-DPI startup/resize and native Windows upgrade. The exact output must be reviewed from the candidate run artifact; screenshot scripts alone are not screenshots.

## Remaining acceptance

The final CI statuses, artifact contents, paired performance figures, DPI and upgrade outputs, and any failures must be reviewed before declaring all tasks DONE. No physical Windows 11 or real-photograph result is claimed.

## Confirmed candidate foundation gate

Required Checks run 46284859231 completed successfully. Windows: 98 tests in 11.226 s; native clean-wheel smoke PASS and the second full regression run passed 98 tests in 7.973 s. Linux: 98 tests in 3.256 s. Both runner jobs reported two internally matching wheel builds; the platform jobs reported different wheel SHA-256 values, so cross-runner bitwise identity is not claimed. The security and release-boundary job passed. The Windows runner is Windows Server, not a Windows 11 client.

The downloaded earlier Windows artifact was inspected. It contains real provisional, processing and final Qt screenshots, session JSON, the source ZIP and Blender roundtrip JSON. Its cumulative application peak RSS was 649.64 MiB. Blender 4.5.3 imported three representative assets with 13,380 vertices, 13,378 faces, one UV layer and 163 bones; the rig deformation and editable save/reopen checks passed. These observations refer to f8d402f, not the current candidate.

## Final candidate evidence review

Both final artifact ZIPs were downloaded and passed ZIP integrity checks. Each contains 21 actual desktop scenario screenshots plus a high-DPI screenshot. The Windows archive includes the exact nested distribution ZIP `Human3D-0.3.0a8-windows-40a47ab9c9d2.zip`, SHA-256 `a3c4660ddf11db0e7ce48faaff2434ee7091a899e90e35a595a744f81a14bb27`.

| Gate | Windows | Ubuntu |
|---|---|---|
| Synthetic Qt scenario suite | PASS | PASS |
| Missing/corrupt resources | PASS | PASS |
| Verified repair | PASS | PASS |
| Offline readiness with urlopen blocked | PASS | PASS |
| Blank-only reconstruction failure correctly handled | PASS | PASS |
| Paired benchmark execution | PASS | PASS |
| High-DPI smoke (150%) | PASS | PASS |
| Native ZIP setup/launch and upgrade | PASS | N/A |
| Blender 4.5.3 roundtrip | PASS | N/A |

Upgrade JSON confirms project, virtual environment and pose resource preserved. Windows Blender JSON records three assets (canonical, Engine A target, Engine B target), each 13,380 vertices, 13,378 faces, one UV layer, 163 bones, one loaded texture and editable save/reopen. This is structural/interoperability evidence, not anatomical accuracy.

### Paired performance: baseline to candidate (seconds)

| Scenario | Windows M7 | Windows M7.1 | Delta | Ubuntu M7 | Ubuntu M7.1 | Delta |
|---|---:|---:|---:|---:|---:|---:|
| Single frontal | 62.17 | 68.20 | +9.7% | 49.31 | 55.72 | +13.0% |
| Multiple complementary references | 92.99 | 101.23 | +8.9% | 76.94 | 81.31 | +5.7% |
| Changed target A | 15.56 | 20.05 | +28.8% | 9.55 | 10.70 | +12.1% |
| Engine B | 32.36 | 40.67 | +25.7% | 23.88 | 27.17 | +13.8% |
| Changed target B | 15.76 | 21.53 | +36.5% | 9.50 | 10.49 | +10.4% |
| Cancellation | 0.16 | 1.20 | +1.04 s | 0.44 | 0.75 | +0.32 s |
| Retry | 15.66 | 21.28 | +35.9% | 8.49 | 11.18 | +31.7% |
| Unsupported target | 84.01 | 89.20 | +6.2% | 70.97 | 73.24 | +3.2% |
| Unavailable garment | 2.23 | 3.01 | +35.0% | 1.87 | 2.42 | +29.4% |

Startup-to-ready measurements: Windows 0.203 -> 0.878 s; Ubuntu 0.110 -> 0.964 s (candidate includes readiness checking, unlike baseline). End-of-session cumulative peak RSS: Windows 614,035,456 -> 609,988,608 bytes; Ubuntu 910,561,280 -> 897,208,320 bytes. Individual early-stage memory increased, but no material cumulative peak growth observed in this pair.

The intermediate paired run also shows Windows +23.4% target switch A and +42.7% target switch B. Thus the slowdown is not dismissed as a single observation. The benchmark always ran candidate before baseline, and the same runner does not eliminate scheduling/load effects; this is not isolated causal attribution. Stage timing differences concentrate in fitting and appearance baking. Additional profiling should isolate repeated software viewport repaint, progress updates/layout and CPU contention; these are hypotheses, not established causes. A counterbalanced repeat with viewport caching/throttling is an appropriate next experiment. No threshold was supplied, and a 25–36% slowdown is sufficiently material that the performance gate is left OPEN.

### Decision

Candidate 0.3.0a8 is suitable for functional empirical testing on the lead's workstation, with the above caveat. The full backlog is not closed: see updated task-level acceptance and residual coverage. No geometry algorithm changes or automatic merge. The exact application build remains pinned to `40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87`.

## Residual optimization checkpoint — a64089b9b4fc83408565cdb75462930e260aad20

The previous paired CI exposed material slowdown (up to +36.5% in final Windows cached-target B). The optimized candidate caches immutable viewport frames keyed by viewport dimensions, device pixel ratio, camera, mode and geometry identity. It vectorizes screen projection, retains stable depth ordering, avoids redundant face-to-dictionary conversion, throttles clock/monitor updates, and records viewport requests, actual renders, cache hits, render duration and GUI timer gaps. No anatomical fitting, rig, topology or USD export code changed; the reconstruction diff is diagnostic only. Atomic verified native-member publication and explicit export summary, warning transitions and native toolbar icons address residual UX tasks.

| Verified test | Windows | Ubuntu |
|---|---|---|
| Regression | 103/103 (12.841 s) | 103/103 (3.893 s) |
| Clean installed wheel native smoke and regression | PASS; 103/103 (8.572 s) | N/A |
| Interrupted download preserves old asset and retries | PASS | PASS |
| Bad digest never replaces destination | PASS | PASS |
| Conservative activity classification | PASS | PASS |
| Warning survives inclusion | PASS | PASS |
| Actual Qt camera interaction and cache invalidation | PASS | PASS |
| Actual Qt synthetic reference scenario step | PASS | PASS |

Required Checks: [46287151680](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46287151680). Empirical CI: [46287151686](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46287151686). At this checkpoint the new benchmark is running on both runners. No new performance delta, final artifact, high-DPI, upgrade or Blender pass is claimed until the relevant steps and outputs are reviewed. A separate local NumPy controlled comparison of 13,378 quads gave maximum screen-coordinate difference 1.137e-13 pixels and identical stable order for tied body/garment depths. This is a projection arithmetic control, not a physical-workstation benchmark.

The shared benchmark compares M7, prior M7.1, and optimized M7.1 twice on each runner using identical harness, fixture files, interpreter, assets and scenario sequence; order is reversed within each runner. Report wall/worker times, GUI timer gaps, peak process memory, and rendering counters. The engineering time budget is provisional (10%/1s full reconstruction, 15%/1s cached target); it is not an approved SLA. Review memory separately against a proposed non-material growth threshold of max(32 MiB, 10% of baseline peak RSS). Timing measurements do not eliminate runner scheduling variability. Final acceptance remains OPEN pending the comparative evidence and final delivery gates.
