# M7-XP decision gate

**Functional qualification: PASS on the tested Linux desktop and Windows Server 2022 CI.** The default is PIFuHD on local CPU. The lead's physical Windows 11 workstation remains untested.

**Geometry decision: A for the controlled synthetic cohort.** XP substantially improved aggregate native geometry and target-pose coverage. The result supports a real-photo validation round. It does not establish anatomy recovery under clothing, real-world absolute scale, or generalization to loose clothing and occlusion.

## Paired single-photo comparison

Nine of twelve targets have geometry from all three engines. Engine A returned a canonical-only result on each profile. Engine B failed admission on the three profiles. XP reconstructed all twelve. The table uses the nine matched target-pose cases for every aggregate except coverage. Errors are fractions of reference height expressed as percentages. Surface median and P95 are the averages of per-case statistics. Held-out IoU averages two independently unused viewing angles.

| Measure | Engine A | Engine B | Generate XP |
| --- | ---: | ---: | ---: |
| Valid target-pose meshes | 9/12 | 9/12 | **12/12** |
| Mean symmetric surface error | 2.59% | 2.64% | **1.63%** |
| Median symmetric surface error | 2.05% | 2.09% | **1.09%** |
| P95 symmetric surface error | 7.19% | 7.10% | **5.24%** |
| Mean visible-surface error | 2.56% | 2.45% | **1.60%** |
| Mean unobserved-surface error | 2.61% | 2.82% | **1.65%** |
| Target silhouette IoU | 0.558 | 0.626 | **0.938** |
| Held-out silhouette IoU | 0.582 | 0.574 | **0.683** |

XP lowered the matched mean surface error by about 37% versus A and 38% versus B. Across all twelve XP cases the mean symmetric error was 1.59% of height. Mapping the raw crop-space mesh back to the original target without height or center fitting gave mean silhouette IoU 0.952.

| Case | Engine A | Engine B | XP mean symmetric error |
| --- | ---: | ---: | ---: |
| Female, articulated | 2.17% | 1.75% | 1.60% |
| Female, front | 2.32% | 2.16% | 0.62% |
| Female, profile | — | — | 0.87% |
| Female, three-quarter | 3.24% | 2.90% | 2.02% |
| Heavy, articulated | 3.38% | 4.30% | 2.13% |
| Heavy, front | 1.25% | 1.56% | 1.34% |
| Heavy, profile | — | — | 1.85% |
| Heavy, three-quarter | 2.63% | 2.95% | 2.85% |
| Male, articulated | 2.41% | 2.08% | 1.51% |
| Male, front | 2.55% | 2.51% | 0.46% |
| Male, profile | — | — | 1.65% |
| Male, three-quarter | 3.33% | 3.60% | 2.12% |

## Failure analysis

All twelve XP meshes had finite vertices, valid face indices and zero boundary or non-manifold edges. Mesh sizes ranged from 9,968 to 13,208 vertices and 19,944 to 26,412 triangles. Connected-component counts ranged from one to seven. The application preserves those disconnected pieces and reports them. The 3D geometry can remain incorrect even where this structural screen passes.

- XP preserves limb placement and frontal silhouette better in the male front and articulated cases. It introduces rough facial, finger and garment-color-boundary relief. The geometric surface can reproduce shading or material changes as uneven triangles.
- The heavy three-quarter target retains a recognizable target silhouette but has incorrect torso and rear depth and a partially fused/irregular hand-to-hip region. Its mean surface error exceeds Engine A. The heavy front case also trails A on mean surface error. Review those failure cases alongside the clean frontal examples.
- Profile admission exposes a difference in pipeline dependency. XP infers geometry where the A/B pose pipeline does not publish target geometry. Its inferred back and occluded facets still vary materially by subject. The benchmark separates visibility with rays and publishes each case rather than relying solely on the mean.
- A/B produce UV-textured assets. A Blender 4.5.3 control imported both representative USDZ files with one image binding and one UV layer each. XP is geometry-only. The target colors motivate appearance discussion and provide no basis for an XP texture metric.
- The synthetic cohort uses two independent Blender sculpts and a third heavier derived configuration. Rendered fitted garment colors, clean framing, a single artist asset family, and simplified articulated warps limit generalization. Absolute metric scale and independent matched surface landmarks are unavailable. Circumference rows are horizontal cross-section proxies.
- Separately, a publicly distributed PIFu RGB example of a clothed adult ran through the Linux desktop and generated a 13,278-vertex, 26,588-triangle mesh in 27.96 s. There is no geometric truth for that photograph. The photo and its reconstruction are excluded from the evidence package. Another public example with multiple detected persons was rejected.

## Performance

The Linux twelve-case batch used the desktop's image preprocessing and retained a single initialized CPU model across cases. Cold neural stages totaled 24.55 s. Warm stages ranged from 11.96 to 17.41 s with a cumulative 4.05 GiB worker peak. The app starts a fresh worker per run. Linux desktop cold end-to-end trials took 28.64 s and 37.66 s on the same host under different concurrent workloads. In the later trial, viewport publication took 5.7 ms and the cancellation latency was 0.10 s. These results do not predict the lead's i7-1355U latency. GPU and remote transfer measurements are inapplicable to this executed CPU lane.

The evidence package includes per-case artifact digests, images and camera manifests, validated meshes, A/B output or failure data, per-stage timing, closest-triangle error, contour and held-out projection metrics, and the actual Blender comparison renders.

## Next decision

Have the Project Lead run the qualified Windows distribution on their workstation and judge a wider range of real photographs. If that review confirms the measured gains, investigate canonical pose normalization, topology and rig transfer, and multi-view refinement as a separate phase. This comparison supports retaining XP as an independent experiment pending that review.

- [PIFu photograph source, assessed locally](https://github.com/shunsukesaito/PIFu/blob/f0a9c99ef887e1eb360e865a87aa5f166231980e/sample_images/ryota.png)
- [Benchmark method and reproduction](M7_XP_BENCHMARK.md)
- [Functional qualification](M7_XP_QUALIFICATION.md)
