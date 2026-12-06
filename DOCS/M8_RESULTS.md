# M8 independent geometry results

**D — Canonical transfer remains insufficient.** All eight Blender-derived cases missed both G1 surface targets. The same-family control met the surface thresholds and missed some regional targets. G2–G4 remain blocked.

| Fixture | Split | Initial mean | Native mean | Regional mean | Regional P95 | C ≤3% | V ≤5% | L ≤2% |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| athletic-m | development | 2.135% | 1.824% | 1.312% | 4.597% | 3/9 | 3/8 | 0/8 |
| average-f | development | 2.160% | 1.871% | 1.823% | 9.348% | 1/9 | 4/8 | 0/8 |
| same-family | control | 0.845% | 0.396% | 0.314% | 0.796% | 4/9 | 7/8 | 6/8 |
| slim-f | development | 2.506% | 2.116% | 1.539% | 8.458% | 2/9 | 2/8 | 0/8 |
| slim-m | development | 1.901% | 1.865% | 1.311% | 5.004% | 0/9 | 0/8 | 0/8 |
| curvy-f | held-out | 2.190% | 1.852% | 1.544% | 6.697% | 4/9 | 5/8 | 0/8 |
| heavy-f | held-out | 2.172% | 2.035% | 2.010% | 4.686% | 2/9 | 2/8 | 0/8 |
| heavy-m | held-out | 2.796% | 1.877% | 1.358% | 4.163% | 4/9 | 3/8 | 0/8 |
| muscular-m | held-out | 2.449% | 1.945% | 1.911% | 5.623% | 2/9 | 2/8 | 2/8 |

G1 targets are 0.5% mean and 1.5% P95, normalized to reference height. C counts principal circumference sections within tolerance, V counts capped regional volumes within tolerance, and L counts bilateral humerus, forearm, thigh and calf guide lengths within tolerance. The volume protocol selects 11 regions per subject. Three were unavailable in each run, the pelvis and both gluteal compartments. The per-region JSON contains all available measurements and explicitly marks nulls. Guide lengths are sensitive to between-sculpt landmark conventions, so they do not establish clinical bone-length error.

## What changed after failure

- The first average-f pilot stopped at 2.811% mean and 10.915% P95 after the geometric guards rejected FFD. A fixed pelvis depth translation, protected outer regions, displacement backtracking, two lattice resolutions and a Laplacian residual brought it to 1.823% / 9.348% in the main run. All eight final meshes improved on their native-modifier mean.
- Fixing segment orientation using authored source guides reduced average-f to **1.050% mean and 3.615% P95** under the same optimizer budget. The smaller heavy-f control remained at 1.906% / 5.185%. This tests rest-stance sensitivity. Remaining posture differences, guide definitions and anatomical transfer errors are not individually identifiable from those numbers.
- The average-f render shows residual arm and hand direction mismatch and a different posterior torso/pelvis profile. Chest circumference error reached 34.68% on muscular-m and pelvic circumference error reached 18.70% on heavy-f. The current axial bounds span the split into separate leg contours in the pelvis and both gluteal compartments. Those compartments have no reported volume.
- Accepted regional refinements left 32–50 measured transverse pairs inherited from their native fits. The guard checks each accepted update against its predecessor. It does not repair remaining contacts or prove continuous injectivity. Face-area bounds and new transverse pairs both limited proposed updates.

## Related photographic baselines

The [XP.1 comparison](M7_XP1_RESULTS.md) used nine shared photographs. Independent symmetric mean/P95 from those runs were Engine A 2.59%/7.19%, Engine B 2.64%/7.10%, native XP 1.63%/5.24%, and legacy Hybrid 2.62%/7.29%. Those results provide historical context. A paired M8 photographic comparison was gated on G1 and was not executed.

The next task is to prepare subject-disjoint independent reference meshes with verified equivalent rest articulation, use corresponding named section landmarks on both bodies, and rerun G1 before any photographic integration.
