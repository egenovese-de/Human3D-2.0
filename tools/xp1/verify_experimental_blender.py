"""Open the exported experimental surface in Blender without rendering."""
import json
from pathlib import Path
import sys

import bpy

path = Path(sys.argv[sys.argv.index("--") + 1])
bpy.ops.wm.read_factory_settings(use_empty=True)
assert bpy.ops.wm.usd_import(filepath=str(path.resolve())) == {"FINISHED"}
mesh, = [obj.data for obj in bpy.context.scene.objects if obj.type == "MESH"]
report = {"vertices": len(mesh.vertices), "faces": len(mesh.polygons), "uv_layers": len(mesh.uv_layers)}
assert report["vertices"] and report["faces"]
path.with_name("blender-import.json").write_text(json.dumps(report, indent=2))
print(json.dumps(report))
