# M7.1 — Desktop UX/UI & Runtime Feedback Improvements

Baseline: `2a91df9f8dcab0279981e90a2a77c7ce7976bea9` (0.3.0a7).
Implementation candidate: `40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87` (0.3.0a8).
Qualification gate: **OPEN until the candidate CI and comparative evidence are reviewed**. Earlier green CI does not qualify subsequent changes.

| ID | Task | Status / evidence required |
|---|---|---|
| M7.1-001 | Runtime readiness | IMPLEMENTED — valid/missing/corrupt runtime and offline readiness qualification pending |
| M7.1-002 | Integrated setup and repair | IMPLEMENTED — real verified repair and cancellation/reuse regression qualification pending |
| M7.1-003 | Execution state machine | IMPLEMENTED — lifecycle regression and synthetic CI pending |
| M7.1-004 | Structured progress events | IMPLEMENTED — both-engine progress/identity consistency pending |
| M7.1-005 | Overall and stage progress | IMPLEMENTED — mandatory milestone count, indeterminate variable-cost stages; no invented ETA |
| M7.1-006 | Per-photograph status | IMPLEMENTED — transitions persisted; partial usability explanations limited by engine diagnostics |
| M7.1-007 | Progressive viewport | IMPLEMENTED — available initial/fitted/canonical/posed checkpoints only, no extra fit; screenshots pending |
| M7.1-008 | Current and historical results | IMPLEMENTED — stale/current gating and cancellation/failure preservation tests pending |
| M7.1-009 | Runtime monitoring | IMPLEMENTED — process CPU/RSS/system available RAM and measurable throughput; no GPU or child-process counters |
| M7.1-010 | Responsiveness and stall detection | IMPLEMENTED — checkpoint heartbeat and conservative suspicion policy; GUI-thread qualification pending |
| M7.1-011 | Cancellation and recovery | IMPLEMENTED — cooperative checkpoints; regression pending |
| M7.1-012 | User-oriented errors | IMPLEMENTED — actionable known categories and technical details; generic fallback for unknown exceptions |
| M7.1-013 | Desktop layout | IMPLEMENTED — actual screenshots and DPI review pending |
| M7.1-014 | Viewport interaction and comparison | PARTIAL — existing orbit/pan/zoom preserved, current/historical/provisional labels improved; exhaustive interactive test pending |
| M7.1-015 | Advanced settings | IMPLEMENTED — collapsed settings and historical export confirmation; qualification pending |
| M7.1-016 | Execution summary | IMPLEMENTED — selected result and latest failed attempt separated; detailed diagnostics remain expandable |
| M7.1-017 | Automated qualification | IN PROGRESS — unit, synthetic GUI, failure, readiness, DPI and comparative benchmark tests submitted |
| M7.1-018 | Windows delivery | IN PROGRESS — reproducible package, clean setup, launch, upgrade and Blender workflow submitted |

No geometry algorithm redesign, new model, merge, or real-photo accuracy claim. Physical Windows 11 client qualification remains outside this automated backlog.

## Gates
- [Candidate desktop, paired benchmark and delivery](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859266)
- [Candidate required checks](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859231)
- [Earlier passing M7.1 revision](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46283561737)

Required Checks run 46284859231: PASS (98/98 on Windows and Ubuntu, clean Windows wheel installation and regression PASS, security/release boundary PASS). The complete empirical delivery gate remains open; the prior passing revision is not a substitute for it.
