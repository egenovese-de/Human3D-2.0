# M7-XP qualification

The application code was exercised locally on Linux x86-64 using the actual PySide6 desktop, torch CPU and Blender. Windows CI validates on Windows Server 2022. The Project Lead's physical Windows 11 / i7-1355U workstation requires independent operational and visual acceptance.

The Linux GUI run selected a valid target alongside an unrelated blank, executed real PIFuHD inference, opened all view presets and wireframe, exported OBJ, reopened the result without inference, and cancelled a second attempt. It passed with 10,185 vertices and 20,366 faces. Blender 4.3.2 imported the OBJ and preserved face connectivity and vertex order. Largest transformed coordinate discrepancy was 6.72e-8 native units. The editable blend saved and reopened with the same geometry. The Linux suite passed 106 tests.

The [Windows qualification workflow](https://github.com/egenovese-de/Human3D-2.0/actions/workflows/m7-xp.yml) builds and launches the source distribution, performs actual CPU inference through the desktop, then verifies OBJ export in Blender. Its artifacts contain the native launcher capture, the exact source distribution and run-specific diagnostics.

See [M7_XP_RESULTS.md](M7_XP_RESULTS.md) for reconstruction quality independently of functional qualification.
