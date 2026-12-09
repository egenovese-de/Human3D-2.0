# Experimental postXP · Hybrid Regional Surface Replacement

Import photographs, select the target and click **Experimental postXP**. The target sets pose, orientation and coordinate frame. Other imported photographs can contribute visible complementary surfaces. Select **Generate HighPoly** for the native reference and the existing HighPoly stages.

**Diagnostics & Settings** provides HighPoly controls and postXP global and regional controls. The default native field is 1024 with initial grid 64, tolerance 0.05, margin 0.05 and isovalue 0.5. The initial chart settings retain S1, raster 512, depth weight 400 and filter scale 0.015 XP units from the measured single-photo profile. These are configurable. **Native depth interval connectivity** is disabled by default (including old settings that omit it). This uses the validated Audit B connectivity mechanism while retaining native depth as a soft positional reference. Enable the checkbox to reproduce legacy Audit A graph connectivity; a partially checked regional checkbox inherits the global policy. A regional override can explicitly enable or disable it. The selected graph drives component filtering, integration, triangulation and the existing downstream replacement. Chart cache identities include the effective policy; raw HighPoly, normal predictions, view evidence and native depth raster caches are unaffected. Previous immutable results remain inspectable. Touching image projections can still join genuinely separate surfaces in disabled mode; the foreground and normal-validity boundaries remain unchanged. The revised solver uses a layer-aware soft positional reference. Its output is distinct from the original profile with a fixed native attachment. Higher raster sizes interpolate existing predictor evidence. Each configuration specifies one source and one weight. Legacy lists use the first saved entry and report that interpretation. An unavailable source produces a diagnostic and no implicit predictor substitution.

The result list retains Raw HighPoly, independent charts, regional excerpts and the SuperMesh. OBJ and USD export use the complete selected asset. The viewport can use a labeled display proxy.

## Geometry

The chart domain comes from the photo foreground and valid physical normals. Pixels with native depth provide a soft reference while neighboring foreground can extend beyond projected native coverage. With the optional legacy policy enabled, solver graph edges respect separated native depth intervals. The default omits that restriction; triangles honor the selected graph in both modes. Normal-only components without a depth anchor remain relative and separately inspectable. Filtering uses the configured XP scale on the evidence-supported parts of each connected layer, and the soft prior retains their mean depth.

Single-view, configured regional and complementary-view charts use the same cut-and-stitch operation. It removes superseded native faces, keeps the independent chart triangles and adds boundary strips between mutually matched loops. Native geometry outside the cut remains unchanged. Charts and final faces carry source and replacement provenance. Unpaired boundaries remain open and are reported. This operation does not guarantee watertightness or absence of intersections.

Shoulder, elbow, wrist and ankle labels supplement the pose-based regions. Regions without useful anatomical landmarks remain broad or unassigned. For complementary photographs, existing regional landmark similarities map the original reference into the supporting camera rigidly per region for the visibility test, avoiding a torn proxy with shared vertices mapped by different transforms. Supporting charts transfer only into retained native areas outside recorded target-visible surfaces. Matching records landmark residual and foreground overlap. Calibrated perspective, nonlinear pose correction, local predictor crop inference, reliable skin/garment classification and comprehensive hidden-layer recovery remain unresolved. The 2.5D solver represents one measured sheet per chart, with the next native intersection available for legacy separation and downstream visibility. It cannot infer deeper anatomy from the same observation.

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

## Persistent regional inspection

Architecture C remains the active Experimental postXP implementation. The result selector identifies an existing execution; Source photograph, Anatomical region and Processing stage then select its available artifacts. Raw HighPoly is linked to each attempt without regenerating or copying it. Independent and registered surfaces share a reference when their coordinates coincide. Identical published meshes reuse existing geometry files through hard links where the filesystem supports them (copy fallback). Other available snapshots retain the original geometric resolution; isolated face subsets reindex their used vertices without resampling. Empty stages are not listed.

The project-local `postxp-artifacts/<attempt>.json` records source photograph, region, stage and immutable HighPoly result ID as each surface becomes available. Already published surfaces survive failure or cancellation. The existing display proxy, native detail and OBJ/USD export paths load only the selected surface. The source photograph selector controls Compare Photo. Legacy C results remain available, but intermediate geometry not persisted by older builds cannot be recovered without reconstruction.

Trimming callbacks observe the existing geometry; they do not alter integration, placement, clipping or stitching. The default target-visible chart is one broad processing domain; individual excerpts are available where the original pipeline creates them. Retained working geometry may include previously replaced surfaces. Geometry persistence adds disk usage and publication overhead. No diagnostic renders or quality gates are introduced.
