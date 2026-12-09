# Independent photographic surface integrity audit (Architecture C)

This opt-in CPU diagnostic is separate from reconstruction. It reads a persisted target-identity chart and its exact Raw HighPoly parent and normal cache. It uses the unchanged production normal system, integration and triangulation primitives, reproducing the current orchestration; B omits only the native interval argument. No MakeHuman, predictor inference, trimming, stitching or production solver changes.

Close the desktop before writing diagnostic artifacts. Activate the existing application Python environment, then run:

```powershell
python -m human3d.xp.postxp_integrity "C:\path\to\project" --photo 07_braccia_alzate.png --vertices 580397 --triangles 1152398
```

If several charts match, specify the exact original chart ID with `--result ID`. The current tool supports target-identity full visible-surface charts, not transformed supporting charts. The normal cache and original chart cache must exist. The exact native layer cache is reused when present; otherwise only the verified raw mesh is rasterized. No normal or PIFuHD inference is repeated.

Reopen the project, select either new Integrity audit result, then select the source photograph, Full body / target visible surface and A or B in Processing stage. Use Native detail to inspect original triangle geometry. The A and B results share a new diagnostic attempt and reference the original chart. A uses existing immutable mesh storage if bitwise equal. The existing original result and production workflow are untouched.

The result folders include integrity-A.npz / integrity-B.npz and JSON reports. A (legacy interval connectivity) stores the shared foreground, valid normals, domain, native front and second-nearest depths, original field, graph and mesh labels, actual axis-edge eligibility, reason bitfields, per-edge native interval gap and depth jump, triangle rejection, diagonal choice, unused samples, graph component sizes, reference counts and mean depths. B records the same variant-specific maps and newly allowed edges connecting different A components. The variant matching the persisted chart's policy (A for pre-policy historical results, B for corrected default results) additionally compares persisted native and proxy mesh connectivity, proxy components joining native components and native components not represented by the proxy and numerical reproduction of the original. Component labels are spatially indexed in raster coordinates; -1 is outside/unreferenced. Triangle rejection 0 = accepted, 1 = missing corner, 2 = rejected cardinal edge; first axis selects the two triangles. Edge reason bitfields are documented in the report: missing/invalid depths are explanatory flags, not necessarily exclusions. A's secondary raster is second-nearest intersection, not guaranteed anatomical rear. The prior is zero at unsupported samples and meaningful only where observed.

Older caches do not save the pre-normal regional domain. If foreground and valid-normal intersection reproduces the cached active mask, the full foreground is used; otherwise the exact active sample set is recovered from the cached depth field and pre-normal exclusions are explicitly unknown. A reproduction differences are reported, not used as a quality gate. B is now the default production policy after the real-photo validation; newly connected edges can still cross genuine occlusions. The explicit A/B audit remains available. Correlate the saved maps with the source photo and native depth before classifying individual boundaries.

Unit fixtures establish numerical equivalence with solve_chart and isolated graph/mesh fragmentation on controlled arrays; they are not evidence about the user's real photograph.
