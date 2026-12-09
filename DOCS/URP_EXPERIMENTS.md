# URP experiments

No new geometric experiment has been executed at the initial checkpoint.
B00 native PIFuHD, B01 Cut & Replace, B02 Shrinkwrap, B03 AGE v3, and U00–U05
remain to be compared on identical inputs. The URP native-only checkpoint
is a B00 adapter, not U00. Do not infer anatomical fidelity from mesh
publication or from legacy controlled-fixture results.

## Native runtime parity (URP1)

`tools/qualify_urp_native.py` compares the actual legacy raw and URP native
paths on identical input and grid. It saves full OBJ meshes, exact array
comparison, bidirectional nearest-vertex distances (not point-to-surface),
resource diagnostics and native-normal artifact provenance. No actual-model
comparison result is available yet. B00–B03/U00–U05 remain pending.

## Source evidence and initial camera solver

Controlled local Python/SciPy experiment (same fit_camera implementation):
33 synthetic noncoplanar points, scale 225, image translation (181, 98),
orientations 0/35/90/150/180 degrees yaw with 12/-7 degrees additional
rotation. Weighted RMS: 4.0874e-14, 3.4589e-14, 1.9202e-14, 2.1918e-14,
6.4769e-14 pixels respectively; maximum rotation-element error 4.45e-16.
Displacing two observations by (90, -65) pixels produced RMS 25.5150.
Exact native crop roundtrip (including negative crop origin) PASS;
coplanar reference rejected as unidentifiable. This establishes only
synthetic camera recovery, not real-photo calibration or articulated
registration. The provisional learned-pose Z gauge is not native depth.
