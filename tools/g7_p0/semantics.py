"""G7-P0 semantics only; no mesh, camera calibration or optimizer parameters."""
from dataclasses import dataclass, asdict, replace
from random import Random
from math import isfinite
import re

REGIONS = ("head", "face", "neck", "torso", "chest", "abdomen", "pelvis", "gluteal",
           "upper_arm", "forearm", "hand", "thigh", "lower_leg", "foot")
SIDES = ("left", "right", "midline", "unknown")
ORIENTATIONS = ("front", "rear", "left_profile", "right_profile", "three_quarter", "unknown")
VISIBILITY = ("visible", "partial", "occluded", "unknown")
SURFACES = ("skin", "clothing", "other", "unknown")

def valid_box(box):
    return box is None or (len(box)==4 and all(type(x) in (int,float) and isfinite(x) and 0<=x<=1 for x in box)
                           and box[0]<box[2] and box[1]<box[3])

@dataclass(frozen=True)
class Region:
    region: str
    side: str
    box: tuple | None
    visibility: str
    surface: str
    confidence: float
    def __post_init__(self):
        if (self.region not in REGIONS or self.side not in SIDES or not valid_box(self.box)
            or self.visibility not in VISIBILITY or self.surface not in SURFACES
            or not isfinite(self.confidence) or not 0<=self.confidence<=1):
            raise ValueError("invalid regional semantics")

@dataclass(frozen=True)
class Annotation:
    photo_sha256: str
    subject_candidates: tuple
    selected_subject: str | None
    subject_box: tuple | None
    orientation: str
    observations: tuple[Region, ...]
    provenance: str
    partial: bool | None = None
    ambiguous: bool = False
    def __post_init__(self):
        if (not re.fullmatch(r"[0-9a-f]{64}",self.photo_sha256) or not valid_box(self.subject_box)
            or self.orientation not in ORIENTATIONS or not self.provenance
            or len(set(self.subject_candidates))!=len(self.subject_candidates)
            or (self.selected_subject is not None and self.selected_subject not in self.subject_candidates)
            or any(not isinstance(r,Region) for r in self.observations)
            or (self.selected_subject is None and (self.subject_box is not None or self.observations))):
            raise ValueError("invalid annotation binding")

def simulate(oracle: Annotation, seed: int, *, miss=.15, flip=.1, jitter=.035,
             orientation_error=.1, visibility_error=.1, false_positive=.1):
    if oracle.provenance!="oracle_semantic":
        raise ValueError("expected semantic-only oracle")
    if any(not 0<=p<=1 for p in (miss,flip,jitter,orientation_error,visibility_error,false_positive)):
        raise ValueError("invalid noise")
    rng=Random(seed)
    def noisy_box(box):
        if box is None: return None
        dx,dy=rng.uniform(-jitter,jitter),rng.uniform(-jitter,jitter)
        w,h=box[2]-box[0],box[3]-box[1]
        x=max(0,min(1-w,box[0]+dx))
        y=max(0,min(1-h,box[1]+dy))
        return (x,y,x+w,y+h)
    observations=[]
    for r in oracle.observations:
        if rng.random()<miss: continue
        side={"left":"right","right":"left"}.get(r.side,r.side) if rng.random()<flip else r.side
        visibility=rng.choice(tuple(v for v in VISIBILITY if v!=r.visibility)) if rng.random()<visibility_error else r.visibility
        observations.append(replace(r,side=side,visibility=visibility,box=noisy_box(r.box),
                                    confidence=rng.uniform(.55,1.0)))
    if oracle.selected_subject is not None and rng.random()<false_positive:
        observations.append(Region(rng.choice(REGIONS),rng.choice(SIDES),(.3,.3,.6,.6),"visible","unknown",.85))
    orientation=oracle.orientation
    if rng.random()<orientation_error:
        orientation=rng.choice(tuple(v for v in ORIENTATIONS if v!=orientation))
    return replace(oracle,observations=tuple(observations),orientation=orientation,
                   subject_box=noisy_box(oracle.subject_box),provenance="simulated_semantics_v1")

def spatial_prompts(annotation):
    """Only route spatial prompts; never claim a mask or consumed evidence."""
    if annotation.ambiguous or annotation.selected_subject is None: return ()
    return tuple({"photo_sha256":annotation.photo_sha256,"subject":annotation.selected_subject,
                  "region":r.region,"side":r.side,"box":r.box,"surface":r.surface,
                  "semantic_confidence":r.confidence,"geometric_reliability":None,
                  "optimizer_consumed":False}
                 for r in annotation.observations if r.box and r.visibility in ("visible","partial"))
