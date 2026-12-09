"""Global surface application configuration, separate from chart solver identity."""
from dataclasses import dataclass

from .postxp import PostXPSettings

CUT_REPLACE = "cut_replace"
BLENDER_SHRINKWRAP = "blender_shrinkwrap"
ANATOMICAL_GUIDANCE = "anatomical_guidance"
APPLICATION_METHODS = {
    CUT_REPLACE: "Cut & Replace — Architecture C",
    BLENDER_SHRINKWRAP: "Blender Shrinkwrap",
    ANATOMICAL_GUIDANCE: "Anatomical Guidance Engine (AGE)",
}


@dataclass(frozen=True)
class PostXPConfiguration(PostXPSettings):
    surface_application_method: str = CUT_REPLACE

    def __post_init__(self):
        super().__post_init__()
        if self.surface_application_method not in APPLICATION_METHODS:
            raise ValueError("Unknown postXP surface application method.")
