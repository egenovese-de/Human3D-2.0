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
