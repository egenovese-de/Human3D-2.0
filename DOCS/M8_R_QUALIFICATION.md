# M8-R qualification

## Gate outcome

| Gate | Outcome |
| --- | --- |
| R0 Exact correspondence | Passed the synthetic capacity test. The six valid references passed rebind and the prescribed articulation check under the guarded sparse solution. |
| R1 Cross-topology | Qualified on the controlled MakeHuman-derived cohort using the corrected compartment protocol. The altered triangulations retain the same piecewise-linear reference surfaces. |
| R2 Independent anatomy | Asset acceptance failed. The available external meshes do not establish equivalent articulation or homologous anatomical frames. No independent shape result was admitted. |
| R3 Automatic anatomical correspondence | Blocked by R2. |
| R4 Cached XP geometry | Blocked by original G1. |
| Original G1 | Not qualified. Independent canonical transfer remains unverified. |
| Original G2–G4 | Blocked. The research branch has no newly qualified desktop revision. |

**Architecture selected for the next experiment:** use native MakeHuman initialization, then fit robust area-weighted forward and reverse triangle correspondences with sparse regularization. Apply independent anatomical restrictions and local contact backtracking. Transport the locator field and validate rebind and articulation. Retain regularized FFD as a comparative baseline. Full independent anatomical surface retargeting and automatic guide localization require the R2 fixture cohort.

## Independent-reference intake

| Available diagnostic fixture | Largest segment-direction difference | Segment |
| --- | ---: | --- |
| Average female Blender sculpt | 32.62° | Left forearm |
| Heavier female derivative | 24.74° | Left forearm |
| Athletic male Blender derivative | 32.49° | Left forearm |

The first and third rows come from two Blender sculpt families. The middle row derives from the first family. Direction differences exceed the provisional 1° criterion. The archived guides do not verify axial twist, hand and foot orientation, or landmark homology. These assets remain useful for measurement probes. They cannot provide the requested subject-disjoint canonical qualification.

The published G6 bundle excludes its restricted Family B geometry. FAUST requires an account and offers non-watertight scans, so admission would also need a documented closure strategy for volume measurements. 3DBodyTex requires institutional license sign-off before download. Neither dataset was downloaded. [G6 archive policy](https://github.com/egenovese-de/Human3D-2.0/blob/lab/g6-geometry-capacity/tools/g6/package.py) · [FAUST access](https://faust-leaderboard.is.tuebingen.mpg.de/) · [3DBodyTex access](https://cvi2.uni.lu/3dbodytexv1/)

The missing input is a licensed set of independent subject meshes with equivalent verified rest articulation and homologous 3D landmarks. Target four subjects for tuning and four different subjects for qualification. Obtain or build that set, verify rest frames with hand and foot orientation, then run R2 before starting R3. The original task backlog stays gated on independent G1.

## Regression, Blender and CPU

The local Linux regression suite passed 121 tests. The representative R0 combined run took 54.09 seconds end-to-end including loading the native registry and persisting outputs. Its peak RSS was 694 MiB. Initial R1 lanes took roughly 109–142 seconds per fixture. Measured R1 RSS remained below 279 MiB. The physical Windows 11 desktop was outside this experimental qualification.

Blender 4.5.3 imported the R0 combined guarded USD. The separate USD check verified exact body vertex ordering and connectivity, 53,512 indexed UV corners, skinning associations and 163 joint paths. The actual Blender scene deformed after an armature edit and reopened after saving a mesh edit. No routine render was generated.

The qualified application remains XP.1 at `aea15a0619a9e366d620232d0ed61a40a3a2a79d`.

[Cross-platform application regression for the final code checkpoint](https://github.com/egenovese-de/Human3D-2.0/actions/runs/47663333062)
