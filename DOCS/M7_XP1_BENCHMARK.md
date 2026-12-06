# M7-XP.1 benchmark

Use the original M7-XP evidence archive from the Project Lead handoff. Extract the `fixtures/` subtree with all twelve targets, raw XP outputs, previous A/B results, photographic digests and independent Blender reference meshes. The runtime verifies both the exact image digest and the raw XP digest from the archived validation metadata. No replacement subjects, recalibration from ground truth, or additional views are used in the production lane.

With a provisioned application runtime, run the following from the repository root.

```bash
PYTHONPATH=src OPENBLAS_NUM_THREADS=1 python tools/xp1/benchmark.py \
  evidence/fixtures local-data/m7-runtime results
blender -b --python-exit-code 1 --python tools/xp1/evaluate.py -- \
  evidence/fixtures results renders
```

The Blender evaluation reuses the original XP scalar height normalization, 6,000 area-weighted surface samples per direction, triangle-BVH nearest distances, and two held-out yaw views. It reports mean, median, P95, visible/unobserved error, projected contour and IoU, section perimeters, regional errors and nonadjacent BVH overlaps. Alongside the independent scores, runtime diagnostics report dimensionless width, depth and ellipse area proxy errors for anatomically aligned section bins relative to XP. These are separate measures.

Use `--case heavy-front --case heavy-articulated` with `--ablation unweighted`, `surface-only`, `canonical-proxy` or `oracle`, writing each to a separate directory. The oracle control uses the independent synthetic surface projected by its known camera only as an artificial evidence input, without modifying release defaults. The pose-first pipeline, canonical proxy, and the controlled reference are separately labeled.

The baseline panel uses the actual target photograph and oriented Blender meshes. It includes canonical and target USD where available, wireframes, flat-shaded and smooth views and torso close-ups. The method retains failed admissions as failed cases. Report both attempted and paired denominators. A profile that returns XP geometry and no Hybrid pose is not scored as a successful Hybrid reconstruction.

The Project Lead swimsuit dataset containing `01_frontale.png` did not appear in the accessible project sources or exact-title searches. The prior XP cohort's heavier morphology is retained as specified in BENCH-001. It is an independent benchmark case.
