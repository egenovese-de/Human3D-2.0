# M8-R canonical transfer recovery

Audited source `12944a57394fd6257d1116b3537891d24cea55ea` remains the reproducible starting point on `development/m8-regional-xp`. The last qualified desktop revision is `aea15a0619a9e366d620232d0ed61a40a3a2a79d`. The recovery experiments run separately from the desktop.

## Measurement protocol

Section geometry comes from plane–triangle intersections. Nested contours use shell parity to subtract holes. A labeled pelvis slab selects the torso or the two branch contours at each plane from the hip and knee guides. Left and right posterior slabs are clipped in the same frame and checked for closed oriented input. The output distinguishes polygon area and total boundary length, numerical volume of a geometric compartment, and unavailable volume. The separate signed volume integral requires an oriented closed surface and assumes the absence of self-intersections. The guide-defined pelvic compartments are geometric conventions with no tissue segmentation.

Analytical regression controls cover circular and elliptical cylinders, a frustum, a concave L section, an annular hole, an open geometry, a branched voxel solid and retessellated cylinders. Error on the analytic comparisons stayed below 1%. Timed measurements on the prior three labeled mesh recipes recovered all three pelvic compartments on each, with less than 0.004% estimated volume change between 64 and 128 intervals. That convergence check does not establish label accuracy or clinical volume agreement.

## R0 exact correspondence

The initial global native combination was rejected as a reference. It introduced 18 transverse pairs around the toes. A valid two-control native chest combination replaced it. Five non-native controls use analytic smooth displacement fields for abdomen, chest, pelvis, limbs and their combination. All six admitted targets passed the same relative structural and one fixed 12-degree forearm articulation checks. O0 vertex copy is an evaluator control. O3 solves positional observations with almost no regularization as a capacity diagnosis. Neither is used as automatic transfer.

Independent Blender 4.5.3 BVH scores below give mean / P95 as percentages of height. The evaluator saves both directions and per-vertex oracle residuals. The pose and camera frames stay fixed.

| Case | Native recovery O1 | Regularized FFD O2 | Guarded sparse O4 |
| --- | ---: | ---: | ---: |
| Native | 0.0000 / 0.0000 | 0.0119 / 0.0528 | 0.0007 / 0.0020 |
| Abdomen | 0.1887 / 0.9388 | 0.1001 / 0.4251 | 0.0040 / 0.0217 |
| Chest | 0.1335 / 0.5619 | 0.0778 / 0.3633 | 0.0033 / 0.0169 |
| Pelvis | 0.1949 / 0.9682 | 0.0943 / 0.4865 | 0.0062 / 0.0370 |
| Limb | 0.2441 / 1.1480 | 0.0820 / 0.3720 | 0.0039 / 0.0178 |
| Combined | 0.4306 / 1.3029 | 0.1823 / 0.6428 | 0.0132 / 0.0559 |

All retained O4 rows preserved topology, passed joint rebind and passed the fixed articulation check without new transverse pairs or detected triangle reversals. The 56 inherited neutral transverse pairs remained. Unconstrained FFD fit the surface more tightly than regularized FFD on some regions but had a negative sampled determinant in every case. The regularized FFD determinant minima were 0.70–0.98. Guarded sparse had lower error on each case than regularized FFD. R0 releases the sparse candidate to R1 and keeps FFD as a viable neutral reference or optional initializer.

## Reproduce

Use the M8 pinned app dependencies, existing native runtime, and the same frozen MakeHuman geometry verified by the hash in the evidence. Run in the source root. The fixture supply instructions are in [M8 benchmark](M8_BENCHMARK.md).

```bash
export PYTHONPATH=src OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
python tools/m8/measure_recovery.py evidence/fixtures results/measurements.json
python tools/m8/check_recovery_fixtures.py runtime frozen.json evidence/fixtures results/fixture-eligibility.json
python tools/m8/recover_oracle.py runtime frozen.json results/r0
blender -b -t 2 --python-exit-code 1 --python tools/m8/score_recovery.py -- results/r0
python tools/m8/recover_remesh.py frozen.json results/r0/combined.npz results/r1/combined-midpoint --iterations 4
python tools/m8/recover_remesh.py frozen.json results/r0/combined.npz results/r1/combined-centroid --scheme centroid --iterations 4
blender -b -t 2 --python-exit-code 1 --python tools/m8/score_recovery.py -- results/r1
```

The two R1 tessellations split existing triangles. Both preserve the continuous piecewise-linear surface and retain the original vertices. The exact lane reuses guarded R0. The barycentric lane uses observations at original face interiors. The estimated lane sees the subdivided surface and queries actual closest points. The restricted lane additionally uses region overlap, normals and approximate reciprocal checks against current destination vertices. All estimates use area-weighted robust offsets and iterative sparse regularization. Original anatomical thresholds and invalid measurements are enforced per fixture.

### R1 correction experiments

Global backtracking stopped in the combined case when a small posterior midline region introduced transverse pairs. A second lane adds area-sampled reverse observations anchored to destination triangles, regularizes the shared sparse system, and retracts updates only near faces implicated in confirmed collisions. All proposals still pass the original structural validator. Transporting internal joint locators by local affine fits to nearby surface motion changes the rebind and measurement frames without changing a single body vertex. Exact-path comparisons retain the original oracle locators.

The old posterior compartment clips each slice at the depth of the projected hip frame. The recovered convention uses the midpoint of the observed section's front-to-back range for the posterior cut. The sagittal and longitudinal guide definitions stay fixed. Benchmarks report both dividers so the geometric quantity and its sensitivity to inferred joint depth are visible. A translation-of-origin test verifies that moving the depth origin within the same closed section does not alter area under the recovered convention.

```bash
python tools/m8/recover_remesh.py frozen.json results/r0/combined.npz results/r1-corrected/combined-midpoint \
  --iterations 4 --section-depth --correct-from results/r1/combined-midpoint.npz
python tools/m8/recover_remesh.py frozen.json results/r0/abdomen.npz results/r1-replay/abdomen-midpoint \
  --section-depth --rebind-from results/r1/abdomen-midpoint.npz
```

One slice in the corrected pelvis case was missing even with a closed mesh. Its primary loop was present at a finer geometric rounding tolerance. The experiment replaced spatial welding by edge-identity tracing. A thin-section regression verifies that nearby cuts remain distinct. All tests preserve the same 3%, 5% and 2% anatomical error limits.

## R1 controlled acceptance

Both source subdivisions had P95 remeshing distortion below 0.000002% of height. The table uses guarded automatic surface results and the corrected posterior compartment, with transported locators. The combined midpoint row is the direct comparison with its earlier 0.15774% mean and 0.58484% P95. The retained geometry preserved rig associations and introduced no measured transverse pairs or triangle reversals. The repaired case used both reverse barycentric observations and local collision retraction.

| Case and tessellation | Mean / P95 surface (% height) | Max circumference error | Max geometric volume error | Max limb length error |
| --- | ---: | ---: | ---: | ---: |
| Native, midpoint | 0.00056 / 0.00031 | 0.005% | 0.096% | 0.000% |
| Abdomen, midpoint | 0.00968 / 0.05396 | 2.311% | 4.190% | 0.379% |
| Chest, midpoint | 0.00539 / 0.02953 | 0.582% | 0.458% | 0.182% |
| Pelvis, midpoint | 0.01337 / 0.07200 | 1.202% | 3.138% | 1.348% |
| Limb, midpoint | 0.01664 / 0.08934 | 1.405% | 1.890% | 0.723% |
| Combined, midpoint | 0.02245 / 0.09886 | 1.039% | 3.396% | 0.759% |
| Combined, centroid | 0.02252 / 0.09753 | 1.050% | 3.412% | 0.778% |

The old hip-depth divider remained sensitive to locator placement. On the combined midpoint shape, the final locator replay held the exported surface fixed while the worst gluteal volume estimate under that divider changed from 5.93% error to 14.15%. With the section-relative convention, both gluteal compartment errors were below 2.6%. This difference constrains interpretation of the volume. The original measurements and independent surface scores are preserved in the numerical bundle.

See [qualification and next input](M8_R_QUALIFICATION.md) and [recovery backlog](M8_R_BACKLOG.md).
