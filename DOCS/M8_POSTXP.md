# Experimental postXP_MU

Import photographs, select the target and click **Experimental postXP_MU**. The app uses the verified MakeHuman runtime from desktop setup and retrieves or generates Raw HighPoly automatically. Raw HighPoly, independent charts, regional excerpts and the transferred mesh are inspectable results. OBJ and USD export use the complete selected geometry.

The selected photograph sets the substrate pose. MakeHuman's internal weights articulate its closed body mesh, and conforming edge subdivisions follow the selected photographic sampling density. Visible vertices attach directly to independently reconstructed chart triangles. Complementary views may fill surfaces outside target observations. Transition displacements extend along the substrate graph with the observed positions held fixed. The resulting mesh includes inferred geometry wherever a chart lacks usable correspondence. Inspect the result diagnostics for per-photo contributions and missing observations.

## Shared photographic workflow

**Diagnostics & Settings** provides HighPoly controls and postXP global and regional controls. The default native field is 1024 with initial grid 64, tolerance 0.05, margin 0.05 and isovalue 0.5. The initial chart settings retain S1, raster 512, depth weight 400 and filter scale 0.015 XP units from the measured single-photo profile. These are configurable. The revised solver uses a layer-aware soft positional reference. Its output is distinct from the original profile with a fixed native attachment. Higher raster sizes interpolate existing predictor evidence. Each configuration specifies one source and one weight. Legacy lists use the first saved entry and report that interpretation. An unavailable source produces a diagnostic and no implicit predictor substitution.

The chart domain comes from the photo foreground and valid physical normals. Pixels with native depth provide a soft reference while neighboring foreground can extend beyond projected native coverage. Solver graph edges respect separated native depth intervals and triangles honor the graph. Normal-only components without a depth anchor remain relative and separately inspectable. Filtering uses the configured XP scale on the evidence-supported parts of each connected layer, and the soft prior retains their mean depth.

## Historical Architecture C

Single-view, configured regional and complementary-view charts use the same cut-and-stitch operation. It removes superseded native faces, keeps the independent chart triangles and adds boundary strips between mutually matched loops. Native geometry outside the cut remains unchanged. Charts and final faces carry source and replacement provenance. Unpaired boundaries remain open and are reported. This operation does not guarantee watertightness or absence of intersections.

Shoulder, elbow, wrist and ankle labels supplement the pose-based regions. Regions without useful anatomical landmarks remain broad or unassigned. For complementary photographs, existing regional landmark similarities map the original reference into the supporting camera rigidly per region for the visibility test, avoiding a torn proxy with shared vertices mapped by different transforms. Supporting charts transfer only into retained native areas outside recorded target-visible surfaces. Matching records landmark residual and foreground overlap. Calibrated perspective, nonlinear pose correction, local predictor crop inference, reliable skin/garment classification and comprehensive hidden-layer recovery remain unresolved. The 2.5D solver represents one measured sheet per chart, with the next native depth for separation. It cannot infer deeper anatomy from the same observation.

## Implementation backlog

| ID | Status |
| --- | --- |
| C-01–C-04 | Baseline pinned, configured isovalue wired into sampling, unified route and chart/preparation caches implemented. Native normal extraction on cold cache and full cache-provenance coverage remain incomplete. |
| C-05–C-06 | Partial. Landmark localization and observation provenance expanded. Detailed anatomy and material segmentation remain limited. |
| C-07–C-10 | Foreground extension, next-layer evidence, graph-aware triangulation and soft layer-depth priors implemented. Alternative depth prediction, complete multilayer reconstruction and regional anatomical volume validation remain open. |
| C-11 | Partial. Rigid regional registration and footprint checks implemented. Calibrated camera and pose-dependent alignment remain open. |
| C-12–C-15 | Native trimming, independent triangles and boundary stitching implemented. Unmatched loops may remain open. Overlapping regional configurations are reconciled conservatively by ownership. |
| C-16 | Complementary rear fixture verified. Real multi-photo placement remains unverified. |
| C-17–C-20 | Assembly, one-configuration controls, provenance, desktop action and stage progress integrated. Existing sampled process-tree CPU/RAM remains in use. |
| C-21–C-22 | Essential fixture and cached single-photo checks cover resulting connectivity and stored exports. Windows visual evaluation remains open. |
| C-23 | Delivered on the existing test branch. |

For runtime setup and optional models, see [XP setup](M7_XP_SETUP.md).
