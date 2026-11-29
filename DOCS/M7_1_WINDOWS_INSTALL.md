# Windows installation and upgrade — M7.1

Version 0.3.0a8 (candidate). Use the ZIP produced by the Windows job for an exact qualified revision, not an arbitrary source snapshot. Windows Server CI is not physical Windows 11 evidence.

## Clean installation

1. Install CPython 3.11.9 x64 with the Python launcher (`py -3.11`).
2. Download the Windows artifact from the [candidate workflow](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46284859266) when the job has succeeded. Extract the contained Human3D Windows ZIP into a writable user folder.
3. Open PowerShell in the extracted folder and run `powershell -ExecutionPolicy Bypass -File .\Setup-Human3D.ps1`.
4. Run `Launch-Human3D.cmd`. The startup preflight verifies local pinned assets and disables Generate 3D until the selected engine is ready.

Network access is required for the first dependency/asset provisioning. With the required assets and dependencies already provisioned, readiness and normal reconstruction do not download assets. The project and photographs stay local.

## Upgrade an existing M7 installation

Close Human3D. Back up the complete application folder and any project folders (projects may also be located elsewhere). Extract the candidate archive separately. Overlay only the distributed files onto the existing installation: src, DOCS, provisioning script, dependency lock, pyproject.toml, Setup-Human3D.ps1, Launch-Human3D.cmd, license/readme and M7-REVISION.txt. Preserve the existing `.venv`, `local-data` and project folders. Do not use a mirror/delete synchronization. Rerun Setup-Human3D.ps1 from the existing folder, then Launch-Human3D.cmd. The revision and old results remain identifiable; an earlier revision's output is historical, not a new reconstruction.

For missing/corrupt anatomical assets in a running desktop, use Setup / Repair. If the application cannot start because a dependency is missing, rerun the PowerShell setup. Diagnostics & Settings shows detailed failures. Existing setup and launch logs are under local-data.

## Rebuild from exact source

From a checkout of the candidate revision, using the pinned environment and `PYTHONPATH=src`, run `python tools/package_m7.py dist`. The packager uses git archive at HEAD and embeds its exact revision stamp. Do not package private photos, .venv, runtime model weights or generated geometry.

Do not deploy this candidate as qualified until the associated CI run and qualification report pass.
