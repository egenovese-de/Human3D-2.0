# M7.1 — Desktop UX/UI & Runtime Feedback Improvements

Baseline: `2a91df9f8dcab0279981e90a2a77c7ce7976bea9` (0.3.0a7).
Functionally qualified candidate: `40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87` (0.3.0a8).
Regression and empirical delivery CI: **PASS**. Overall acceptance: **OPEN — performance and residual coverage**.

| ID | Task | Status / evidence |
|---|---|---|
| M7.1-001 | Runtime readiness | DONE — startup, missing/corrupt assets, offline readiness and Generate gating passed |
| M7.1-002 | Integrated setup and repair | PARTIAL — actual repair/reuse passed; interrupted download and retry coverage incomplete |
| M7.1-003 | Execution state machine | DONE — controlled lifecycle and actual GUI scenario tests passed |
| M7.1-004 | Structured progress events | PARTIAL — events tested; measurable performance overhead remains |
| M7.1-005 | Overall and stage progress | DONE — actual mandatory milestones and photograph counts verified; no fabricated ETA |
| M7.1-006 | Per-photograph status | PARTIAL — persisted transitions and inclusion/exclusion verified; separate Warning status and partial-usability explanations incomplete |
| M7.1-007 | Progressive viewport | DONE — provisional geometry captured during actual processing; final geometry remains separate |
| M7.1-008 | Current and historical results | DONE — stale/current export gating and preservation tested |
| M7.1-009 | Runtime monitoring | DONE — process CPU/RSS and system RAM displayed; CPU-only scope |
| M7.1-010 | Responsiveness and stall detection | PARTIAL — GUI event-loop and checkpoint tests passed; responsiveness per expensive stage and suspected-stall scenario coverage incomplete |
| M7.1-011 | Cancellation and recovery | DONE — controlled cancellation, atomic cleanup, preservation and retry passed |
| M7.1-012 | User-oriented errors | DONE — adverse synthetic case and controlled failure passed; unknown causes use generic fallback |
| M7.1-013 | Desktop layout | PARTIAL — actual screenshots, hierarchy and 150% DPI passed; icon consistency and broader visual polish not exhaustively qualified |
| M7.1-014 | Viewport interaction and comparison | PARTIAL — canonical/posed, textured and comparison screenshots; exhaustive orbit/pan/zoom interaction testing remains |
| M7.1-015 | Advanced settings | DONE — collapsed settings, persistence, engine selector and evidence access exercised |
| M7.1-016 | Execution summary | PARTIAL — result/attempt status and counts available; explicit export availability in summary and richer failure summaries remain |
| M7.1-017 | Automated qualification | PARTIAL — 98 tests on both runners and empirical CI passed; residual coverage above remains |
| M7.1-018 | Windows delivery | DONE — exact candidate ZIP, setup/launch, upgrade, offline readiness and Blender passed |

Totals: 10 DONE, 8 PARTIAL. No claim of full M7.1 acceptance.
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
