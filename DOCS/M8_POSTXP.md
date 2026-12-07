# Experimental postXP SuperMesh

Import the photographs, select the target and click **Experimental postXP**. The target sets pose, orientation and coordinate frame. Other imported photographs are considered automatically. Select **Generate HighPoly** for the native reference and the existing HighPoly stages.

**Diagnostics & Settings** provides HighPoly controls and postXP global and regional controls. The default native field is 1024 with initial grid 64, tolerance 0.05, margin 0.05 and isovalue 0.5. The default surface uses native PIFuHD normals, raster 512, depth weight 25 and filter scale 0.045 XP units. Optional DSINE and Metric3D V2 sources use the existing XP runtime components. Configured variants remain separately inspectable. The first successful configured variant contributes to the fused geometry.

The result list retains Raw HighPoly, the regional surfaces and SuperMesh. A region can include an outer clothing observation, a directly visible surface candidate and native fallback geometry. Diagnostics identify the source, correspondence and inferred regions. A partial result is inspectable and exportable. Export reads the complete OBJ or OpenUSD geometry. The viewport can use a labeled display proxy.

## Geometry and evidence

HighPoly supplies a target-frame prior. Regional depth is solved independently from normals using a soft filtered depth reference. Pose landmarks localize regions and analogously named landmarks register each usable supporting patch with its own rotation, scale and translation. Supporting depth visibility uses a proxy posed with those transforms. The target-visible surface is protected. A secondary patch can contribute where the target is unobserved, or where a material cue indicates possible target coverage and the support supplies a skin-color candidate. Color cues are approximate and the registration is neither dense nor an identity check. Import views of the same subject.

Projected samples replace selected triangles with new local triangles that retain shared original edge indices. Boundaries adjoining retained geometry or a different source are fixed, and the difference from the integrated height field tapers through the raster overlap. This retains native topology at seams and preserves separate structures. It does not repair pre-existing holes, create missing limbs, or guarantee an intersection-free mesh. Severe foreshortening, self-occlusion, cropped distal parts and differing articulation can leave registered regions unobserved. Close-ups can contribute where enough corresponding local pose landmarks and foreground are available. Close-ups without that evidence are reported as unresolved. A target with a usable foreground and normals but without native volume can publish a relative-depth partial surface.

The project cache stores photo observations, predicted normals, depth references and regional integrations. Region settings invalidate only the dependent solutions. Supporting views do not trigger volumetric inference. The available target volume and regional results remain accessible after cancellation at the next safe checkpoint. Resource indicators sample the app and live worker tree. Peak RAM is the highest sampled sum of working sets during the run.

For Windows setup and optional models, see [XP setup](M7_XP_SETUP.md).
