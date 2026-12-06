"""Check the binding and face-varying UVs against the frozen MakeHuman source."""
import argparse
import json
from pathlib import Path

import numpy as np
from pxr import Usd, UsdGeom, UsdSkel

from human3d.frozen_body import load_frozen_body
from human3d.usd_export import _joint_paths


def verify(file, body, vertices):
    faces = [face["corners"] for face in body["mesh"]["faces"] if face["group"] == "body"]
    used = sorted({index for face in faces for index, _ in face})
    remap = {index: local for local, index in enumerate(used)}
    stage = Usd.Stage.Open(str(file))
    mesh = UsdGeom.Mesh.Get(stage, "/Human/Body")
    skeleton = UsdSkel.Skeleton.Get(stage, "/Human/Rig")
    rig = body["rig"]
    ordered, routes = _joint_paths(rig["bones"])
    indices = {joint: index for index, joint in enumerate(ordered)}
    assert list(skeleton.GetJointsAttr().Get()) == list(routes)
    np.testing.assert_array_equal(np.asarray(mesh.GetPointsAttr().Get()), vertices[used].astype(np.float32))
    np.testing.assert_array_equal(list(mesh.GetFaceVertexCountsAttr().Get()), list(map(len, faces)))
    np.testing.assert_array_equal(list(mesh.GetFaceVertexIndicesAttr().Get()),
                                  [remap[index] for face in faces for index, _ in face])
    uv = UsdGeom.PrimvarsAPI(mesh).GetPrimvar("st")
    np.testing.assert_array_equal(np.asarray(uv.Get()), np.asarray(body["mesh"]["texcoords"], dtype=np.float32))
    np.testing.assert_array_equal(list(uv.GetIndices()), [index for face in faces for _, index in face])
    skin = UsdSkel.BindingAPI(mesh.GetPrim())
    joint_ids = skin.GetJointIndicesPrimvar()
    width = joint_ids.GetElementSize()
    joint_ids = np.asarray(joint_ids.Get()).reshape(len(used), width)
    weights = np.asarray(skin.GetJointWeightsPrimvar().Get()).reshape(len(used), width)
    for i, index in enumerate(used):
        expected = rig["skin"][index]
        observed = {joint: weight for joint, weight in zip(joint_ids[i], weights[i]) if weight > 0}
        assert set(observed) == {indices[joint] for joint, value in expected.items() if value > 0}
        np.testing.assert_allclose([observed[indices[joint]] for joint, value in expected.items() if value > 0],
                                   [value for value in expected.values() if value > 0], atol=1e-7)
    return {"file": file.name, "full_template_vertices": len(vertices), "export_body_vertices": len(used),
            "faces": len(faces), "uv_coordinates": len(uv.Get()), "uv_index_count": len(uv.GetIndices()),
            "bones": len(routes), "points_topology_uv_hierarchy_and_skin_verified": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("reconstruction", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    digest = json.loads((args.project / "project.json").read_text())["frozen_body_digest"]
    body = load_frozen_body(args.project / "frozen" / (digest + ".json"))
    with np.load(args.reconstruction / "preview.npz") as preview:
        records = [verify(args.reconstruction / name, body, preview["canonical"])
                   for name in ("canonical.usd", "target.usd")]
    args.output.write_text(json.dumps(records, indent=2))
