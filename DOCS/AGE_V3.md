# AGE v3 — atlas-informed structural profiles

Baseline: AGE v2 optimized solver, 6f1d34d6b6e0824a3675ef2f347c8a0463c4f2f4.
This is experimental reconstruction, not medical or clinical anatomy.

## Reused reference assets

BodyParts3D, © The Database Center for Life Science. The original source
[BodyParts3D database license](https://dbarchive.biosciencedbc.jp/en/bodyparts3d/lic.html)
currently states CC BY 4.0. The particular BodyParts3D 3.0 binary STL conversion
used here retains the historical CC BY-SA 2.1 Japan notice; the derived data
module is explicitly distributed under that license, separate from Human3D
Apache-2.0 source code.

Source mirror: [Kevin-Mattheus-Moerman/BodyParts3D at 2c83c698788cff57f6317bddcf712e7acfbea7d8](https://github.com/Kevin-Mattheus-Moerman/BodyParts3D/tree/2c83c698788cff57f6317bddcf712e7acfbea7d8/assets/BodyParts3D_data).
Original dataset DOI: https://doi.org/10.18908/lsdba.nbdc00837-000.
Mitsuhashi N et al. BodyParts3D: 3D structure database for anatomical concepts.
Nucleic Acids Res. 2009;37:D782–D785. https://doi.org/10.1093/nar/gkn613.
License: https://creativecommons.org/licenses/by-sa/2.1/jp/.

`age_atlas_data.py` holds 13 actual source-derived anatomical parts: T1, T12,
L1, L5, sternum body, left/right hip bones, sixth ribs, sternocostal pectoralis
major and gluteus maximus. Original STL triangle counts, Git blob SHAs, bounds
and triangle-vertex means are recorded. Original 309,096 triangles were
clustered into 17,350 triangles for reference inspection (not native
reconstruction). The cell width in source coordinates is max(5, longest
extent / 24); triangle vertices in the same cell are averaged; degenerate
and duplicate index triangles removed. Coordinates are rounded to .001 source
units. The original source remains the attribution/provenance reference.
Humerus and femur superior extrema (source blobs recorded in age_profiles.py)
supply approximate axial shoulder and hip landmarks. No source body size is
applied to the reconstructed surface. No runtime network access or new
dependency is required. No restricted SMPL, STAR or other model data is used.

## Constructive integration

T12/L5 reference levels replace arbitrary torso fractions in AGE-only
attribution. Existing non-torso domain assignments and shared photographic
evidence are unchanged. Trunk profiles share a subject-specific axis and
19 longitudinal stations, each with a robust local center and 24 independent
directional radii fitted from native surface samples. Per-angular-sector
counts distinguish observed native support from interpolation. These are
reference sampling parameters, not caps on native geometry. Limb profiles
use their own pose axes; unsupported landmark-only segments do not produce
fabricated volume envelopes. Unassigned remains explicitly unassigned.

Actual pectoral/gluteal axial extents guide separate left/right superficial
sector bases. Pectoralis is an attachment-region proxy, not a breast model.
Profile normalization and local mobility alter the volumetric basis and
native-edge elastic metric; independent front/back/left/right coefficients
are fitted from directional photography. AGE v2 equal lateral/AP strain
coupling is not imposed on profiled structures. Attachment constraints
sample actual native contact edges. The optimized residual PCG backend,
native topology, tolerance, photo cache, and Cut & Replace/Shrinkwrap methods
are retained. The final surface is still the deformed native mesh. No
anatomical acceptance gate or fixed morphology is introduced.

Initial and adapted profile scaffolds, initial/adapted structural and soft
tissue atlas references, volumetric field surface and directional observations
are inspectable. The continuous trunk profile joins at shared sections.
Reference atlas and cage adaptation is an axial extension of fitted basis
coefficients, not the exact native-geodesic field. Bone/muscle mesh proxies
are positioned in normalized subject section coordinates, not registered to
medical imaging or fitted as actual internal organs. They are separate
inspection artifacts with FMA IDs and source provenance; they do not supply
final surface triangles. The atlas is a sparse subset, not a complete
articulated skeleton, and there is no individual skeletal or breast tissue
identification from a single photograph. Limb joint axes remain landmark
inferences. Profile support comes from the Raw HighPoly, not independent
tomographic measurements; photographic observations fit the deformation.
No anatomical quality superiority is assumed.

## Validation

Tests exercise actual source reference meshes, shared section continuity,
angular support, persistence, no unsupported limb envelope, numerical
convergence and v2/v3 geometric differences on the same asymmetric torso.
The existing actual desktop/Blender three-method test runs on controlled
injected evidence; the verification script also exports the v2 control,
v3 result, profiles, atlas reference proxies and optional contact analysis.
Private subject photographs and caches are unavailable here. The exact
reason for the user's previous partial result cannot be inferred from its
screenshot; the result diagnostics warnings remain authoritative. Real-photo
anatomical accuracy and dense-mesh performance must be measured locally.

Atlas reference OBJ and USD export embeds the source attribution, license and
modification notice. Existing subject-mesh exports are unchanged. The final
postXP status tooltip exposes persisted warning reasons; a warning is not
silently suppressed or reclassified by AGE v3.

### Initial controlled comparison (commit c47e0a0, Windows CI 48334533722)

- Common synthetic shell: v3 preserved 162 vertices / 320 triangles, one
  component, no open boundary or crossing pairs, final relative residual
  8.47e-6. Chart overlap 440/1024, depth RMS .06786245 versus v2 .05229440
  in prior identical shell runs. This is a regression in chart agreement,
  not proof of better anatomy.
- Same connected asymmetric torso, direct v2/v3 comparison: both 260 vertices
  / 480 triangles, one component, zero crossing pairs. Normal tangency RMS
  .02948021 -> .02922269; directional residual RMS .01063412 -> .01073257;
  displacement-gradient RMS .05334520 -> .05709268; transverse displacement
  RMS .01012331 -> .01097259. v3/v2 geometric RMS difference .00366475.
  Neither fixture constitutes photographic anatomical ground truth.


## v3.1 articulated structural extension

The existing qualified 13-part atlas and subject-profile implementation is retained. The separate CC BY-SA 2.1 JP data module `age_atlas_extended.py` adds 22 pinned source-derived reference parts: first/twelfth ribs, T6, sacrum, clavicles, clavicular pectoral parts and bilateral humeri, radii, ulnae, femora, tibiae and fibulae (35 total available parts). Source triangle counts, Git blob identifiers and original bounds are retained. The source long-bone superior/inferior 8% end-slice centroid proxies provide approximate pose anchors; these are not measured joint centers. The additional geometry is clustered at 2–8 mm (max extent/24 constrained to that range), quantized to 0.1 mm, with collapsed and duplicate triangles removed. No native mesh reduction is applied. Atlas source pose coordinates are x-left, y-posterior, z-superior. Torso uses independent shoulder/hip width and longitudinal scaling; long bones use articulation-to-articulation alignment in the subject pose. Missing native profile support does not generate a phantom bone. Atlas meshes remain inferred and are not registered to medical imaging.

Actual mapped bone/muscle vertex clouds now contribute a smooth proximity-dependent mobility adjustment, `(1+.25*muscle)/(1+.25*bone)`. The Gaussian width derives from the subject's local profile scale. This is a soft numerical heuristic, not measured tissue stiffness or a quality constraint. The optimized residual solver itself, observations, chart identities and native topology remain unchanged. Actual mapped atlas components and their per-face FMA ownership are persisted; adapted bones use fitted segment endpoint transforms, not soft-tissue deformation. Final provenance and Geometry Inspector expose the two support fields. Existing v2 and v3 profile-only results remain replayable; v3.1 can be replayed with `--compare-structural` to remove only mapped bone/muscle guidance while preserving all profile parameters and photographic evidence. The 35-part source is still a partial reference, not a complete skeleton or a fitted medical model; no individual breast gland, fat layer or organ is inferred as ground truth.
