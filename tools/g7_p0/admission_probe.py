"""Execute actual M7 admission functions on injected landmark/mask fixtures.
Not a photographic reconstruction benchmark; no ground-truth anatomy asserted.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from io import BytesIO
from hashlib import sha256
from PIL import Image, ImageDraw
from human3d.vision import SubjectEvidence, Landmark, MODEL_SHA256
from human3d.fusion import fuse_observations
from human3d.alignment import initialize_alignment
from semantics import Annotation, Region, simulate, spatial_prompts

def mask_png(touch=False):
    im=Image.new("L",(100,100))
    ImageDraw.Draw(im).rectangle((0 if touch else 20,20,80,80),fill=255)
    b=BytesIO();im.save(b,format="PNG");return b.getvalue()

def run_case(name, observed, *, candidates=1, feet_in_frame=False, correction=False, touch=False):
    digest=sha256(name.encode()).hexdigest()
    points=tuple(Landmark(.25+(i%2)*.5,.3+(i%3)*.2,.95,.95) if i in observed else
                 Landmark(.5 if feet_in_frame else -1,.5,.1,.1) for i in range(33))
    evidence=SubjectEvidence(digest,MODEL_SHA256,(100,100),(points,)*candidates,
                             (mask_png(touch),)*candidates)
    ref=NS(photo_id=name,photo_digest=digest,detection="det",correction="manual" if correction else None)
    project=NS(photos=NS(photos=[NS(id=name,digest=digest,included=True)]),observation=lambda _:ref)
    from human3d.mask_review import SubjectMask
    store=NS(read_detection=lambda _:evidence,read_correction=lambda _:SubjectMask(digest,0,mask_png(touch)) if correction else None)
    shared=fuse_observations(project,store)
    # A minimal non-degenerate rig is sufficient to exercise the actual alignment gate.
    bones=("upperarm01.L","upperarm01.R","upperleg01.L","upperleg01.R")
    body={"rig":{"bones":{n:{"head":i} for i,n in enumerate(bones)},
                 "joints":[(-1,1,0),(1,1,0),(-1,-1,0),(1,-1,0)]}}
    try:
        initialize_alignment(body,evidence,0)
        alignment="passed"
    except ValueError as e:
        alignment=str(e)
    return {"case":name,"review":evidence.review_reason,"mask_reason":evidence._mask_reason(0) if candidates else None,
            "fused_regions":list(shared.views[0].observed_regions) if shared.views else [],
            "rejections":list(shared.unresolved),"alignment":alignment}

def main():
    torso={11,12,23,24}
    rows=[run_case("arm_only",{11,13,15}),run_case("hand_only",{15,17,19,21}),
          run_case("torso_missing_feet",torso,feet_in_frame=True),
          run_case("torso_manual_mask",torso,feet_in_frame=True,correction=True),
          run_case("torso_touch_frame",torso,touch=True),
          run_case("no_candidate",set(),candidates=0),
          run_case("two_candidates",torso,candidates=2)]
    assert rows[0]["fused_regions"]==["left_arm"] and rows[0]["alignment"]=="insufficient_torso_evidence"
    assert rows[1]["rejections"][0][1]=="insufficient_visible_landmarks"
    assert rows[2]["rejections"][0][1]=="subject_review_required"
    assert rows[3]["fused_regions"]==["torso"]
    assert rows[4]["mask_reason"]=="mask_touches_frame"
    assert rows[5]["rejections"][0][1]=="no_subject_detected"
    assert rows[6]["rejections"][0][1]=="subject_review_required"
    oracle=Annotation("a"*64,("s",),"s",(.1,.1,.9,.9),"front",
        (Region("hand","left",(.2,.3,.4,.5),"visible","skin",1.),),"oracle_semantic")
    assert simulate(oracle,42)==simulate(oracle,42)
    assert simulate(oracle,42,miss=1,false_positive=0).observations==()
    noisy=simulate(oracle,42,miss=0,flip=1,false_positive=0)
    assert noisy.observations[0].side=="right"
    assert all(not p["optimizer_consumed"] and p["geometric_reliability"] is None for p in spatial_prompts(oracle))
    out={"scope":"injected landmark admission controls; not E0-E10 reconstruction",
         "cases":rows,"assertions":"PASS","semantic_provider_controls":"PASS"}
    path=Path(sys.argv[1]);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(out,indent=2),encoding="utf-8")
    print(json.dumps(out,indent=2))

if __name__=="__main__":main()
