# Anatomical Guidance Engine (AGE), experimental

## Scope and reproducibility

AGE is a third surface application method. Cut & Replace and Blender Shrinkwrap
retain their original code paths. The photo view/normal/chart cache keys are shared.
AGE v3 includes a small attributed BodyParts3D anatomical reference atlas, separate
from the subject mesh. It does not fit/replace the subject using a population skin
template or MakeHuman; it works on the native mesh and integrated photographic charts.
See [AGE v3 anatomical representation](AGE_V3.md) for asset provenance, scope and limitations.

Baseline: `348b0469ddadfa3c99c0df129fc94f299601f90a`.
The first AGE revision `3c70f9651c159f751749900c6da660b6144db9ec` and
[its controlled fixture run](https://github.com/egenovese-de/Human3D-2.0/actions/runs/48317322075)
are retained, including the failed geometric outcome.
[Original fixture artifacts](https://github.com/egenovese-de/Human3D-2.0/actions/runs/48317322075/artifacts/16294050225)
contain the native mesh, common chart, all three method outputs, project results and
AGE ablations. These are synthetic data, not private human photographs.

Select **Diagnostics & Settings → postXP options → Surface application method →
Anatomical Guidance Engine (AGE)** and run Experimental postXP. The same dependent
artifact selectors, Geometry Inspector and native OBJ/USD export are available.
AGE publishes initial/adapted anatomical scaffolds, directional observation
regions, the volumetric field surface and final SuperMesh. Scaffold cages are
diagnostic reference envelopes, not actual reconstructed bones or tissue.

## Mathematical representation

Pose-relative frames are inferred from available landmarks and native cross-sectional
extent. Thorax, abdomen and pelvis have independent anterior/posterior and left/right
sector coefficients, plus translation, longitudinal, lateral, depth and mixed terms.
The head/neck/limb implementation is scaffold-level. Missing pose leaves an explicitly
unassigned geometric frame; no specific anatomy is fabricated. Native topological
distances and attachment relationships blend neighboring frame influences. Directional
observation precision distinguishes camera depth from separately observed silhouette
motion. Normal observations contribute edge tangency in the coefficient and residual
systems. The local radial-strain prior encourages transverse coupling softly; it
does not prescribe proportions or symmetry.

### Numerical correction from v1 to v2

The initial controlled shell run gave 150 transverse intersection pairs with normals
and zero without normals. The normal tangency energy is homogeneous in deformed edge
length: collapse can satisfy it. The original residual regularizer acted on residual
gradients alone, leaving the extrapolated volumetric field insufficiently constrained.
Revision v2 adds a native-metric, direction-dependent elastic energy on displacement
gradients to the volumetric fit and the total displacement in the residual solve.
It uses the same native edge metric and relative mobility representation, with equal
unit weighting to the tangency residual scale rather than tuning to a target
anatomical metric. Both length and volume may change; there is no hard strain bound,
intersection filter, anatomical gate or fallback. Results are published even when
diagnostics reveal poor geometry.

## Replay the controlled ablations on your own persisted AGE result

From the same Python environment as the desktop:

```powershell
python -m human3d.xp.age_replay "C:\path\to\project" --result AGE_FINAL_RESULT_ID --output "C:\path\to\new-ablation-folder"
```

The output directory must be new. The replay verifies saved artifact hashes, loads
the exact scaffold and directional observations, and exports full AGE, without the
additional constructive normals, and without the anatomical relationship mechanism.
The already reconstructed photographic charts are unchanged in each ablation.
Use `--intersections` explicitly for expensive full-resolution contact diagnostics.
The module loads saved v2 or v3 frames, preserving the corresponding representation;
other incompatible revisions are refused rather than silently mixing algorithms.
Each case publishes a volumetric-field OBJ, adapted scaffold OBJ, final OBJ and
numeric provenance; reports identify source artifacts and solver status.

The controlled CI experiment runs the actual three production methods against the
same synthetic shell reference and chart; a separate connected asymmetric torso
fixture tests the field. No PIFuHD or learned-normal inference is executed in these
fixtures, and the actual Blender modifier is used. Sampled resource figures are
working-set observations, not guaranteed target-system peaks. None of the metrics
is an anatomical acceptance condition. For E01–E09 on real subjects, use the
private project on the Windows desktop; the photographs and caches are not in the
repository or current project attachments. Full-resolution resource usage and
individual anatomical fidelity remain unverified. AGE still relies on the native
surface topology, approximate chart visibility and approximate silhouette
correspondence. It is not a medically detailed anatomy model or a guarantee against
self-intersection.
