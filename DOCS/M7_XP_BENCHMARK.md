# M7-XP comparative protocol

The cohort is external to MakeHuman. Blender Studio Human Base Meshes 1.3.0 supplies the male and female realistic sculpts. A deliberately heavier third identity changes the female scaffold's torso width and front-to-back thickness, height and limb proportions. It is an independent parameterization of the cohort geometry, but shares topology and source design with the female subject. The benchmark uses three adult synthetic identities, two independent base sculpts and four target conditions per identity. It makes no claim to independent human scan coverage.

The procedural garment colors leave exact body surface ground truth, so this cohort does not measure loose clothing geometry. Each case stores the target, exact camera-to-world matrix, orthographic span, mesh, SHA-256 and pose. The articulated case has a displaced forearm/wrist and lower leg. None of the engines receives camera, pose, truth geometry or additional photos. A and B run in fresh projects on the pinned M7.1 baseline. Missing target pose is retained as a coverage failure. XP preserves its actual native posed mesh.

## Reproduce

Download [the versioned Blender bundle](https://mirror.blender.org/demo/asset-bundles/human-base-meshes/human-base-meshes-bundle-v1.3.0.zip), verify SHA-256 `52f8784cac3a12e2f53156e61f921eff609bde0d15167b190ddd32130e346a80`, and extract the blend. The example uses Linux with Blender 4.3.2 and this branch's normal and XP runtimes.

```bash
export PYTHONPATH=src QT_QPA_PLATFORM=offscreen OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
blender -b /path/to/human_base_meshes_bundle.blend -t 4 --python-exit-code 1 \
  --python tools/xp/make_fixtures.py -- \
  52f8784cac3a12e2f53156e61f921eff609bde0d15167b190ddd32130e346a80 /path/to/fixtures
python tools/xp/run_xp.py local-data/xp /path/to/fixtures
python tools/xp/run_baselines.py /path/to/fixtures local-data/m7-runtime \
  a64089b9b4fc83408565cdb75462930e260aad20
blender -b -t 4 --python-exit-code 1 --python tools/xp/evaluate_blender.py -- \
  /path/to/fixtures /path/to/benchmark
```

To reconstruct under an exact historical engine source checkout, set `PYTHONPATH=/path/to/baseline/src` only for `run_baselines.py`. `--keep-usd` keeps exported targets for textured Blender inspection. `--cold` runs each XP photograph in a separate process.

## Alignment and outcomes

A/B use their estimated yaw to express pose geometry in camera coordinates. XP is already camera-relative. The pose, camera yaw and geometry errors remain in the measurement. Each result gets a uniform independent height normalization and bounding-box centering. Ground truth is represented in the corresponding camera coordinates. No optimized rotation, correspondence warp or non-rigid alignment is used. Absolute metric scale is unknown for all three production inputs. Raw XP silhouette metrics additionally project the native geometry through the recorded crop transform without height or center fitting.

Surface measures use two sets of 6,000 area-weighted triangle samples and exact nearest-triangle distances via Blender BVH. Visibility is assigned by first-hit target-view ray against the corresponding sampled surface. Heights, surface measures, larger horizontal closed-loop section perimeters, and normalized contour errors use unit-height space. Horizontal sections are anatomical region proxies. Target-aligned and held-out silhouettes use the same orthographic raster bounds. Held-out yaw is 135° and 245° in world coordinates. Landmark reprojection requires matched, independently labeled landmarks on all three predicted surfaces. It is intentionally unavailable for this benchmark.

The comparative renders import height-normalized OBJ exports from the actual fixture and engine mesh arrays, with fixed lighting, material and orthographic framing. Native OBJ remains separately available. Front, side, rear and three-quarter views use subject-world angles derived from the recorded fixture camera. Frontal cases also include torso close-ups. The benchmark includes controlled realistic geometry with synthetic color and backgrounds. It is one experimental cohort and leaves general real-photograph and loose-clothing quality open.

- [Blender Studio asset license and demo downloads](https://www.blender.org/download/demo-files/#assets)

For the representative baseline appearance cross-check, run `run_baselines.py` in a fresh fixture directory with `--keep-usd`. With a USD-enabled Blender binary, execute:

```bash
blender -b -t 3 --python-exit-code 1 --python tools/xp/render_textured.py -- \
  /path/to/fixtures/female-front /path/to/textured-results
```

This imports both real USDZ files, evaluates their target deformation, retains UVs and loaded textures, and renders the evaluated mesh from four directions. The normal XP OBJ has no image texture.
