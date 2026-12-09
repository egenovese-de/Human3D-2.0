"""CPU background Blender projection and local native-topology transitions.

Only the external worker imports bpy. Arrays use native XP camera coordinates.
"""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np
from scipy import sparse

from .backend import check_cancel
from .highpoly_mesh import BLOCK
from .postxp_fusion import observe, pixel_depth_range

TRANSITION_RINGS = 2


class BlenderUnavailable(RuntimeError):
    pass


def discover_blender():
    """Honor the existing qualification BLENDER_EXE convention, then local installs."""
    configured = os.environ.get("BLENDER_EXE")
    if configured:
        path = Path(configured.strip('"')).expanduser()
        if path.is_file():
            return path.resolve()
        raise BlenderUnavailable(f"BLENDER_EXE does not name an existing Blender executable: {path}")
    executable = shutil.which("blender")
    if executable:
        return Path(executable).resolve()
    candidates = []
    if os.name == "nt":
        for name in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            root = os.environ.get(name)
            if root:
                candidates.extend((Path(root) / "Blender Foundation").glob("Blender */blender.exe"))
    elif sys.platform == "darwin":
        candidates.extend(Path("/Applications").glob("Blender*.app/Contents/MacOS/Blender"))
    if candidates:
        return max(candidates, key=lambda p: tuple(map(int, re.findall(r"\d+", p.parent.name)))).resolve()
    raise BlenderUnavailable("Blender is required for Blender Shrinkwrap. Install Blender or set BLENDER_EXE "
                             "to its executable. Cut & Replace remains separately selectable.")


def visible_candidates(camera, faces, candidate, front, rear, free, cancel):
    """Reuse the native face visibility test; exact per-vertex rays refine this in Blender."""
    chosen = np.zeros(len(camera), bool)
    variation = pixel_depth_range(front)
    for start in range(0, len(faces), BLOCK):
        check_cancel(cancel)
        selected = faces[start:start + BLOCK][candidate[start:start + BLOCK]]
        if not len(selected):
            continue
        _, _, visible, _ = observe(camera[selected], front, rear, variation)
        chosen[selected[visible].ravel()] = True
    return chosen & free


def native_adjacency(faces, count):
    """Immutable original mesh edges; duplicate incidences are collapsed."""
    a, b, c = np.asarray(faces, dtype=np.int32).T
    source = np.concatenate((a, b, c, b, c, a))
    target = np.concatenate((b, c, a, a, b, c))
    return sparse.coo_matrix((np.ones(len(source), bool), (source, target)),
                             shape=(count, count)).tocsr()


def transition_displacement(adjacency, core, visible_free, core_delta, cancel, rings=TRANSITION_RINGS):
    """Propagate displacement, not positions, along two native topological rings.

    The observed core stays at full displacement. Only free, visible neighboring
    vertices participate. The ring taper is not a displacement or quality cap.
    """
    displacement = np.zeros((len(core), 3), dtype=np.float64)
    displacement[core] = core_delta
    weights = core.astype(np.float32)
    known = core.copy()
    frontier = core
    for ring in range(1, rings + 1):
        check_cancel(cancel)
        layer = (~known) & visible_free & (adjacency @ frontier)
        if not layer.any():
            break
        neighbors = adjacency[layer]
        counts = neighbors @ known.astype(np.float32)
        displacement[layer] = (neighbors @ displacement) / counts[:, None]
        weights[layer] = (rings + 1 - ring) / (rings + 1)
        known |= layer
        frontier = layer
    return displacement * weights[:, None], known & ~core, weights


def run_blender(executable, camera, raw_camera, faces, points, triangles, candidates, cancel, work_root):
    """Return exact ray-confirmed core and visible candidates plus camera Z changes.

    Blender mesh coordinates are float32. Only the selected directional
    displacement is transferred back, so untouched native coordinates never
    undergo a Blender round trip. The original faces are not rewritten.
    """
    check_cancel(cancel)
    worker = Path(__file__).with_name("blender_shrinkwrap_worker.py").resolve()
    with TemporaryDirectory(prefix=".shrinkwrap-", dir=work_root) as temporary:
        folder = Path(temporary).resolve()
        camera32 = np.ascontiguousarray(camera, dtype=np.float32)
        raw32 = np.ascontiguousarray(raw_camera, dtype=np.float32)
        np.savez(folder / "input.npz", camera=camera32, raw=raw32,
                 faces=np.asarray(faces, dtype=np.int32), chart=np.asarray(points, dtype=np.float32),
                 triangles=np.asarray(triangles, dtype=np.int32), candidates=np.flatnonzero(candidates))
        command = [str(executable), "--background", "--factory-startup", "--disable-autoexec",
                   "--python-exit-code", "1", "--python", str(worker), "--", str(folder)]
        log = folder / "blender.log"
        check_cancel(cancel)
        with log.open("wb") as stream, subprocess.Popen(
                command, cwd=folder, stdout=stream, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            try:
                while process.poll() is None:
                    if cancel.wait(.10):
                        check_cancel(cancel)
                check_cancel(cancel)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        if process.returncode != 0:
            raise RuntimeError(f"Blender Shrinkwrap failed (exit {process.returncode}):\n"
                               + log.read_text(encoding="utf-8", errors="replace")[-12000:])
        with np.load(folder / "output.npz", allow_pickle=False) as data:
            core = data["core"]
            visible = data["visible"]
            delta = data["delta"]
            version = str(data["version"].item())
        if (core.shape != candidates.shape or visible.shape != candidates.shape or
                core.dtype != np.bool_ or visible.dtype != np.bool_ or
                np.any(core & ~visible) or np.any(visible & ~candidates) or
                delta.shape != (int(core.sum()),) or not np.isfinite(delta).all()):
            raise ValueError("Invalid Blender surface application result.")
        return core, visible, delta, version
