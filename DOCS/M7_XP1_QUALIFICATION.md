# M7-XP.1 qualification

## Functional and structural

The application action executes on the existing Qt reconstruction worker. It publishes only after rig replay, USD export and artifact validation. Raw XP and A/B results remain independent. The interface exposes the initial MakeHuman, native fit, registered XP, canonical and posed Hybrid inspection. Export is limited to final canonical or target representations.

Linux desktop verification exercised real archived-XP reuse through Generate Hybrid, switched each inspection representation, and exported both final USD files. The archive cache passed exact image, raw OBJ and backend provenance checks. All 109 repository tests passed on Linux.

The USD binding check compared both exported meshes with the frozen source and canonical result. It verified all 19,158 internal vertex identities, 13,380 exported body vertices, 13,378 body faces, 21,334 UV coordinates, 53,512 indexed UV corners, 163 joint paths and the exact per-body-vertex skinning associations within float32 precision. Helper geometry omitted by the existing USD body remap remains part of the internal frozen template. Runtime target pose replay matched the fit to numerical tolerance.

The Blender 4.5.3 qualification imports the actual canonical and target USD files. It checks UVs, skeleton binding, normalized weights, pose animation, real mesh deformation after joint rotation, a vertex edit and editable scene save/reopen. The stage evidence distinguishes inherited contacts from any new intersections rejected during geometric fitting.

## Platform coverage

The application path is CPU-only. Peak process memory and CPU wall times are measured separately in platform logs. The CI runner is Windows Server 2022. The physical Windows 11 workstation is a separate acceptance environment.

- [Windows desktop and Blender verification workflow](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47630761463)
- [Cross-platform required checks](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47630761542)

The qualified application revision is `aea15a0619a9e366d620232d0ed61a40a3a2a79d`. The Windows workflow passed launch from the extracted source package, 109 regressions, real CPU XP generation followed by Hybrid, a cached second run, stage inspection, and canonical/target USD export. The fresh run took 99.08 seconds. The cached run took 60.59 seconds. Peak sampled app RSS was 634 MiB, and the fresh XP child peaked at 3.76 GiB. Guarded FFD took 29.08 seconds in the fresh run, including crossing checks. The local refinement evaluation took 10.08 seconds. These timings describe the hosted runner.

Blender imported both Windows USD files with 13,380 vertices, 13,378 faces, one UV layer and 163 bones per asset. The armature deformed the mesh after a joint edit. The maximum absolute normalized skin-weight sum error was 4.47e-8. Both editable scenes reopened. Linux Blender additionally produced an articulated heavier-case render and reopened its canonical and posed assets. Linux desktop cache reuse on this same revision took 45.61 seconds on the heavier frontal fixture, with 827 MiB peak sampled app RSS.

The verified Windows bundle includes package `Human3D-0.3.0a8-windows-aea15a0619a9.zip` with SHA-256 `1cf8d4e8c32ac08644f33ca08443cfaf067f162c1454c6729cf2ae57ec95c86a`.

- [Verified Windows package, USD and Blender qualification evidence](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47630761463/artifacts/15979268634)
