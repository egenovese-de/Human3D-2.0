"""Controlled G6 stance alignment using supplied mesh landmarks."""
import numpy as np

from ..native_rig import _swing, rebind_joints


def guide_directions(landmarks):
    pairs = (("upperarm01","shoulder","elbow"),("lowerarm01","elbow","wrist"),
             ("wrist","wrist","hand"),("upperleg01","hip","knee"),("lowerleg01","knee","ankle"))
    return {f"{bone}.{side}":landmarks[f"{end}.{side}"]-landmarks[f"{start}.{side}"]
            for side in ("L","R") for bone,start,end in pairs}


def articulate(body, points, directions, packed, *, matrices=False):
    """Fixed segment directions evaluated with the destination's rebound joints."""
    rig = body["rig"]
    joints = rebind_joints(rig, points)
    transforms = {}
    def visit(name):
        if name not in transforms:
            bone = rig["bones"][name]
            parent = bone["parent"]
            r,t = visit(parent) if parent else (np.eye(3),np.zeros(3))
            if name in directions:
                center = joints[bone["head"]]
                current = r @ (joints[bone["tail"]]-center)
                turn = _swing(current,directions[name])
                t = r@center+t-turn@(r@center)
                r = turn@r
            transforms[name]=r,t
        return transforms[name]
    out = points.copy()
    linear = np.tile(np.eye(3),(len(points),1,1)) if matrices else None
    ids = np.unique(np.concatenate([g[0] for g in packed.values()]))
    out[ids] = 0.
    if matrices:
        linear[ids] = 0.
    for name,(indices,weights) in packed.items():
        r,t = visit(name)
        out[indices] += weights[:,None]*(points[indices]@r.T+t)
        if matrices:
            linear[indices] += weights[:,None,None]*r
    return (out,linear) if matrices else out
