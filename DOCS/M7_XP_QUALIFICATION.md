# M7-XP qualification

The application code was exercised locally on Linux x86-64 using the actual PySide6 desktop, torch CPU and Blender. Windows CI validates on Windows Server 2022. The Project Lead's physical Windows 11 / i7-1355U workstation requires independent operational and visual acceptance.

The final Linux GUI run selected a valid target alongside an unrelated blank, executed real PIFuHD inference, opened all view presets and wireframe, exported OBJ, reopened the result without inference, and cancelled a second attempt. It passed with 10,185 vertices and 20,366 faces. Blender 4.3.2 and Blender 4.5.3 each imported the OBJ and preserved face connectivity and vertex order. Largest transformed coordinate discrepancy was 6.72e-8 native units. The editable blend saved and reopened with the same geometry. The Linux suite passed 106 tests.

The [Windows qualification workflow](https://github.com/egenovese-de/Human3D-2.0/actions/workflows/m7-xp.yml) builds and launches the source distribution, performs actual CPU inference through the desktop, then verifies OBJ export in Blender. Its artifacts contain the native launcher capture, the exact source distribution and run-specific diagnostics.

See [M7_XP_RESULTS.md](M7_XP_RESULTS.md) for reconstruction quality independently of functional qualification.

## Qualified Windows build

The Windows Server 2022 workflow completed on application revision `dcde0a7c30908c7c62dd2ff33d4f0ab6a047db53`. It installed and launched the extracted ZIP, verified the external runtime with real inference, reconstructed through the Qt action, reopened the result, tested cancellation, and exported OBJ. Actual application inference produced 21,372 vertices and 42,740 triangles in 37.95 seconds with a 3.76 GiB worker peak. Qt reported a maximum timer gap of 0.274 s and cancellation completed in 0.47 s. These runner timings do not establish Windows 11 workstation latency.

Blender 4.5.3 imported all vertices and triangles with the declared coordinate orientation, preserved connectivity, and saved and reopened the scene. The maximum coordinate discrepancy was 7.47e-8 native units. The initial workflow exposed an incorrect axis preset in the test. The corrected preset passed the subsequent Windows and Linux roundtrips. The final workflow also validates peak process memory measurement.

Required Windows and Linux checks both passed, including 106 tests in the Windows desktop workflow. The XP revision's Linux desktop continued to produce validated A and B results on a single frontal target through the unchanged Generate 3D action. The shared session measured 52.71 s for A and 19.26 s for B, with sampled app RSS peaks of 393 and 650 MiB. Those are representative, sequential desktop measurements. The full A/B matrix used fresh projects and is separately recorded.

Artifact `15978301206` includes the exact Windows source package `Human3D-0.3.0a8-windows-dcde0a7c3090.zip` with SHA-256 `13bf1b0886e151f42cd56ccaf1d1b13f6bd77ff98146c434ded4b86aef2150eb`.

- [Windows desktop and Blender roundtrip](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47626436761)
- [Verified Windows package and evidence](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47626436761/artifacts/15978301206)
- [Linux and Windows required checks](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47626436845)
