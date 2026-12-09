# AGE residual solver — performance and numerical telemetry

Baseline: AGE v2, ae7f2ceb9fbafcd559b6ef236c4b0d12ee331289.

The residual objective, photographic and anatomical weights, full-resolution vertices,
native connectivity, float64 arithmetic and relative tolerance 1e-5 are unchanged.
The new solver assembles the exact three-component block graph operator; its off-diagonal
blocks are the negative sum of scalar elastic/residual edge weights times identity and
the constructive normal outer product. The screen and directional observation matrix
are node terms. The original matrix-free formulation remains available for comparison
and low-memory fallback.

A deterministic heavy-edge aggregation hierarchy with exact Galerkin coarse operators
and symmetric block-Jacobi V-cycles preconditions full-resolution PCG. It does not
replace, decimate or approximate the final geometry. Small systems use block Jacobi.
The finest and sufficiently large coarse block sparse matrix products are partitioned
by rows across a thread pool. HighPoly threads=0 uses available logical CPUs; a positive
setting limits the pool. Actual scaling depends on SciPy kernels, memory bandwidth and
OS scheduling. No new dependencies. Available RAM is consulted before allocating the
optional hierarchy; conservative setup estimate or allocation failure falls back to
the original matrix-free formulation with the same telemetry and precision. This is
not a hard RAM cap or a global resource manager.

Progress reports the true relative residual ||b-Ax|| / ||b||, measured periodically,
not the recursive CG residual alone. Percentage = log(r0/rk) / log(r0/1e-5) * 100,
clipped to [0,100]. It can decrease and is not elapsed-time progress. ETA is a rolling
logarithmic trend estimate; it is unavailable before sufficient decreasing samples.
Iteration count, stage time, average seconds/iteration, numerical backend and
convergence status are available. The final result records true residual, tolerance,
iterations, setup/solve/total time, parallel partitions and hierarchy levels. A final
true-residual check is required for successful numerical convergence. No new
production time or geometry cap; the default iteration budget matches SciPy CG.
Cancellation is checked every iteration and between hierarchy levels.

The benchmark uses a synthetic 2D grid graph with stiff local pairs, anisotropic
photographic precision and normal coupling. It is not a private human mesh. Run from
the application Python environment at repository root:

```powershell
python tools/xp/benchmark_age_solver.py --rows 200 --cols 200 --compare
python tools/xp/benchmark_age_solver.py --rows 650 --cols 800
```

The first command compares the original SciPy CG and new solver on identical equations.
The second qualifies 520,000 native degrees-of-freedom groups (1,560,000 scalar unknowns).
Working set is sampled, not an exact peak. No anatomical quality gate is introduced.
