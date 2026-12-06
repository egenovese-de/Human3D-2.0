# M7-XP architecture

Generate XP sends the selected project original to a dedicated Qt worker. The worker verifies its content hash, validates the file, applies EXIF orientation, strips metadata from the inference copy, and records the transforms. Other project photos and A/B observations stay outside the request.

The default provider is PIFuHD on local CPU. XP starts a short-lived Python process with a pinned external runtime. Mask R-CNN isolates the subject, then PIFuHD predicts clothed surface occupancy in the crop-relative coordinate system. Marching cubes extracts the native mesh on the 128³ grid. The process reports real stage boundaries. Cancellation terminates the child and clears staging. The desktop publishes completion after validation and viewport loading.

XP results live in `xp-results/<id>/` within the project. Atomic directory publication writes `native.obj`, `inspection.obj`, `preview.npz` and `result.json`. The latter captures input and artifact hashes, runtime and model provenance, timing, crop geometry and structural diagnostics. Publication writes no A/B result, canonical body, pose or observation data. Reopening verifies the preview hash and shows the mesh without inference.

Inspection removes triangles with invalid indices, nonfinite coordinates or degenerate area and excludes unused vertices. Retained coordinates and winding are unchanged. The viewport and OBJ use native X-right, Y-up, +Z-front coordinates and unknown physical scale. Mesh normals are added to the inspection OBJ. PIFuHD's upstream normal visualization colors are not photographic appearance. XP v1 has clay and wireframe inspection, orbit, pan, zoom, common angle presets and side-by-side target comparison.

The provider interface accepts one prepared RGB PNG, cancellation and progress reporting, and returns a native mesh plus provenance. Local GPU and remote GPU providers can implement the contract. The desktop currently exposes only local CPU. The default opens one isolated process per generation to keep cancellation deterministic. The benchmark runner also supports a single warm process for a batch.

## Branch point

Application baseline `a64089b9b4fc83408565cdb75462930e260aad20` on M7.1 passed CI regression, verified Windows install and upgrade, synthetic Qt flows, high DPI and Blender import. The M7.1 tip `6c1472875f140d925bdf8f91b20086d60ecd8bdd` adds documentation only and leaves overall M7.1 acceptance open. The earlier M7.1 qualification archives cover `40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87`. Both downloaded optimized Linux and Windows reports mark the counterbalanced benchmark PASS against its proposed engineering budget. XP uses the newer exercised application revision and its viewport improvements. This audit leaves the M7.1 branch and its backlog untouched. Main and the existing development and Lab refs remain separate.

Existing experiments already exposed registration and evidence limits. Calibrated G6 FFD improved the three held-out geometries. Its estimated-camera lane regressed across those same subjects. Q found limited benefit from additional silhouettes and strong pose/registration effects. G7-P0 did not complete its photographic admission gate. XP therefore evaluates the finished single-image surface without transplanting it into the canonical pipeline.

- [M7.1 regression](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46287151680)
- [M7.1 desktop and benchmark run](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46287151686)
- [G6 executive report](https://github.com/egenovese-de/Human3D-2.0/blob/lab/g6-geometry-capacity/DOCS/g6/G6_EXECUTIVE_REPORT.md)
- [Q multiview report](https://github.com/egenovese-de/Human3D-2.0/blob/lab/render/DOCS/Q_MULTIVIEW_REPORT.md)
- [G7-P0 revision](https://github.com/egenovese-de/Human3D-2.0/commit/e18e035ceff425936deaa40d56bafbb7e2c8f793)
