# M8 qualification

| Gate | Decision |
| --- | --- |
| G1 Canonical mesh transfer | Failed on external-source geometry. The MakeHuman control met surface thresholds but missed regional thresholds. The equivalent-stance requirement for external assets remains open. |
| G2 Articulated transfer | Blocked by G1. The source-direction control diagnoses rest-stance sensitivity. |
| G3 Single-view XP | Blocked by G1/G2. |
| G4 Multi-view XP | Blocked by G1–G3. |
| Application | No M8 desktop build qualified. Existing Generate 3D, Generate XP and Generate Hybrid use the inherited XP.1 code. |
| Blender | Actual M8 canonical USD exported and imported into Blender 4.5.3 LTS. Verified 13,380 body vertices, 13,378 faces, one UV layer, 53,512 indexed UV corners, 163 joints, preserved joint associations and normalized weights. Joint rotation deformed the mesh. An edited scene saved and reopened. |
| Pose export | M8 target-pose replay, export and Blender import are blocked by G1/G2. |
| Regression | 112 Linux tests passed, including three M8 section/volume tests. [Cross-platform code checkpoint checks](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47656851252). |
| Performance | Linux single-threaded CPU on the representative authored stance control measured 34.44 s end-to-end including setup and persistence, 25.96 s in the fitter, and 733 MiB peak process RSS. Blender scoring ran separately. Windows 11 CPU timing and memory for M8 remain unmeasured. |

The most recent qualified desktop source is XP.1 commit `aea15a0619a9e366d620232d0ed61a40a3a2a79d`. Historical Windows Server 2022 qualification measured 99.08 s fresh and 60.59 s cached XP plus Hybrid, 634 MiB peak sampled app RSS and 3.76 GiB peak for the fresh XP child. See [XP.1 qualification](M7_XP1_QUALIFICATION.md).

## Launch from VS Code on Windows

Run in a PowerShell terminal in the existing repository. The commands open the inherited desktop on a separate worktree. The experimental fitter is exercised from the command line as described in the [benchmark](M8_BENCHMARK.md).

```powershell
git fetch origin development/m8-regional-xp
git worktree add --detach ..\Human3D-M8 FETCH_HEAD
Set-Location ..\Human3D-M8
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Setup-Human3D.ps1
.\Launch-Human3D.cmd
```

Setup uses Python 3.11.9 x64. Existing installation troubleshooting is in [M7 Windows install](M7_WINDOWS_INSTALL.md).
