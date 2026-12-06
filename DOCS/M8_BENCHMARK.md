# M8 benchmark

The source archive contains the female and male CC0 Blender Studio Human Base Meshes 1.3.0 sculpts as prepared for M7-XP and the previously derived heavier female mesh. See [the original protocol and asset digest](M7_XP_BENCHMARK.md). This run uses the frontal fixture geometry directly. Eight deterministic recipe variants cover the requested morphology labels. The held-out split is by recipe and shares the two underlying sculpt families. It does not measure pose-equivalent or subject-disjoint generalization. The separate same-family control is a non-default MakeHuman mesh with the same rig rest convention and known modifiers.

Fixture guides were authored on each base sculpt in its own coordinates and propagated through the recipe. No photos, predicted landmarks, PIFuHD inference or camera estimation enter this benchmark. Use the archived `fixtures/{female,male,heavy}-front/` trees or generate them with `tools/xp/make_fixtures.py` from the exact M7-XP bundle. Use the branch's pinned app environment and an M7 runtime directory containing verified MakeHuman assets, native asset registry and native modifiers. The evidence records checksums of the actual source geometry and fixture metadata.

```bash
export PYTHONPATH=src OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
python tools/m8/canonical.py evidence/fixtures local-data/m7-runtime results/dev \
  --case slim-f --case average-f --case slim-m --case athletic-m --case same-family
python tools/m8/canonical.py evidence/fixtures local-data/m7-runtime results/held \
  --case curvy-f --case heavy-f --case muscular-m --case heavy-m
python tools/m8/canonical.py evidence/fixtures local-data/m7-runtime results/stance \
  --case average-f --fixed-stance
blender -b -t 2 --python-exit-code 1 --python tools/m8/score.py -- results/dev
blender -b -t 2 --python-exit-code 1 --python tools/m8/score.py -- results/held
blender -b -t 2 --python-exit-code 1 --python tools/m8/score.py -- results/stance
python tools/m8/export_canonical.py local-data/m7-runtime results/dev/slim-f.npz results/export
blender -b -t 2 --python-exit-code 1 --python tools/qualify_m7_blender.py -- \
  results/export results/export/canonical.usd --no-render
blender -b -t 2 --python-exit-code 1 --python tools/m8/render_comparison.py -- \
  results/dev/average-f.npz results/export/average-f.png
```

All scored rows use the fixture's axis conversion, units and floor, with the optimizer's fixed pelvis translation retained. Blender 4.5.3 measures nearest triangles in both directions using 6,000 area-weighted samples per surface with fixed seeds. It combines the two distributions at equal weight and normalizes by reference height. No post-fit rigid or non-rigid alignment is performed. The regional test independently computes relative errors from measured sections and limb guides saved for both surfaces. A section or capped volume with insufficient coverage carries a null, preserving the denominator. The reference stance includes changes in arm elevation, forearm direction and legs relative to MakeHuman. The surface score therefore combines remaining pose and shape error. The authored direction control holds a segment orientation convention fixed throughout fitting to assess the size of that confound.

The published evidence bundle, `Human3D-M8-G1-evidence.zip`, includes per-case initial, native, regional and neutral meshes, raw source geometry and guides, contours and dimensions, available measurements, optimization history, deformation rejection diagnostics, Blender scoring JSON, the comparison render and the rigged canonical USD and editable scene.
