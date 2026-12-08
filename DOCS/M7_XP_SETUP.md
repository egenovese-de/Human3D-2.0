# Install the HighPoly and postXP CPU runtime

Use the `test` branch and 64-bit Python 3.11.9. Run `Setup-Human3D.ps1` once for the desktop and pose runtime. Read the [XP backend terms](M7_XP_BACKENDS.md) and [DSINE license](https://github.com/baegwangbin/DSINE/blob/ef0c2afa32b4dd19cb8ca4567c652802cd92591c/LICENSE) before the opt-in install. The XP runtime is separate from the desktop Python environment. Budget 6 GB of free disk space for installation and downloads. Model initialization and inference on the Linux qualification host peaked around 4 GiB of process memory.

From the extracted project directory in PowerShell, run once:

```powershell
$env:PYTHONPATH = "$PWD/src"
& .\.venv\Scripts\python.exe tools/setup_xp.py --accept-noncommercial
.\Launch-Human3D.cmd
```

Setup downloads and verifies the PIFuHD code and weights by SHA-256. Add `--with-optional-normals` to install DSINE and Metric3D V2 after reviewing their upstream terms. It creates `local-data/xp/python`, runs real inference on a pinned synthetic fixture, validates the mesh and writes `ready.json`. Rerunning setup reuses hash-verified downloads. A working directory with a space in its path is supported by argument passing. If using a separate writable disk, pass `--home <path>` and set `HUMAN3D_XP_HOME` to that same path before launch.

On Linux, use the regular app Python environment and run:

```bash
PYTHONPATH=src python tools/setup_xp.py --accept-noncommercial
PYTHONPATH=src python -m human3d.empirical_desktop
```

Use **Import Photos**, select the target and choose **Experimental postXP_MU**. The engine retrieves or generates its HighPoly reference automatically. Prefer a single, fully framed person. If several people are confidently detected, the attempt reports ambiguity. The XP label identifies local CPU execution. All inference stays on the machine. Stage names describe current work rather than elapsed-time estimates. Cancel stops the worker and leaves earlier results available.

Select a result in the result list. Use Clay, Wireframe, orbit/zoom/pan and Compare Photo. Export 3D writes the complete selected HighPoly or postXP_MU mesh as OBJ or USD. In Blender, use **File → Import → Wavefront (.obj)** with Forward **-Z**, Up **Y** to obtain world +Z up and -Y front. The geometry uses a normalized scale and contains no production rig, UVs or textures.

The runtime downloads public materials during setup. Inference requires neither a network connection nor credentials. Use the error detail under Diagnostics & Settings to distinguish missing/corrupt setup assets from image admission failures.
