# Experimental postXP

Import a photograph, select it, and click **Experimental postXP**. Choose the registered evidence `.npz` when prompted. The action uses the saved native HighPoly and runs without the neural runtime. If the project has no compatible Raw HighPoly, the evidence can supply the archived native arrays. The SHA-256 of the selected original must match the registration. **Generate HighPoly** still runs the existing HighPoly pipeline.

**Diagnostics & Settings → postXP options…** accepts the normal sources, depth-reference weights and surface raster size. Saving also opens the evidence-file picker so the evidence can be changed for a different photograph.

```json
{"sources":["S1","S2","S3"],"weights":[0,25,250],"resolution":512}
```

The defaults are all three sources at weight 25 and resolution 512. The raster size refers to the original square model crop. The smaller torso polygon occupies a subset of that raster. S0 and every generated source and weight appear individually in Results. Select one and use **Export 3D** for OBJ or OpenUSD. OBJ coordinates are X right, Y up, Z forward. The viewport may use a display proxy and the export reads the full stored triangles.

## Registered evidence

An NPZ contains a Unicode JSON scalar called `manifest` with `schema: 1`, `photo_sha256`, `native_grid`, `crop_xyxy`, `mask_threshold`, and `torso_polygon_xy`. Provide the optional `native_sampling` object with `coarse`, `tolerance` and `margin` when the experiment needs a specific baseline. The crop and polygon use EXIF-oriented photo pixels. `subject_mask_png` contains the exact registered foreground probability PNG as a byte array. `S1`, `S2`, and `S3` are H×W×3 front-normal arrays coextensive with the square crop in the XP coordinate basis. The optional `native_vertices` and `native_faces` arrays provide the original native mesh if it is absent from the project. Without a project match or archived native geometry, the action reports missing evidence.

The reference project archive is separate from application code. It carries the selected photo’s calibrated crop, saved models’ outputs and native mesh. It does not contain model weights.

## Method and limitations

The CPU solver fits one depth per anterior pixel. It minimizes weighted tangency residuals from both ends of each grid edge with a Cauchy weight based on disagreement with the broad reference direction. A screened least-squares term softly anchors the depth to a low-pass native front raster. The kernel standard deviation is 0.045 in XP units. Weight zero uses the low-pass field only to set the average depth of each connected component. The solver generates new triangles on the valid image domain. S0 retains original native triangle connectivity wherever face centers lie on the selected anterior half.

The mask threshold is inherited from the original reconstruction. The polygon separates the torso from overlapping arms and defines the measurement support. Its cut boundaries and the depth-map representation leave the back and side closure unobserved. The reported front-to-back reference volume is a normalized depth integral over that support. It is not a physical volume or a hard volume constraint. Predicted surface normals cannot establish absolute depth or resolve multiple depth layers along a camera ray. Disagreement across normals, shadows and garment seams can become integrated relief.

The solver is original Human3D code using the existing SciPy dependency. The upstream BiNI repository is GPLv3 and its source is not incorporated.
