# Experimental postXP

Import a photograph, select it, and click **Experimental postXP**. The project reuses a compatible Raw HighPoly for that photo and the current HighPoly options, including the selected grid. When the project has no match, it runs the native CPU pass with those settings. The desktop then computes the registered normal predictions and front/back depth internally.

The first run uses the installed [XP CPU runtime](M7_XP_SETUP.md). Update an older XP runtime with the current installer to install the pinned DSINE and Metric3D V2 assets. The standard runtime installation covers all three sources. Prediction and reconstruction run locally.

**Diagnostics & Settings → postXP options…** accepts the normal sources, depth-reference weights and surface raster size.

```json
{"sources":["S1","S2","S3"],"weights":[0,25,250],"resolution":512}
```

The defaults are all three sources at weight 25 and resolution 512. The raster size refers to the original square model crop. S0 and every generated source and weight appear individually in Results. Select one and use **Export 3D** for OBJ or OpenUSD. OBJ coordinates are X right, Y up, Z forward. The viewport may use a display proxy and the export reads the full stored triangles.

## Registered evidence

The workflow uses the EXIF-oriented photo, the native subject crop and mask, and shoulder/hip landmarks when available. It estimates the torso from the subject’s projected proportions when the pose model cannot locate those joints. The fallback is approximate for close-cropped photographs and unusual poses. The original source image and raw result remain in the project.

`postxp-cache` stores the registered solid reference and each predicted normal map separately. Changes to the target, crop, inputs or relevant settings invalidate the affected cached evidence. Changing the normal source or depth-reference weight can reuse intermediate data where its inputs match. Legacy postXP surfaces in Results remain viewable and exportable.

## Method and limitations

The CPU solver fits one depth per anterior pixel. It minimizes weighted tangency residuals from both ends of each grid edge with a Cauchy weight based on disagreement with the broad reference direction. A screened least-squares term softly anchors the depth to a low-pass native front raster. The kernel standard deviation is 0.045 in XP units. Weight zero uses the low-pass field only to set the average depth of each connected component. The solver generates new triangles on the valid image domain. S0 retains original native triangle connectivity wherever face centers lie on the selected anterior half.

The mask threshold is inherited from the original reconstruction. The estimated torso polygon defines the measurement support and limits overlap with the arms. Its cut boundaries and the depth-map representation leave the back and side closure unobserved. The reported front-to-back reference volume is a normalized depth integral over that support. It is not a physical volume or a hard volume constraint. Predicted surface normals cannot establish absolute depth or resolve multiple depth layers along a camera ray. Disagreement across normals, shadows and garment seams can become integrated relief.

The solver is original Human3D code using the existing SciPy dependency. The upstream BiNI repository is GPLv3 and its source is not incorporated.
