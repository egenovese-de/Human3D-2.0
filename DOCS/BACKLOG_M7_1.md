# M7.1 — Desktop UX/UI & Runtime Feedback Improvements

Baseline: `2a91df9f8dcab0279981e90a2a77c7ce7976bea9` (0.3.0a7).
Functionally qualified candidate: `40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87` (0.3.0a8).
Previous regression and empirical delivery CI: **PASS**. Optimized candidate `a64089b9b4fc83408565cdb75462930e260aad20`: foundation and empirical GUI scenario step **PASS**; final acceptance **OPEN — comparative benchmark and remaining delivery evidence**.

| ID | Task | Status / evidence |
|---|---|---|
| M7.1-001 | Runtime readiness | DONE — startup, missing/corrupt assets, offline readiness and Generate gating passed |
| M7.1-002 | Integrated setup and repair | DONE — real verified repair and offline reuse passed on optimized Windows/Linux; controlled interrupted-download, integrity rejection and retry tests passed |
| M7.1-003 | Execution state machine | DONE — controlled lifecycle and actual GUI scenario tests passed |
| M7.1-004 | Structured progress events | PARTIAL — structured progress regression and optimized presentation passed; counterbalanced performance gate pending |
| M7.1-005 | Overall and stage progress | DONE — actual mandatory milestones and photograph counts verified; no fabricated ETA |
| M7.1-006 | Per-photograph status | DONE — persisted warning transitions and limited-region/exclusion explanations; warning preservation and actual GUI scenarios passed |
| M7.1-007 | Progressive viewport | DONE — provisional geometry captured during actual processing; final geometry remains separate |
| M7.1-008 | Current and historical results | DONE — stale/current export gating and preservation tested |
| M7.1-009 | Runtime monitoring | DONE — process CPU/RSS and system RAM displayed; CPU-only scope |
| M7.1-010 | Responsiveness and stall detection | PARTIAL — controlled activity classification and reconstruction worker lifecycle passed; GUI timer-gap evidence awaiting artifacts |
| M7.1-011 | Cancellation and recovery | DONE — controlled cancellation, atomic cleanup, preservation and retry passed |
| M7.1-012 | User-oriented errors | DONE — adverse synthetic case and controlled failure passed; unknown causes use generic fallback |
| M7.1-013 | Desktop layout | PARTIAL — native toolbar icons and GUI layout scenario passed; optimized high-DPI evidence pending |
| M7.1-014 | Viewport interaction and comparison | DONE — real GUI canonical/target, clay/textured/comparison and controlled orbit, pan, zoom, reset, mode/garment/resize cache invalidation tests passed |
| M7.1-015 | Advanced settings | DONE — collapsed settings, persistence, engine selector and evidence access exercised |
| M7.1-016 | Execution summary | DONE — explicit current/historical/unavailable export summary checked by real GUI scenarios; failure explanation and stage durations retained |
| M7.1-017 | Automated qualification | PARTIAL — 103/103 regression tests on both systems, clean Windows wheel regression, actual GUI scenarios passed; optimized high-DPI and benchmark pending |
| M7.1-018 | Windows delivery | DONE — exact candidate ZIP, setup/launch, upgrade, offline readiness and Blender passed |

Totals: 14 DONE, 4 PARTIAL. No claim of full M7.1 acceptance.
Physical Windows 11 client/real-photo testing remains outside the automated backlog. No automatic merge.

## Verified gates and evidence
- [Final empirical CI 46284859266](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859266): PASS Windows and Ubuntu.
- [Required checks 46284859231](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859231): PASS 98/98 each; clean Windows wheel install and repeat regression PASS.
- [Intermediate paired qualification 46284634704](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284634704): PASS; also observed slowdown.
- [Windows artifact](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859266/artifacts/15319854185).
- [Linux artifact](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859266/artifacts/15319133976).

The paired performance measurements are not acceptance of the non-material-overhead requirement. Windows target-switch and Engine B timings increased substantially; investigation and repeat qualification remain required. See [qualification report](M7_1_QUALIFICATION_REPORT.md).

## Residual remediation submitted

Bounded UI refresh, viewport frame caching, vectorized projection presentation, atomic native asset writes, per-photo warning transitions, explicit export availability, native icon set and targeted regression tests. All residual task closures await qualification and review, particularly the comparative performance gate.

### Benchmark acceptance protocol

The new shared harness uses the same interpreter, photos, assets, Qt event pump and workload across M7, prior M7.1, and optimized M7.1. Each runner executes all three twice in reverse order. It records wall/worker time, stage metrics, peak RSS, UI timer gaps and viewport cache counts. Proposed engineering budget (not an approved SLA): full reconstruction <=10% or 1s over M7, cached target <=15% or 1s (larger allowance). Failing this budget leaves acceptance OPEN even if CI succeeds. No physical Windows 11 performance inference.

## Optimized candidate qualification checkpoint

- [Required Checks 46287151680](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46287151680): all jobs PASS, 103/103 tests on Windows and Ubuntu; clean Windows wheel runtime and second 103/103 suite PASS; security/release boundary PASS.
- [Empirical desktop 46287151686](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46287151686): actual Qt synthetic scenario steps PASS on both runners. Three-revision counterbalanced benchmark in progress. Final artifacts, DPI, upgrade and Blender requalification pending; do not promote the optimized build yet.
- Exact application candidate: `a64089b9b4fc83408565cdb75462930e260aad20`. Earlier functionally qualified `40a47ab` remains available.
