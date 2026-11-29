# G7-P0 partial results — 2026-11-29
Status OPEN. No E0–E10 reconstruction comparison is qualified.
## Executed controls
Windows Server 2022 / Python 3.11.9, exact M7 production source unchanged. Run [46285254872](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46285254872) completed success, tested revision 4ff7ecc53ef8b2f0e3ebf43e51e579b3a19f6685, job 141416319671. Seven injected admission controls and four semantic assertions passed. Original [artifact 15319213251](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46285254872/artifacts/15319213251), ZIP SHA256 e2afb568d679110d9d2cf4b533dc740ca4fef0e31db3c20ae8b4cc2de932d9b7. JSON copied from actual job log: lab/g7_p0/results/admission-windows.json.
| Case | Fusion | Alignment |
|---|---|---|
| arm_only | left_arm | insufficient_torso_evidence |
| hand_only | insufficient_visible_landmarks | insufficient_torso_evidence |
| torso_missing_feet | subject_review_required | camera_initialization_failed |
| torso_manual_mask | torso | camera_initialization_failed |
| torso_touch_frame | torso | camera_initialization_failed |
| no_candidate | no_subject_detected | invalid_subject_candidate |
| two_candidates | subject_review_required | camera_initialization_failed |
The manually supplied torso anchors are deliberately not a calibrated anatomical fixture; their camera_initialization_failed status cannot be interpreted as a general registration failure or measured registration accuracy. The arm-only case isolates missing torso anchors. Mask touching frame is a suitability diagnostic, not necessarily a fusion exclusion.
Independent Linux Python 3.13.5 unit checks: 9/9 pass, including 1000 deterministic-seed valid-box checks. Tested semantics.py matches Git blob 2b10e0162825c5ff4b99cc07bb08777e85aac21f; SHA256 1aeb20fd68ef9c223068f12bcd409260f76bfce507b4d890939358e8d2341ab3. Report SHA256 2e7be65786eb2e63ac6b897f904d04376ffdd771f3cad23dd85adf141b47c59f. Scope is simulator behavior, not VLM accuracy. Reproduce: python tools/g7_p0/semantic_unit.py result.json.
## Baseline
Historical M7 qualification runs 46124003528 and 46124003579 passed. Fresh G7 baseline run [46285254885](https://github.com/egenovese-de/Human3D-2.0/actions/runs/46285254885) observed in_progress / not concluded at evidence consolidation. Earlier admission workflow 46285203350 failed at YAML parse (unquoted :all: followed by space), corrected by 4ff7ecc53ef8b2f0e3ebf43e51e579b3a19f6685; no job ran in that failed attempt.
## Limits
Local shell cannot resolve github.com; no Blender, bpy, MediaPipe or Python 3.11 local environment. Windows CI is available. G4/G5/G6 historical independent assets are restricted and their authorized mesh bytes are not present here. No 12-subject dataset, region masks, actual VLM inference, E0–E10 geometry results, held-out evaluation, heatmaps or Blender comparisons delivered by G7-P0. No new production decision.
