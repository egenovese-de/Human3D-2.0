# M7.1 UX/UI implementation report

## Scope and architecture

The existing three-action workflow remains Import Photos, Select Target, Generate 3D. No geometry optimizer has been redesigned. Changes are confined to the M7.1 branch. Version 0.3.0a8 remains a pre-release candidate.

| Layer | Change |
|---|---|
| Runtime | `runtime_feedback.py`: offline dependency and asset checks; pinned native target registry and hash checks; writable-directory check; process/system resource sampling |
| Provisioning | Existing `provision_m7_assets.py`: verified streaming downloads, callbacks, cancellation, existing asset reuse |
| Execution | `reconstruction.py`: execution identity, stage tree, counts, elapsed times, recoverable warnings, per-photo transitions and read-only provisional mesh snapshots |
| Engine A | Safe checkpoint callbacks in fitting/session/alignment and an available fitted preview; unchanged optimization objective and candidate operations |
| Engine B | Shared execution pipeline plus existing bounded-fit checkpoints; native registry validation retained |
| Presentation | `empirical_desktop.py`: readiness and execution states, progress panel, reference statuses, provisional viewport, latest attempt summary, explicit historical export, worker-based export and repair |
| Persistence | Original publication and artifact-integrity semantics retained; additional diagnostic fields do not change canonical topology or export format |

## Progress semantics
Overall progress is a count of eight mandatory completed milestones, not a wall-clock percentage. Optional stages appear as encountered. A stage progress bar is determinate only for measured work units, such as photographs. No ETA is asserted when unsupported. Initial, fitted and subsequent validated meshes are labelled provisional; they cannot be exported as completed results. Snapshots use read-only arrays and are emitted only at checkpoints already available in the existing pipeline.

Heartbeat notifications are throttled to at most one per second at actual execution checkpoints. A long-running stage without recent events is not automatically a deadlock. Suspected stalls are distinguished from errors returned by a worker. The GUI samples process CPU and memory and system available RAM at 1.5-second intervals. CPU 100% denotes one logical core, not necessarily total machine utilization. Child process and GPU counters are not included.

## Result safety
Current export requires matching project, reference set, target, engine, garment, calibration where applicable, application revision, and latest successful current attempt. Previous validated geometry remains inspectable after cancellation or failure. Explicit historical export requires confirmation. Failed/provisional geometry is not promoted to a final result. Exports run in a separate worker and retain the prior atomic copy/validation path.

## Limitations and design choices
- No reliable stage-duration predictor has been calibrated; ETA remains unavailable.
- Where intermediate fitting geometry is not already available, the viewport displays the latest valid provisional snapshot and stage status instead of performing extra fitting passes.
- Registration completion is reported from real engine output, not artificial per-photo timing.
- Some native operations cannot be interrupted immediately; cancellation is acknowledged and completes at a safe checkpoint.
- Runtime imports required to open Qt cannot be repaired by a GUI that cannot start; use the existing Windows setup script and launcher log in that case.
- Known failure categories have actionable summaries; unknown errors use a safe generic message plus technical traceback.
- No GPU monitoring is required for the supported CPU workflow. High-DPI smoke is automated; broader visual review on physical Windows 11 remains the lead's responsibility.
- The paired benchmark reports one session per revision and cumulative process peak memory; it does not establish statistical equivalence or physical-workstation latency.

See the [backlog](BACKLOG_M7_1.md) and [qualification report](M7_1_QUALIFICATION_REPORT.md).

## Residual implementation update

Optimized application candidate `a64089b9b4fc83408565cdb75462930e260aad20`: the empirical viewport uses a one-frame device-scale-aware cache for immutable snapshots, stable batched projection, direct face-index arrays and measured cache/raster counters. The existing interactive BodyPreview defaults to uncached rendering. Time display updates at one-second intervals, resource monitoring at two-second intervals; stage and photo events remain authoritative and cancellation updates immediately. No GPU dependency or geometry optimizer change. Native resource files and registry are published by atomic replace after verification. Per-photo warnings are retained across subsequent statuses and explain unavailable anatomical regions; export availability is explicitly separated into current, historical and unavailable. Native Qt toolbar icons preserve labels and Generate 3D hierarchy. New regression tests and shared counterbalanced benchmark are referenced in the qualification report. The actual candidate's performance and delivery gates must pass before promotion.
