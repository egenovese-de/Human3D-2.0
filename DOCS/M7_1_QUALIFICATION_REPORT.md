# M7.1 qualification report — interim gate

Baseline: `2a91df9f8dcab0279981e90a2a77c7ce7976bea9`.
Latest implementation candidate: `40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87`.
Status: **qualification open**. CI must be evaluated against the implementation SHA; documentation-only changes do not change its execution code.

## Observed CI

| Revision | Run | Disposition |
|---|---|---|
| f8d402fafee27cd2a8b398b8c90ae97e86ff35b2 | [46283561737](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46283561737) | PASS on Windows and Ubuntu, including Windows setup and Blender roundtrip |
| 62dd42e1f15d87ec431b54d2825ea9c2f189c7a4 | [46284013720](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284013720) | FAIL: misplaced checkpoint caused NameError in Engine A |
| 5b633ee973170d1b8dbc4b13f6f0cce823d70db3 | [46284279954](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284279954) | FAIL: prior regression not yet corrected |
| 00669fc56677587f505e29932b5f4f3910128216 | [46284515847](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284515847) | Cancelled by newer revision; scope correction committed |
| df4de310707cceafc63cf41f68db9afbce1ddd20 | [46284634704](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284634704) | Linux empirical desktop step passed, paired benchmark running; Windows empirical step running at review |
| 40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87 | [46284859266](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859266) | Candidate empirical, paired benchmark, DPI, Windows upgrade and Blender qualification in progress |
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
